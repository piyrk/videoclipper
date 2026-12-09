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

print("SMOKE TEST PASSED")
