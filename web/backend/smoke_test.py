#!/usr/bin/env python3
"""Smoke test for the web backend — does NOT download or transcribe a real
video. It posts a job with an unreachable YouTube URL and expects the job to
land in 'failed' (pipeline error) while the API itself stays healthy."""
import time

from fastapi.testclient import TestClient

from app import app

client = TestClient(app)

r = client.get("/api/health")
print("GET /api/health ->", r.status_code, r.json())
assert r.status_code == 200 and r.json()["status"] == "ok"

r = client.post("/api/jobs", json={
    "source_type": "youtube",
    "url": "https://www.youtube.com/watch?v=INVALID0000",
    "options": {"num_clips": 3},
})
print("POST /api/jobs ->", r.status_code, r.json())
assert r.status_code == 202
job_id = r.json()["id"]
assert r.json()["status"] in ("queued", "running")

# v2 fields: YouTube presentation + step progress model
created = r.json()
assert created["video_id"] == "INVALID0000", created["video_id"]
assert created["thumbnail_url"] == "https://i.ytimg.com/vi/INVALID0000/hqdefault.jpg"
assert created["embed_url"] == "https://www.youtube-nocookie.com/embed/INVALID0000"
assert created["steps"] == ["Ingesting", "Transcribing", "Scoring", "Rendering", "Finalizing"]
assert created["step_index"] in (-1, 0), created["step_index"]
assert "step_label" in created
assert isinstance(created["elapsed_seconds"], (int, float)) and created["elapsed_seconds"] >= 0
print("v2 fields OK -> video_id:", created["video_id"], "| steps:", created["steps"])

status = None
for _ in range(60):  # up to ~2 min for the pipeline to fail on its own
    time.sleep(2)
    status = client.get(f"/api/jobs/{job_id}").json()["status"]
    if status in ("done", "failed"):
        break
print("final job status ->", status)
assert status == "failed", f"expected 'failed', got {status!r}"

r = client.get("/api/jobs")
print("GET /api/jobs ->", r.status_code, "count:", len(r.json()))
assert r.status_code == 200 and any(j["id"] == job_id for j in r.json())

job = client.get(f"/api/jobs/{job_id}").json()
print("job error (expected pipeline failure):", (job["error"] or "")[:160])
assert job["video_id"] == "INVALID0000" and job["steps"] and job["elapsed_seconds"] >= 0
print("failed-job v2 fields OK -> step_index:", job["step_index"], "| elapsed:", job["elapsed_seconds"])

r = client.delete(f"/api/jobs/{job_id}")
print("DELETE /api/jobs/{id} ->", r.status_code)
assert r.status_code == 204
assert client.get(f"/api/jobs/{job_id}").status_code == 404

# ── Series 1: step_progress + one-click publish + telegram no-op ─────────
import os

import app as backend

# step_progress exists on every job; it is null unless the job is running
# AND in a step whose log carries a real signal.
assert "step_progress" in job and job["step_progress"] is None
print("step_progress field OK (null on a finished job)")

# The in-step % parser itself, fed synthetic pipeline log lines.
probe_id = "smokeprobe1"
probe_log = backend.LOG_DIR / f"{probe_id}.log"
probe = {"id": probe_id, "status": "running"}
probe_log.write_text(
    "[Transcribe] Progress: 12.0% (36s / 300s) — 100 words decoded\n"
    "[Transcribe] Progress: 45.2% (135s / 300s) — 400 words decoded\n",
    encoding="utf-8")
assert backend._step_progress(probe, 1) == 45.2
probe_log.write_text(
    "[Render] ── Clip 2/4 | 0.0s–30.0s | score=0.500\n"
    "[Render] ✓ Saved → a_clip1.mp4\n"
    "[Render] ── Clip 3/4 | 30.0s–60.0s | score=0.600\n",
    encoding="utf-8")
assert backend._step_progress(probe, 3) == 50.0  # 2 of 4 clips finished
assert backend._step_progress(probe, 0) is None  # Ingesting: no signal
probe_log.unlink(missing_ok=True)
print("step_progress parser OK (transcribe 45.2%, render 2/4 = 50%, ingest null)")

# Telegram notify must be a silent no-op without the env vars — and the
# job lifecycle above already completed normally with them unset.
assert not os.environ.get("CLIPPER_TELEGRAM_BOT_TOKEN")
assert not os.environ.get("CLIPPER_TELEGRAM_CHAT_ID")
backend._telegram_notify("smoke test — must never be sent")
backend._notify_job_finished({"status": "done", "source": "smoke", "clips": [1, 2]})
backend._notify_job_finished({"status": "failed", "source": "smoke",
                              "step": "Transcribing", "error": "boom"})
print("telegram notify no-op OK (no env vars set, nothing raised)")

# Fabricate a finished job with one clip to exercise the publish endpoints.
fab_id = "smokepublish1"
fab_dir = backend.OUTPUTS_DIR / fab_id
fab_dir.mkdir(parents=True, exist_ok=True)
(fab_dir / "clip1.mp4").write_bytes(b"fake mp4 bytes")
fab_job = {
    "id": fab_id, "source_type": "youtube",
    "source": "https://www.youtube.com/watch?v=INVALID0000",
    "source_path": None, "video_id": "INVALID0000",
    "thumbnail_url": None, "embed_url": None,
    "status": "done", "step": "Complete", "error": None,
    "created_at": 1700000000.0, "started_at": 1700000000.0,
    "finished_at": 1700000060.0,
    "options": {"num_clips": 1, "language": None, "model": "base"},
    "clips": [{"clip_id": "1", "title": "Smoke clip", "score": 0.5,
               "duration": 12.0, "filename": "clip1.mp4", "size_mb": 0.1,
               "tracking_mode": None}],
}
with backend._store_lock:
    _jobs = backend._load_jobs()
    _jobs[fab_id] = fab_job
    backend._save_jobs(_jobs)

# Publish with NO uploader config in the repo root -> not_configured state
# with a setup hint, never a 500, and the uploader is never run.
assert not (backend.REPO_ROOT / "client_secrets.json").exists()
assert not (backend.REPO_ROOT / "instagram_config.json").exists()
r = client.post(f"/api/jobs/{fab_id}/clips/1/publish", json={"platform": "youtube"})
print("POST publish youtube (unconfigured) ->", r.status_code)
assert r.status_code == 202
state = r.json()["clips"][0]["publish"]["youtube"]
print("youtube publish state ->", state["status"], "|", (state["message"] or "")[:60])
assert state["status"] == "not_configured" and state["message"]

r = client.post(f"/api/jobs/{fab_id}/clips/1/publish", json={"platform": "instagram"})
print("POST publish instagram (unconfigured) ->", r.status_code)
assert r.status_code == 202
state = r.json()["clips"][0]["publish"]["instagram"]
print("instagram publish state ->", state["status"], "|", (state["message"] or "")[:60])
assert state["status"] == "not_configured" and state["message"]

# Failed path: drop in INVALID YouTube config files so the pre-check
# passes; the uploader then dies immediately (bad secrets / missing
# google libs in this env) and the clip must land in 'failed' with a
# reason — never hang, never publish. Files are removed in `finally`.
secrets = backend.REPO_ROOT / "client_secrets.json"
token = backend.REPO_ROOT / "youtube_token.json"
try:
    secrets.write_text("{}", encoding="utf-8")
    token.write_text("{}", encoding="utf-8")
    r = client.post(f"/api/jobs/{fab_id}/clips/1/publish", json={"platform": "youtube"})
    assert r.status_code == 202
    assert r.json()["clips"][0]["publish"]["youtube"]["status"] == "publishing"
    final_state = None
    for _ in range(45):  # up to ~90 s
        time.sleep(2)
        st = client.get(f"/api/jobs/{fab_id}").json()["clips"][0]["publish"]["youtube"]
        if st["status"] != "publishing":
            final_state = st
            break
    print("youtube publish state (bad config) ->", final_state)
    assert final_state is not None and final_state["status"] == "failed"
    assert final_state["error"]
finally:
    secrets.unlink(missing_ok=True)
    token.unlink(missing_ok=True)
assert not secrets.exists() and not token.exists()

r = client.delete(f"/api/jobs/{fab_id}")
assert r.status_code == 204
print("SERIES 1 CHECKS PASSED")

# ── Series 2: AI text (stubbed Gemini) + thumbnails + trim ───────────────
import json as _json
import shutil as _shutil
import subprocess as _sp
import urllib.request as _urlreq

import llm

_ffmpeg = _shutil.which("ffmpeg")
assert _ffmpeg, "ffmpeg is required for the Series 2 smoke checks"

# Fabricate a 6 s source video + a finished job whose single clip covers
# 1.0s–5.0s of it, with the persisted transcript/scored files a real job
# would have snapshotted at completion.
s2_id = "smokeseries2"
s2_dir = backend.OUTPUTS_DIR / s2_id
s2_dir.mkdir(parents=True, exist_ok=True)
src_path = backend.TEMP_WORK_DIR / "smokesrc.mp4"
_sp.run([_ffmpeg, "-y",
         "-f", "lavfi", "-i", "color=c=teal:size=360x640:duration=6:rate=10",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
         "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
         str(src_path)], check=True, capture_output=True)
clip_name = "smokesrc_clip01_score50.mp4"
_shutil.copyfile(src_path, s2_dir / clip_name)
_words = []
_vocab = ["the", "secret", "hook", "nobody", "expected", "this",
          "changes", "everything", "watch", "till", "the", "end"]
for _i, _w in enumerate(_vocab):
    _words.append({"word": _w, "start": round(_i * 0.5, 2),
                   "end": round(_i * 0.5 + 0.45, 2)})
(s2_dir / "transcript.json").write_text(
    _json.dumps({"language": "en", "duration": 6.0, "words": _words}),
    encoding="utf-8")
(s2_dir / "scored_clips.json").write_text(
    _json.dumps([{"start": 1.0, "end": 5.0, "score": 0.5,
                  "hook_text": "the secret hook nobody expected"}]),
    encoding="utf-8")
s2_job = {
    "id": s2_id, "source_type": "upload", "source": "smokesrc.mp4",
    "source_path": str(src_path), "source_title": "Smoke Source Video",
    "video_id": None, "thumbnail_url": None, "embed_url": None,
    "status": "done", "step": "Complete", "error": None,
    "created_at": 1700000000.0, "started_at": 1700000000.0,
    "finished_at": 1700000060.0,
    "options": {"num_clips": 1, "language": None, "model": "base"},
    "clips": [{"clip_id": "1", "title": "the secret hook nobody expected",
               "score": 0.5, "duration": 4.0, "filename": clip_name,
               "size_mb": 0.2, "tracking_mode": None,
               "start": 1.0, "end": 5.0}],
}
with backend._store_lock:
    _jobs = backend._load_jobs()
    _jobs[s2_id] = s2_job
    backend._save_jobs(_jobs)


def _s2_clip():
    return client.get(f"/api/jobs/{s2_id}").json()["clips"][0]


def _poll_s2(field, done_values, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = _s2_clip()[field]["status"]
        if value in done_values:
            return value
        time.sleep(0.5)
    raise AssertionError(f"timed out waiting for {field} -> {done_values}")


# 1) No GEMINI_API_KEY -> every clip not_configured with the hint, still 202.
os.environ.pop("GEMINI_API_KEY", None)
assert not llm.configured()
r = client.post(f"/api/jobs/{s2_id}/generate-text")
print("POST generate-text (no key) ->", r.status_code)
assert r.status_code == 202
status = _poll_s2("ai_text", ("not_configured", "failed"))
ai = _s2_clip()["ai_text"]
print("ai_text (no key) ->", ai["status"], "|", (ai["message"] or "")[:50])
assert status == "not_configured" and ai["message"]

# 2) Stubbed Gemini -> ready, with parsed + deduped hashtags.
_ai_payload = {
    "title": "AI Title That Hooks",
    "description": "Line one of the description.\nLine two invites a comment.",
    "hashtags": ["viral", "shorts", "fyp", "viral", "AI",
                 "test", "one", "two", "three"],
}
_gemini_body = {"candidates": [{"content": {"parts": [
    {"text": _json.dumps(_ai_payload)}]}}]}


class _FakeResp:
    def read(self):
        return _json.dumps(_gemini_body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


_orig_urlopen = _urlreq.urlopen
_urlreq.urlopen = lambda req, timeout=None: _FakeResp()
os.environ["GEMINI_API_KEY"] = "smoke-test-key"
try:
    assert llm.configured()
    r = client.post(f"/api/jobs/{s2_id}/generate-text")
    assert r.status_code == 202
    status = _poll_s2("ai_text", ("ready", "failed"))
    ai = _s2_clip()["ai_text"]
    print("ai_text (stubbed) ->", ai["status"], "|", ai["title"], "|", ai["hashtags"])
    assert status == "ready"
    assert ai["title"] == "AI Title That Hooks"
    assert ai["hashtags"] == ["viral", "shorts", "fyp", "AI",
                              "test", "one", "two", "three"]  # deduped, ≤ 8
finally:
    _urlreq.urlopen = _orig_urlopen
    os.environ.pop("GEMINI_API_KEY", None)

# 3) PATCH the text -> status 'edited', fields stored verbatim.
r = client.patch(f"/api/jobs/{s2_id}/clips/1/text", json={
    "title": "Edited Title", "description": "Edited description.",
    "hashtags": ["#custom", "tag"]})
print("PATCH clip text ->", r.status_code)
assert r.status_code == 200
ai = r.json()["clips"][0]["ai_text"]
assert ai["status"] == "edited" and ai["title"] == "Edited Title"
assert ai["hashtags"] == ["custom", "tag"]  # '#' stripped by the API

# 4) The publish flow prefers ai_text; without it, the Series 1 fallback.
_clip_rec = backend._get_job(s2_id)["clips"][0]
_t, _d, _c = backend._publish_text(_clip_rec)
print("publish text (ai) ->", _t, "|", _d.replace("\n", " ")[:60])
assert _t == "Edited Title" and "Edited description." in _d
assert "#custom" in _d and "#tag" in _c
_t2, _d2, _c2 = backend._publish_text({"title": "Plain Hook", "ai_text": None})
assert _t2 == "Plain Hook" and backend.DEFAULT_HASHTAGS in _d2
assert backend.DEFAULT_HASHTAGS in _c2
print("publish text preference OK (ai_text wins, fallback intact)")

# 5) Thumbnail generation on the synthetic clip + the thumbnail route.
backend._generate_thumbnails(s2_id)
_clip_rec = backend._get_job(s2_id)["clips"][0]
print("thumbnail_file ->", _clip_rec.get("thumbnail_file"))
assert _clip_rec.get("thumbnail_file")
assert _s2_clip()["thumbnail_url"] == f"/api/jobs/{s2_id}/clips/1/thumbnail"
r = client.get(f"/api/jobs/{s2_id}/clips/1/thumbnail")
print("GET thumbnail ->", r.status_code, r.headers.get("content-type"))
assert r.status_code == 200
assert r.headers["content-type"].startswith("image/jpeg")
assert r.content[:2] == b"\xff\xd8"  # JPEG magic
from PIL import Image as _Image
import io as _io
assert _Image.open(_io.BytesIO(r.content)).size == (360, 640)
print("thumbnail OK (JPEG, source-sized, title overlay applied)")

# 6) Trim end-to-end: shift +0.5s / +0.5s -> range 1.5–5.5, real re-render.
r = client.post(f"/api/jobs/{s2_id}/clips/1/trim",
                json={"start_delta": 0.5, "end_delta": 0.5})
print("POST trim ->", r.status_code)
assert r.status_code == 202
assert r.json()["clips"][0]["trim"]["status"] == "rendering"
status = _poll_s2("trim", ("idle", "failed"), timeout=180)
_clip_now = _s2_clip()
print("trim ->", status, "| range:", _clip_now["start"], "-", _clip_now["end"],
      "| error:", _clip_now["trim"]["error"])
assert status == "idle", _clip_now["trim"]
assert _clip_now["start"] == 1.5 and _clip_now["end"] == 5.5
assert _clip_now["duration"] == 4.0
_ffprobe = _shutil.which("ffprobe")
if _ffprobe:
    _dur = float(_sp.run(
        [_ffprobe, "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(s2_dir / clip_name)],
        capture_output=True, text=True).stdout.strip())
    print("re-rendered clip duration ->", round(_dur, 2))
    assert abs(_dur - 4.0) < 0.6
print("trim OK (single-clip re-render replaced the file, range updated)")

r = client.delete(f"/api/jobs/{s2_id}")
assert r.status_code == 204
src_path.unlink(missing_ok=True)
print("SERIES 2 CHECKS PASSED")

# ── Series 3: scoring bias + monitors (notify gate) + insights + live ────
import importlib.util as _ilu
import threading

# A) score_clips: classifier + boost helper, unit level.
_spec = _ilu.spec_from_file_location(
    "score_clips", backend.REPO_ROOT / "pipeline" / "score_clips.py")
_sc = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(_sc)
assert _sc.opening_pattern("How to do it?") == "question"
assert _sc.opening_pattern("5 tips you need") == "number"
assert _sc.opening_pattern("A quiet morning") == "statement"
_probe_clip = {"score": 0.4, "hook_text": "How to do it?"}
_sc.apply_insight_boost(_probe_clip, "question")
assert _probe_clip["score"] == 0.5 and _probe_clip["insight_boost"] == "question"
_probe_clip2 = {"score": 0.4, "hook_text": "A quiet morning"}
_sc.apply_insight_boost(_probe_clip2, "question")
assert _probe_clip2["score"] == 0.4 and "insight_boost" not in _probe_clip2
# The backend classifier must agree with the scorer's.
for _txt, _want in (("How to win?", "question"), ("7 mistakes to avoid", "number"),
                    ("My daily routine", "statement")):
    assert backend._opening_pattern(_txt) == _want == _sc.opening_pattern(_txt)
print("insight classifier + boost helper OK (backend/scorer agree)")

# A2) score_clips CLI end-to-end: no flag = deterministic + unchanged;
# --insight-boost question lifts ONLY the question-opening clip by 1.25x.
import tempfile as _tf

_a_vocab = ["secret", "insane", "crazy", "never", "truth", "shocking",
            "finally", "mistake", "honest", "broken", "wild", "always"]
_b_vocab = ["morning", "routine", "garden", "simple", "daily", "quiet",
            "normal", "people", "talking", "walking"]
_words3 = []
for _i in range(180):
    if _i == 0:
        _w = "How"
    elif _i == 1:
        _w = "did"
    elif _i == 2:
        _w = "this"
    elif _i == 3:
        _w = "happen?"
    elif _i == 79:
        _w = "today."
    elif _i == 179:
        _w = "end."
    elif _i < 80:
        _w = _a_vocab[_i % len(_a_vocab)]
    else:
        _w = _b_vocab[_i % len(_b_vocab)]
    _words3.append({"word": _w, "start": round(_i * 0.45, 2),
                    "end": round(_i * 0.45 + 0.4, 2)})
_s3_dir = _tf.mkdtemp(prefix="score_smoke_")
_transcript3 = os.path.join(_s3_dir, "t.json")
with open(_transcript3, "w", encoding="utf-8") as _f:
    _json.dump({"language": "en", "duration": 81.0, "words": _words3}, _f)


def _run_scorer(out_name, extra=()):
    out_path = os.path.join(_s3_dir, out_name)
    proc = _sp.run(
        [os.sys.executable, str(backend.REPO_ROOT / "pipeline" / "score_clips.py"),
         "--transcript", _transcript3, "--output", out_path,
         "--min-duration", "30", "--max-duration", "90", "--top-n", "3",
         *extra],
        capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr[-500:]
    with open(out_path, encoding="utf-8") as fh:
        raw = fh.read()
    return raw, _json.loads(raw)


_raw_a1, _clips_a = _run_scorer("a1.json")
_raw_a2, _ = _run_scorer("a2.json")
assert _raw_a1 == _raw_a2, "scoring without the flag must be deterministic"
_raw_b, _clips_b = _run_scorer("b.json", ["--insight-boost", "question"])
_qa = next(c for c in _clips_a if c["start"] == 0.0)
_qb = next(c for c in _clips_b if c["start"] == 0.0)
assert _qb["end"] == _qa["end"]
assert _qb["score"] == min(1.0, round(_qa["score"] * 1.25, 4)) > _qa["score"]
assert _qb.get("insight_boost") == "question"
assert len(_clips_b) == len(_clips_a)
for _cb in _clips_b:
    if _cb["start"] == 0.0:
        continue
    _ca = next(c for c in _clips_a
               if c["start"] == _cb["start"] and c["end"] == _cb["end"])
    assert _cb["score"] == _ca["score"] and "insight_boost" not in _cb
print(f"score_clips CLI OK (question clip {_qa['score']} -> {_qb['score']} "
      "with --insight-boost, all other clips identical, no-flag deterministic)")

# B) Channel monitors — the yt-dlp listing is stubbed; no network.
_orig_listing = backend._list_channel_uploads
_listings: dict = {}


def _entry(vid, title):
    return {"video_id": vid, "title": title,
            "url": f"https://www.youtube.com/watch?v={vid}"}


def _fake_listing(channel_input, limit=8):
    return {"channel_name": "Smoke Channel", "channel_id": "UCsmoke",
            "entries": [dict(e) for e in _listings.get(channel_input, [])]}


backend._list_channel_uploads = _fake_listing
_s3_job_ids: list = []
try:
    def _job_count():
        return len(client.get("/api/jobs").json())

    def _get_monitor(mid):
        return next(m for m in client.get("/api/monitors").json() if m["id"] == mid)

    _base_count = _job_count()

    # Adding a notify monitor (mode omitted -> DEFAULT notify): baseline
    # is the current latest video, and NO job is created.
    _listings["@smokechan"] = [_entry("vid00000002", "Second video"),
                               _entry("vid00000001", "First video")]
    r = client.post("/api/monitors", json={
        "channel_input": "@smokechan", "options": {"num_clips": 3}})
    print("POST /api/monitors (notify) ->", r.status_code)
    assert r.status_code == 201
    _mon = r.json()
    _mon_id = _mon["id"]
    assert _mon["mode"] == "notify", _mon["mode"]
    assert _mon["baseline_video_id"] == "vid00000002"
    assert _mon["channel_name"] == "Smoke Channel"
    assert _mon["pending_videos"] == []
    assert _job_count() == _base_count
    print("monitor add OK (mode defaults to notify, baseline set, zero jobs)")

    # A new video appears: the poll flags it PENDING — still zero jobs.
    _listings["@smokechan"] = [_entry("vid00000003", "Third video"),
                               _entry("vid00000002", "Second video"),
                               _entry("vid00000001", "First video")]
    backend._monitor_poll_once()
    _mon = _get_monitor(_mon_id)
    assert [p["video_id"] for p in _mon["pending_videos"]] == ["vid00000003"], _mon
    assert _job_count() == _base_count
    print("notify poll OK (new video pending, still zero jobs created)")
    # Polling again must not duplicate the pending entry.
    backend._monitor_poll_once()
    _mon = _get_monitor(_mon_id)
    assert len(_mon["pending_videos"]) == 1 and _job_count() == _base_count

    # The human gate: "Clip this" creates exactly one job, clears pending.
    r = client.post(f"/api/monitors/{_mon_id}/clip-pending/vid00000003")
    print("POST clip-pending ->", r.status_code)
    assert r.status_code == 202
    _job = r.json()
    _s3_job_ids.append(_job["id"])
    assert _job["origin"]["type"] == "monitor"
    assert _job["origin"]["channel_name"] == "Smoke Channel"
    assert _job_count() == _base_count + 1
    _mon = _get_monitor(_mon_id)
    assert _mon["pending_videos"] == []
    assert "vid00000003" in _mon["seen_video_ids"]
    assert _mon["last_job_id"] == _job["id"]
    backend._monitor_poll_once()
    assert _job_count() == _base_count + 1  # seen -> never re-created
    print("clip-pending OK (exactly one job, pending cleared, no duplicates)")

    # Auto mode (deliberately chosen): a poll creates the job by itself.
    _listings["@autchan"] = [_entry("aut00000001", "Auto one")]
    r = client.post("/api/monitors", json={
        "channel_input": "@autchan", "mode": "auto",
        "options": {"num_clips": 2}})
    assert r.status_code == 201
    _auto_id = r.json()["id"]
    assert r.json()["baseline_video_id"] == "aut00000001"
    _listings["@autchan"] = [_entry("aut00000002", "Auto two"),
                             _entry("aut00000001", "Auto one")]
    backend._monitor_poll_once()
    assert _job_count() == _base_count + 2
    _auto_mon = _get_monitor(_auto_id)
    assert _auto_mon["last_job_id"]
    _s3_job_ids.append(_auto_mon["last_job_id"])
    _auto_job = client.get(f"/api/jobs/{_auto_mon['last_job_id']}").json()
    assert _auto_job["origin"]["type"] == "monitor"
    backend._monitor_poll_once()
    assert _job_count() == _base_count + 2  # marked seen immediately
    print("auto monitor OK (one job per poll, seen-marked, no duplicates)")

    # clip-latest: an explicit action, separate from adding the monitor.
    r = client.post(f"/api/monitors/{_mon_id}/clip-latest")
    assert r.status_code == 202
    assert "vid00000002" in r.json()["source"]
    _s3_job_ids.append(r.json()["id"])
    assert _job_count() == _base_count + 3
    print("clip-latest OK (baseline video clipped on explicit request)")

    # A disabled monitor is skipped by the poll entirely.
    r = client.patch(f"/api/monitors/{_mon_id}", json={"enabled": False})
    assert r.status_code == 200 and r.json()["enabled"] is False
    _listings["@smokechan"] = [_entry("vid00000004", "Fourth video"),
                               _entry("vid00000003", "Third video"),
                               _entry("vid00000002", "Second video"),
                               _entry("vid00000001", "First video")]
    backend._monitor_poll_once()
    assert _get_monitor(_mon_id)["pending_videos"] == []
    print("disabled monitor OK (poll skips it)")

    r = client.delete(f"/api/monitors/{_mon_id}")
    assert r.status_code == 204
    r = client.delete(f"/api/monitors/{_auto_id}")
    assert r.status_code == 204
finally:
    backend._list_channel_uploads = _orig_listing
    for _jid in _s3_job_ids:
        client.delete(f"/api/jobs/{_jid}")
print("MONITOR CHECKS PASSED")

# C) Insights aggregation + stats refresh (not-configured path).
def _fab_job(jid, clips):
    job = {
        "id": jid, "source_type": "youtube",
        "source": "https://www.youtube.com/watch?v=INVALID0000",
        "source_path": None, "video_id": "INVALID0000",
        "thumbnail_url": None, "embed_url": None,
        "status": "done", "step": "Complete", "error": None,
        "created_at": 1700000000.0, "started_at": 1700000000.0,
        "finished_at": 1700000060.0,
        "options": {"num_clips": 1, "language": None, "model": "base"},
        "clips": clips,
    }
    with backend._store_lock:
        _jobs = backend._load_jobs()
        _jobs[jid] = job
        backend._save_jobs(_jobs)


def _stat_clip(cid, title, views):
    return {"clip_id": cid, "title": title, "score": 0.5, "duration": 30.0,
            "filename": f"{cid}.mp4", "size_mb": 0.1, "tracking_mode": None,
            "stats": {"views": views, "likes": 5, "comments": 1,
                      "fetched_at": 1700000100.0}}


_fab_job("s3ins1", [_stat_clip("1", "How to grow on YouTube?", 1000),
                    _stat_clip("2", "Why nobody watches?", 2000),
                    _stat_clip("3", "What is the secret?", 3000)])
_fab_job("s3ins2", [_stat_clip("1", "My morning routine", 100),
                    _stat_clip("2", "A quiet day in the garden", 200)])
_summary = backend._insights_summary()
print("insights ->", _summary)
assert _summary["buckets"]["question"] == {
    "clips": 3, "total_views": 6000, "avg_views": 2000.0}
assert _summary["buckets"]["statement"]["avg_views"] == 150.0
assert _summary["overall_avg_views"] == 1260.0
assert _summary["best_bucket"] == "question"
assert _summary["boost_pattern"] == "question"  # 2000 >= 1.5*1260, n=3
r = client.get("/api/insights")
assert r.status_code == 200 and r.json()["boost_pattern"] == "question"
print("insights OK (buckets + averages + sample sizes; boost qualifies)")
client.delete("/api/jobs/s3ins1")
client.delete("/api/jobs/s3ins2")
assert backend._insights_summary()["total_clips_with_stats"] == 0

# Stats refresh without a stored YouTube token -> clean not_configured.
assert not (backend.REPO_ROOT / "youtube_token.json").exists()
_fab_job("s3stats", [{
    "clip_id": "1", "title": "Published clip", "score": 0.5,
    "duration": 30.0, "filename": "p.mp4", "size_mb": 0.1,
    "tracking_mode": None,
    "publish": {"youtube": {
        "status": "published",
        "url": "https://youtube.com/shorts/abc123XYZ09",
        "error": None, "message": None, "published_at": 1700000050.0}},
}])
r = client.post("/api/jobs/s3stats/refresh-stats")
print("POST refresh-stats (no token) ->", r.status_code)
assert r.status_code == 200
_body = r.json()
print("stats_status ->", _body["stats_status"], "|",
      (_body["stats_message"] or "")[:60])
assert _body["stats_status"] == "not_configured" and _body["stats_message"]
assert _body["clips"][0]["stats"] is None
client.delete("/api/jobs/s3stats")
print("INSIGHTS + STATS CHECKS PASSED")

# D) Live mode against a SIMULATED growing file. One 63 s MPEG-TS is
# split into three packet-aligned parts; a producer thread appends the
# parts to the "stream" file while the session's chunker cuts 20 s
# windows from it. No real livestream is involved.
os.environ["CLIPPER_LIVE_TICK_SECONDS"] = "1"
_live_test_dir = backend.DATA_DIR / "live_smoke"
_live_test_dir.mkdir(parents=True, exist_ok=True)
_full_ts = _live_test_dir / "full.ts"
_sp.run([_ffmpeg, "-y",
         "-f", "lavfi", "-i", "color=c=navy:size=360x640:duration=63:rate=10",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=63",
         "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-f", "mpegts", str(_full_ts)], check=True, capture_output=True)
_ts_bytes = _full_ts.read_bytes()
assert len(_ts_bytes) % 188 == 0, "MPEG-TS packets are 188 bytes"
_third = (len(_ts_bytes) // 3) // 188 * 188
_parts = [_ts_bytes[:_third], _ts_bytes[_third:2 * _third], _ts_bytes[2 * _third:]]
_grow = _live_test_dir / "grow.ts"
_grow.write_bytes(_parts[0])


def _producer():
    for _part in _parts[1:]:
        time.sleep(2.5)
        with open(_grow, "ab") as fh:
            fh.write(_part)


_prod = threading.Thread(target=_producer, daemon=True)
_prod.start()
r = client.post("/api/live-sessions", json={
    "source_file": str(_grow), "window_seconds": 20,
    "num_clips_per_window": 2})
print("POST /api/live-sessions (simulated) ->", r.status_code)
assert r.status_code == 201
_live_id = r.json()["id"]
assert r.json()["status"] == "recording"

# Only ONE active session is allowed.
r = client.post("/api/live-sessions", json={
    "url": "https://www.youtube.com/watch?v=xxxxxxxxxxx",
    "window_minutes": 10, "num_clips_per_window": 2})
print("POST second live session ->", r.status_code)
assert r.status_code == 409


def _get_session(sid):
    return client.get(f"/api/live-sessions/{sid}").json()


_deadline = time.time() + 90
_session = _get_session(_live_id)
while _session["windows_done"] < 3 and time.time() < _deadline:
    time.sleep(1)
    _session = _get_session(_live_id)
print("live windows_done ->", _session["windows_done"],
      "| processed_until ->", _session["processed_until"])
assert _session["windows_done"] == 3, _session

r = client.post(f"/api/live-sessions/{_live_id}/stop")
assert r.status_code == 200
_deadline = time.time() + 60
_session = _get_session(_live_id)
while _session["status"] not in ("stopped", "done", "failed") \
        and time.time() < _deadline:
    time.sleep(1)
    _session = _get_session(_live_id)
print("live final status ->", _session["status"],
      "| child jobs ->", len(_session["child_job_ids"]))
assert _session["status"] == "stopped", _session
assert len(_session["child_job_ids"]) == 3
for _idx, _jid in enumerate(_session["child_job_ids"]):
    _child = client.get(f"/api/jobs/{_jid}").json()
    assert _child["origin"]["type"] == "live"
    assert _child["origin"]["window_index"] == _idx
    assert _child["origin"]["session_id"] == _live_id
    client.delete(f"/api/jobs/{_jid}")
print("live child jobs OK (3 windows, live origin + window indexes)")
r = client.delete(f"/api/live-sessions/{_live_id}")
assert r.status_code == 204
_shutil.rmtree(_live_test_dir, ignore_errors=True)
os.environ.pop("CLIPPER_LIVE_TICK_SECONDS", None)
print("LIVE (SIMULATED) CHECKS PASSED")
print("SERIES 3 CHECKS PASSED")

# ── Series 4: clients + parallel jobs (fake pipeline) + admin login ──────
import tempfile

# A) Clients: CRUD, assignment to jobs + monitors, delete-keeps-work.
r = client.post("/api/clients", json={
    "name": "Smoke Client", "default_caption_template": "bold",
    "default_brand_color": "#FF5733", "notes": "smoke"})
print("POST /api/clients ->", r.status_code)
assert r.status_code == 201
_client = r.json()
_cid = _client["id"]
assert _client["job_count"] == 0
assert _client["default_caption_template"] == "bold"
assert _client["default_brand_color"] == "#FF5733"

# An unknown client_id is rejected at the API boundary (no job created).
r = client.post("/api/jobs", json={
    "source_type": "youtube",
    "url": "https://www.youtube.com/watch?v=INVALID0000",
    "options": {"num_clips": 1}, "client_id": "no-such-client"})
assert r.status_code == 422
print("unknown client_id rejected OK (422)")

# A fabricated job + a monitor carrying the client.
_s4_job = {
    "id": "s4job", "source_type": "youtube",
    "source": "https://www.youtube.com/watch?v=INVALID0000",
    "source_path": None, "video_id": "INVALID0000",
    "thumbnail_url": None, "embed_url": None, "client_id": _cid,
    "status": "done", "step": "Complete", "error": None,
    "created_at": 1700000000.0, "started_at": 1700000000.0,
    "finished_at": 1700000060.0,
    "options": {"num_clips": 1, "language": None, "model": "base"},
    "clips": [],
}
with backend._store_lock:
    _jobs = backend._load_jobs()
    _jobs["s4job"] = _s4_job
    backend._save_jobs(_jobs)
_job = client.get("/api/jobs/s4job").json()
assert _job["client_id"] == _cid and _job["client_name"] == "Smoke Client"
_listing = client.get("/api/clients").json()
assert next(c for c in _listing if c["id"] == _cid)["job_count"] == 1
print("client assignment OK (job shows client_name, job_count = 1)")

_orig_listing4 = backend._list_channel_uploads
backend._list_channel_uploads = lambda ci, limit=8: {
    "channel_name": "S4 Channel", "channel_id": "UCs4",
    "entries": [{"video_id": "s4vid000001", "title": "S4 video",
                 "url": "https://www.youtube.com/watch?v=s4vid000001"}]}
try:
    r = client.post("/api/monitors", json={
        "channel_input": "@s4chan", "client_id": _cid,
        "options": {"num_clips": 2}})
    assert r.status_code == 201, r.text
    _s4_mon = r.json()
    assert _s4_mon["client_id"] == _cid
    assert _s4_mon["client_name"] == "Smoke Client"
finally:
    backend._list_channel_uploads = _orig_listing4
print("monitor client OK (monitor carries the workspace)")

# Renaming the client is reflected on the job at read time.
r = client.patch(f"/api/clients/{_cid}", json={"name": "Renamed Client"})
assert r.status_code == 200 and r.json()["name"] == "Renamed Client"
assert client.get("/api/jobs/s4job").json()["client_name"] == "Renamed Client"

# Deleting the client keeps its work — jobs/monitors become unassigned.
r = client.delete(f"/api/clients/{_cid}")
assert r.status_code == 204
_job = client.get("/api/jobs/s4job").json()
assert _job["client_id"] is None and _job["client_name"] is None
_mon = next(m for m in client.get("/api/monitors").json()
            if m["id"] == _s4_mon["id"])
assert _mon["client_id"] is None and _mon["client_name"] is None
assert client.delete(f"/api/monitors/{_s4_mon['id']}").status_code == 204
assert client.delete("/api/jobs/s4job").status_code == 204
assert all(c["id"] != _cid for c in client.get("/api/clients").json())
print("client delete OK (work kept, references nulled)")
print("CLIENT CHECKS PASSED")

# B) Parallel jobs: a tiny FAKE pipeline stands in via the
# CLIPPER_PIPELINE_SCRIPT test hook. It writes its own state file (with a
# step name unique to the job) into the job's private workdir, sleeps,
# and produces one clip — so the checks below prove per-job isolation:
# two jobs run at once, each reporting its OWN step (no cross-talk).
_FAKE_PIPELINE = '''
import json, os, sys, time
from pathlib import Path

args = sys.argv[1:]
out_dir = Path(args[args.index("--output-dir") + 1])
out_dir.mkdir(parents=True, exist_ok=True)
job_id = out_dir.name
workdir = Path(os.environ["CLIPPER_JOB_WORKDIR"])
state_file = Path(os.environ["CLIPPER_STATE_FILE"])
temp = workdir / "temp_work"
temp.mkdir(parents=True, exist_ok=True)
stem = "fake" + job_id
state = {"status": "running", "current_step": 2,
         "step_name": "FakeStep-" + job_id,
         "video_id": stem, "video_title": "Fake " + job_id, "clips": []}
state_file.write_text(json.dumps(state), encoding="utf-8")
time.sleep(3)
clip_name = stem + "_clip01_score50.mp4"
(out_dir / clip_name).write_bytes(b"fake mp4")
(out_dir / "render_summary.json").write_text(json.dumps({"clips": [
    {"clip_idx": 1, "filename": clip_name, "score": 0.5,
     "duration": 5.0, "size_mb": 0.1, "tracking_mode": "Fake"}]}),
    encoding="utf-8")
(temp / (stem + "_clips.json")).write_text(json.dumps([
    {"start": 0.0, "end": 5.0, "score": 0.5,
     "hook_text": "Fake hook " + job_id}]), encoding="utf-8")
state.update(status="complete", current_step=5, step_name="Complete")
state_file.write_text(json.dumps(state), encoding="utf-8")
'''
_fake_dir = tempfile.mkdtemp(prefix="fake_pipeline_")
_fake_path = os.path.join(_fake_dir, "fake_pipeline.py")
with open(_fake_path, "w", encoding="utf-8") as _fh:
    _fh.write(_FAKE_PIPELINE)


def _post_fake_job():
    r = client.post("/api/jobs", json={
        "source_type": "youtube",
        "url": "https://www.youtube.com/watch?v=FAKE0000000",
        "options": {"num_clips": 1}})
    assert r.status_code == 202, r.text
    return r.json()["id"]


def _wait_done(job_ids, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        states = {i: client.get(f"/api/jobs/{i}").json() for i in job_ids}
        if all(s["status"] in ("done", "failed") for s in states.values()):
            return states
        time.sleep(0.25)
    raise AssertionError(f"jobs did not finish: "
                         f"{ {i: s['status'] for i, s in states.items()} }")


os.environ["CLIPPER_PIPELINE_SCRIPT"] = _fake_path
_s4_jobs: list = []
try:
    backend._set_pool_limit(2)
    _pair = [_post_fake_job(), _post_fake_job()]
    _s4_jobs += _pair
    _both_running = False
    _steps: dict = {}
    _deadline = time.time() + 30
    while time.time() < _deadline:
        _states = {i: client.get(f"/api/jobs/{i}").json() for i in _pair}
        if all(s["status"] == "running" for s in _states.values()):
            _both_running = True
            _steps = {i: s["step_label"] for i, s in _states.items()}
            # The fake writes its state file a moment after the job
            # flips to running; keep sampling until each job's OWN step
            # shows up (that's the cross-talk assertion — a shared
            # state file could never produce two different steps).
            if all(_steps[i] == f"FakeStep-{i}" for i in _pair):
                break
        time.sleep(0.2)
    assert _both_running, "two jobs never ran at the same time"
    for _i in _pair:
        assert _steps[_i] == f"FakeStep-{_i}", _steps
    print("parallel steps OK ->", _steps)
    _states = _wait_done(_pair)
    for _i in _pair:
        assert _states[_i]["status"] == "done", _states[_i]
        assert _states[_i]["clips"][0]["title"] == f"Fake hook {_i}"
        # The job's private workspace exists and held its own state file.
        assert (backend._job_state_file(_i)).exists()
    print("parallel OK (2 jobs concurrent, own steps, own clips, no cross-talk)")

    backend._set_pool_limit(1)
    _pair2 = [_post_fake_job(), _post_fake_job()]
    _s4_jobs += _pair2
    _max_concurrent = 0
    _saw_queued_behind = False
    _deadline = time.time() + 60
    _states = {}
    while time.time() < _deadline:
        _states = {i: client.get(f"/api/jobs/{i}").json() for i in _pair2}
        _running = sum(1 for s in _states.values() if s["status"] == "running")
        _max_concurrent = max(_max_concurrent, _running)
        if _running == 1 and any(s["status"] == "queued"
                                 for s in _states.values()):
            _saw_queued_behind = True
        if all(s["status"] in ("done", "failed") for s in _states.values()):
            break
        time.sleep(0.2)
    assert all(s["status"] == "done" for s in _states.values()), _states
    assert _max_concurrent == 1, _max_concurrent
    assert _saw_queued_behind
    print("sequential OK (pool limit 1: second job queued until the first finished)")
finally:
    os.environ.pop("CLIPPER_PIPELINE_SCRIPT", None)
    backend._set_pool_limit(2)
    for _jid in _s4_jobs:
        client.delete(f"/api/jobs/{_jid}")
    # Deleting a job removes its private workspace too.
    for _jid in _s4_jobs:
        assert not backend._job_workdir(_jid).exists()
print("PARALLEL CHECKS PASSED")

# C) Optional admin login — BOTH modes. The ONLY switch is the
# CLIPPER_ADMIN_PASSWORD env var: unset (the default, and the state for
# every check above) means no gate anywhere.
assert not os.environ.get("CLIPPER_ADMIN_PASSWORD")
r = client.get("/api/auth/me")
print("GET /api/auth/me (no password set) ->", r.json())
assert r.json() == {"auth_required": False, "authenticated": True}
assert client.get("/api/jobs").status_code == 200
print("auth OFF OK (no password configured -> completely open, as before)")

os.environ["CLIPPER_ADMIN_PASSWORD"] = "smoke-secret"
os.environ["CLIPPER_LOGIN_LOCKOUT_SECONDS"] = "2"
try:
    r = client.get("/api/auth/me")
    assert r.json() == {"auth_required": True, "authenticated": False}
    assert client.get("/api/jobs").status_code == 401
    assert client.get("/api/health").status_code == 200  # health stays open
    for _ in range(2):  # a couple of failures don't lock anyone out
        r = client.post("/api/auth/login", json={"password": "wrong"})
        assert r.status_code == 401
    r = client.post("/api/auth/login", json={"password": "smoke-secret"})
    print("POST /api/auth/login (correct) ->", r.status_code)
    assert r.status_code == 200 and r.json()["authenticated"] is True
    assert client.get("/api/jobs").status_code == 200
    assert client.get("/api/auth/me").json()["authenticated"] is True
    print("auth ON OK (401 without login, wrong password rejected, "
          "correct password opens the API)")
    r = client.post("/api/auth/logout")
    assert r.status_code == 200
    assert client.get("/api/jobs").status_code == 401
    print("logout OK (API gated again)")
    # Lockout: 5 consecutive failures block even the right password…
    for _ in range(5):
        r = client.post("/api/auth/login", json={"password": "wrong"})
        assert r.status_code == 401
    r = client.post("/api/auth/login", json={"password": "smoke-secret"})
    print("POST /api/auth/login (during lockout) ->", r.status_code)
    assert r.status_code == 429
    time.sleep(2.3)  # …but only for the short lockout window.
    r = client.post("/api/auth/login", json={"password": "smoke-secret"})
    assert r.status_code == 200
    client.post("/api/auth/logout")
    print("auth lockout OK (5 failures -> brief block, then login works)")
finally:
    os.environ.pop("CLIPPER_ADMIN_PASSWORD", None)
    os.environ.pop("CLIPPER_LOGIN_LOCKOUT_SECONDS", None)
# Gate off again: the app is back to exactly its old open behaviour.
assert client.get("/api/jobs").status_code == 200
assert client.get("/api/auth/me").json()["auth_required"] is False
print("SERIES 4 CHECKS PASSED")

# ── Series 5: smart scene detection (review flow + tags + signals) ──────
import sys as _sys
from pathlib import Path

# A) Pure functions: focus reweighting arithmetic, candidate counts,
# heatmap overlap, the reaction heuristic, the tag parser.
_fs = backend._final_score
assert _fs("mixed", 80, {"category": "comedy", "score": 90},
           {"reaction": True, "replay_heat": 0.5}) == 80.0  # mixed = base
assert _fs("comedy", 80, {"category": "comedy", "score": 90},
           {"reaction": True, "replay_heat": 0.5}) == 94.5  # 84.5 + 6 + 4
assert _fs("comedy", 80, {"category": "emotional", "score": 60}, {}) == 65.0
assert _fs("educational", 80, {"category": "insightful", "score": 90}, {}) == 84.5
assert _fs("educational", 80, {"category": "comedy", "score": 60}, {}) == 65.0
assert _fs("comedy", 80, None, {"reaction": True, "replay_heat": None}) == 86.0
assert _fs("comedy", 100, {"category": "comedy", "score": 100},
           {"reaction": True, "replay_heat": 1.0}) == 100.0  # clamped
assert backend._candidate_count(1) == 5
assert backend._candidate_count(3) == 9
assert backend._candidate_count(7) == 15
assert backend._candidate_count(25) == 15
_hm = [{"start_time": 0, "end_time": 10, "value": 0.4},
       {"start_time": 10, "end_time": 20, "value": 0.9}]
assert backend._heatmap_replay(_hm, 5, 12) == 0.9
assert backend._heatmap_replay(_hm, 20, 30) is None
assert backend._heatmap_replay(None, 0, 10) is None
print("S5 reweight arithmetic OK (mixed/comedy/educational, bonuses, clamp)")

_sys.path.insert(0, str(backend.REPO_ROOT / "pipeline"))
import score_clips as _scorer

_fine = [0.2] * 40
_fine[30] = 0.05
_fine[33] = 0.9
assert _scorer.detect_reaction(_fine, 0.0, 10.0) is True   # dip -> spike, late
assert _scorer.detect_reaction([0.2] * 40, 0.0, 10.0) is False  # flat
_fine2 = [0.2] * 40
_fine2[33] = 0.9
assert _scorer.detect_reaction(_fine2, 0.0, 10.0) is False  # spike, no dip
assert _scorer.detect_reaction([0.0] * 40, 0.0, 10.0) is False  # silent
_words5 = [{"word": f"w{i}", "start": round(i * 0.45, 2),
            "end": round(i * 0.45 + 0.4, 2)} for i in range(240)]
_clips5 = _scorer.find_best_clips({"words": _words5}, top_n=3,
                                  energy_fine=[0.2] * 432)
assert _clips5 and all(c.get("reaction") is False for c in _clips5)
_clips5b = _scorer.find_best_clips({"words": _words5}, top_n=3)
assert all("reaction" not in c for c in _clips5b)  # absent without a track
print("S5 reaction heuristic OK (dip+spike pattern only, key absent otherwise)")

_tags = llm._parse_candidate_tags(
    '[{"id": "1", "category": "Comedy", "score": 140, "reason": "x"},'
    ' {"id": "2", "category": "weird", "score": -5, "reason": "y"},'
    ' {"id": "9", "category": "comedy", "score": 1, "reason": "z"}]',
    {"1", "2", "3"})
assert _tags["1"] == {"category": "comedy", "score": 100, "reason": "x"}
assert _tags["2"] == {"category": "general", "score": 0, "reason": "y"}
assert "9" not in _tags and "3" not in _tags
os.environ.pop("GEMINI_API_KEY", None)
try:
    llm.tag_candidates([{"id": "1", "hook": "h", "excerpt": "e"}])
    raise AssertionError("tag_candidates without a key must raise")
except llm.NotConfiguredError:
    pass
print("S5 tag parser OK (defensive parse, no-key raises NotConfiguredError)")

# B) The REAL pipeline honours --stop-after-scoring: with a cached
# transcript it scores, writes candidates.json and exits 0 — no render.
_ws5 = Path(tempfile.mkdtemp(prefix="s5_real_pipeline_"))
_shutil.copytree(backend.REPO_ROOT / "pipeline", _ws5 / "pipeline",
                 ignore=_shutil.ignore_patterns("__pycache__"))
(_ws5 / "temp_work").mkdir(parents=True)
_src5 = _ws5 / "realstop.mp4"
_sp.run([_ffmpeg, "-y", "-f", "lavfi",
         "-i", "color=c=teal:size=320x240:duration=3:rate=10",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
         "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
         str(_src5)], check=True, capture_output=True)
_words5b = []
for _i in range(300):
    _w = f"word{_i}" + ("." if _i % 15 == 14 else "")
    _words5b.append({"word": _w, "start": round(_i * 0.45, 2),
                     "end": round(_i * 0.45 + 0.4, 2)})
(_ws5 / "temp_work" / "realstop_transcript.json").write_text(
    _json.dumps({"language": "en", "duration": 135.0, "words": _words5b}),
    encoding="utf-8")
_out5 = _ws5 / "out"
_proc5 = _sp.run(
    [_sys.executable, str(_ws5 / "pipeline" / "run_pipeline.py"),
     "--file", str(_src5), "--output-dir", str(_out5),
     "--top-n", "5", "--stop-after-scoring", "--fetch-heatmap"],
    cwd=str(_ws5), capture_output=True, text=True, timeout=300)
print("real pipeline --stop-after-scoring rc ->", _proc5.returncode)
assert _proc5.returncode == 0, _proc5.stdout[-2000:] + _proc5.stderr[-1000:]
_cands5 = _json.loads((_out5 / "candidates.json").read_text(encoding="utf-8"))
assert len(_cands5) >= 1 and all(
    "start" in c and "end" in c and "score" in c for c in _cands5)
assert not (_out5 / "render_summary.json").exists()
assert not list(_out5.glob("*_clip*.mp4"))
_state5 = _json.loads((_ws5 / "pipeline_state.json").read_text(encoding="utf-8"))
assert "awaiting selection" in _state5["step_name"], _state5
print(f"real pipeline stop OK ({len(_cands5)} candidates, no render, "
      "state says awaiting selection)")
_shutil.rmtree(_ws5, ignore_errors=True)

# C) Review flow end-to-end with a Series 5 fake pipeline. The fake
# writes a REAL source video + transcript + scored clips, a heatmap.json
# (as --fetch-heatmap would), and — when --stop-after-scoring is passed —
# candidates.json instead of rendering. Selection renders then run the
# REAL render_clips.py, like the Series 2 trim checks.
_FAKE5 = '''
import json, os, shutil, subprocess, sys
from pathlib import Path

args = sys.argv[1:]
out_dir = Path(args[args.index("--output-dir") + 1])
out_dir.mkdir(parents=True, exist_ok=True)
job_id = out_dir.name
workdir = Path(os.environ["CLIPPER_JOB_WORKDIR"])
state_file = Path(os.environ["CLIPPER_STATE_FILE"])
temp = workdir / "temp_work"
temp.mkdir(parents=True, exist_ok=True)
stem = "s5fake" + job_id
(out_dir / "fake_argv.json").write_text(json.dumps(args), encoding="utf-8")

src = temp / (stem + ".mp4")
if not src.exists():
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi",
         "-i", "color=c=teal:size=360x640:duration=12:rate=10",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=12",
         "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src)],
        check=True, capture_output=True)
vocab = ["the", "secret", "hook", "nobody", "expected", "why", "did",
         "this", "happen", "five", "things", "missed"]
words = [{"word": w, "start": float(i), "end": i + 0.9}
         for i, w in enumerate(vocab)]
(temp / (stem + "_transcript.json")).write_text(json.dumps(
    {"language": "en", "duration": 12.0, "words": words}), encoding="utf-8")
scored = [
    {"start": 0.5, "end": 4.5, "duration": 4.0, "score": 0.5,
     "hook_text": "the secret hook nobody expected"},
    {"start": 4.5, "end": 8.5, "duration": 4.0, "score": 0.7,
     "hook_text": "why did this happen?", "reaction": True},
    {"start": 8.5, "end": 11.5, "duration": 3.0, "score": 0.6,
     "hook_text": "5 things you missed today"},
]
(temp / (stem + "_clips.json")).write_text(json.dumps(scored),
                                           encoding="utf-8")
(out_dir / "heatmap.json").write_text(json.dumps([
    {"start_time": 0, "end_time": 6, "value": 0.3},
    {"start_time": 6, "end_time": 12, "value": 0.85}]), encoding="utf-8")
state = {"status": "running", "current_step": 3,
         "step_name": "Scoring clip candidates",
         "video_id": stem, "video_title": "S5 Fake " + job_id,
         "clips": scored}
if "--stop-after-scoring" in args:
    state["step_name"] = "Scoring complete \\u2014 awaiting selection"
    state_file.write_text(json.dumps(state), encoding="utf-8")
    (out_dir / "candidates.json").write_text(json.dumps(scored),
                                             encoding="utf-8")
    sys.exit(0)
clip_name = stem + "_clip01_score70.mp4"
shutil.copyfile(src, out_dir / clip_name)
(out_dir / "render_summary.json").write_text(json.dumps({"clips": [
    {"clip_idx": 1, "filename": clip_name, "score": 0.7,
     "duration": 4.0, "size_mb": 0.1, "tracking_mode": "Fake"}]}),
    encoding="utf-8")
state.update(status="complete", current_step=5, step_name="Complete")
state_file.write_text(json.dumps(state), encoding="utf-8")
'''
_fake5_dir = tempfile.mkdtemp(prefix="fake5_pipeline_")
_fake5_path = os.path.join(_fake5_dir, "fake5_pipeline.py")
with open(_fake5_path, "w", encoding="utf-8") as _fh:
    _fh.write(_FAKE5)


def _wait_status(job_id, targets, timeout=120):
    deadline = time.time() + timeout
    job = {}
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in targets:
            return job
        time.sleep(0.3)
    raise AssertionError(f"job {job_id} stuck at {job.get('status')}")


def _post_s5_job(options):
    r = client.post("/api/jobs", json={
        "source_type": "youtube",
        "url": "https://www.youtube.com/watch?v=FAKE5000000",
        "options": options})
    assert r.status_code == 202, r.text
    return r.json()["id"]


_s5_jobs: list = []
os.environ["CLIPPER_PIPELINE_SCRIPT"] = _fake5_path
os.environ.pop("GEMINI_API_KEY", None)
try:
    # Review mode, no Gemini key: candidates pause the job; ranking is
    # base + signal bonuses (comedy focus): cand2 70+6+8*0.85 = 82.8,
    # cand3 60+8*0.85 = 66.8, cand1 50+8*0.3 = 52.4.
    _j1 = _post_s5_job({"num_clips": 1, "selection_mode": "review",
                        "focus": "comedy"})
    _s5_jobs.append(_j1)
    _job = _wait_status(_j1, ("awaiting_selection", "failed"))
    print("S5 review job ->", _job["status"], "| ai_status:", _job["ai_status"])
    assert _job["status"] == "awaiting_selection", _job
    assert _job["selection_mode_effective"] == "review"
    assert _job["ai_status"] == "not_configured"
    _cands = _job["candidates"]
    assert len(_cands) == 3, _cands
    assert [c["candidate_id"] for c in _cands] == ["2", "3", "1"], _cands
    _by_id = {c["candidate_id"]: c for c in _cands}
    assert _by_id["2"]["final_score"] == 82.8, _by_id["2"]
    assert _by_id["3"]["final_score"] == 66.8, _by_id["3"]
    assert _by_id["1"]["final_score"] == 52.4, _by_id["1"]
    assert _by_id["2"]["signals"]["reaction"] is True
    assert _by_id["1"]["signals"]["reaction"] is None
    assert _by_id["2"]["signals"]["replay_heat"] == 0.85
    assert _by_id["1"]["base_score"] == 50.0
    assert _by_id["1"]["tags"] is None
    assert "secret" in _by_id["1"]["excerpt"]
    _argv = _json.loads((backend.OUTPUTS_DIR / _j1 / "fake_argv.json")
                        .read_text(encoding="utf-8"))
    assert "--stop-after-scoring" in _argv and "--fetch-heatmap" in _argv
    assert _argv[_argv.index("--top-n") + 1] == "5"  # candidate_count(1)
    print("review pause OK (3 candidates, reweighted order 2>3>1, "
          "signals + heat plumbed, no-key ai_status)")

    # Unknown candidate -> 422; the job stays awaiting.
    r = client.post(f"/api/jobs/{_j1}/select",
                    json={"candidate_ids": ["99"]})
    assert r.status_code == 422, r.status_code
    # Select candidate 2 -> real single-clip renders -> done with 1 clip.
    r = client.post(f"/api/jobs/{_j1}/select",
                    json={"candidate_ids": ["2"]})
    print("POST select ->", r.status_code)
    assert r.status_code == 202, r.text
    _job = _wait_status(_j1, ("done", "failed"), timeout=180)
    print("after select ->", _job["status"], "| clips:", len(_job["clips"]))
    assert _job["status"] == "done", _job.get("error")
    assert len(_job["clips"]) == 1
    _clip = _job["clips"][0]
    assert _clip["start"] == 4.5 and _clip["end"] == 8.5
    assert _clip["title"] == "why did this happen?"
    assert _clip["tags"] is None
    assert _clip["thumbnail_url"]  # thumbnails built for selected clips
    r = client.get(f"/api/jobs/{_j1}/clips/{_clip['clip_id']}/file")
    assert r.status_code == 200 and len(r.content) > 1000
    print("selection render OK (picked candidate rendered, job done)")
    # Select again on a finished job -> 409.
    r = client.post(f"/api/jobs/{_j1}/select",
                    json={"candidate_ids": ["1"]})
    assert r.status_code == 409, r.status_code
    print("select-after-done OK (409)")

    # An awaiting job deletes like any other job.
    _j2 = _post_s5_job({"num_clips": 1, "selection_mode": "review"})
    _job = _wait_status(_j2, ("awaiting_selection", "failed"))
    assert _job["status"] == "awaiting_selection"
    assert client.delete(f"/api/jobs/{_j2}").status_code == 204
    assert client.get(f"/api/jobs/{_j2}").status_code == 404
    print("awaiting-job delete OK (204, record + workspace gone)")

    # Stubbed Gemini tagging: tags land on candidates, the comedy
    # formula re-ranks (cand1: 0.55*50 + 0.45*100 + 8*0.3 = 74.9), and
    # the picked clip carries its tags into the done job.
    _tag_payload = [
        {"id": "1", "category": "comedy", "score": 100,
         "reason": "pure punchline energy throughout"},
        {"id": "2", "category": "comedy", "score": 40,
         "reason": "mildly amusing question hook"},
        {"id": "3", "category": "insightful", "score": 80,
         "reason": "useful list of missed details"},
    ]
    _tag_body = {"candidates": [{"content": {"parts": [
        {"text": _json.dumps(_tag_payload)}]}}]}

    class _FakeResp5:
        def read(self):
            return _json.dumps(_tag_body).encode()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    _orig_urlopen5 = _urlreq.urlopen
    _urlreq.urlopen = lambda req, timeout=None: _FakeResp5()
    os.environ["GEMINI_API_KEY"] = "smoke-test-key"
    try:
        _j3 = _post_s5_job({"num_clips": 1, "selection_mode": "review",
                            "focus": "comedy"})
        _s5_jobs.append(_j3)
        _job = _wait_status(_j3, ("awaiting_selection", "failed"))
        assert _job["status"] == "awaiting_selection", _job
        assert _job["ai_status"] == "ready", _job["ai_status"]
        _by_id = {c["candidate_id"]: c for c in _job["candidates"]}
        assert _by_id["1"]["tags"]["category"] == "comedy"
        assert _by_id["1"]["tags"]["score"] == 100
        assert _by_id["1"]["final_score"] == 74.9, _by_id["1"]
        assert _by_id["2"]["final_score"] == 69.3, _by_id["2"]
        assert _job["candidates"][0]["candidate_id"] == "1"  # re-ranked
        print("stubbed tagging OK (tags on candidates, comedy re-rank, "
              "ai_status ready)")
        r = client.post(f"/api/jobs/{_j3}/select",
                        json={"candidate_ids": ["1"]})
        assert r.status_code == 202
        _job = _wait_status(_j3, ("done", "failed"), timeout=180)
        assert _job["status"] == "done", _job.get("error")
        assert _job["clips"][0]["tags"]["category"] == "comedy"
        print("tag carry-through OK (selected clip keeps its scene tag)")
    finally:
        _urlreq.urlopen = _orig_urlopen5
        os.environ.pop("GEMINI_API_KEY", None)

    # Auto mode with the same fake: no split flag, end-to-end done,
    # background tagging reports not_configured without a key.
    _j4 = _post_s5_job({"num_clips": 1, "selection_mode": "auto"})
    _s5_jobs.append(_j4)
    _job = _wait_status(_j4, ("done", "failed"))
    assert _job["status"] == "done", _job
    assert _job["selection_mode_effective"] == "auto"
    _argv = _json.loads((backend.OUTPUTS_DIR / _j4 / "fake_argv.json")
                        .read_text(encoding="utf-8"))
    assert "--stop-after-scoring" not in _argv
    _deadline = time.time() + 30
    while (time.time() < _deadline
           and _job["ai_status"] in (None, "generating")):
        time.sleep(0.3)
        _job = client.get(f"/api/jobs/{_j4}").json()
    assert _job["ai_status"] == "not_configured", _job["ai_status"]
    assert _job["clips"][0]["tags"] is None
    print("auto mode OK (no split, done end-to-end, clip tagging state set)")
finally:
    os.environ.pop("CLIPPER_PIPELINE_SCRIPT", None)
    for _jid in _s5_jobs:
        client.delete(f"/api/jobs/{_jid}")
print("SERIES 5 CHECKS PASSED")

print("SMOKE TEST PASSED")
