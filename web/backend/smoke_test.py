#!/usr/bin/env python3
"""Smoke test for the web backend — does NOT download or transcribe a real
video. It posts a job with an unreachable YouTube URL and expects the job to
land in 'failed' (pipeline error) while the API itself stays healthy."""
import time

from fastapi.testclient import TestClient

import shutil
import sys
import tempfile
from pathlib import Path

_sandbox = tempfile.TemporaryDirectory(prefix="clipper_smoke_repo_")
_source = Path(__file__).resolve().parent
_root = Path(_sandbox.name)
_backend = _root / "web" / "backend"
_backend.mkdir(parents=True)
for _module in ("app.py", "feedback.py", "llm.py", "reviewer.py", "state_store.py"):
    shutil.copy2(_source / _module, _backend)
shutil.copytree(_source.parents[1] / "pipeline", _root / "pipeline",
                ignore=shutil.ignore_patterns("__pycache__"))
sys.path.insert(0, str(_backend))
import os
os.environ["CLIPPER_TEST_MODE"] = "1"
os.environ["CLIPPER_MIN_FREE_BYTES"] = "0"
from app import app

client = TestClient(app)

# Series 6: the whole suite runs against a throwaway feedback store so
# smoke jobs never pollute the real training dataset (feedback.jsonl).
import tempfile as _tf_top
from pathlib import Path as _Path_top

import feedback as _feedback_top

_feedback_top.FEEDBACK_FILE = (
    _Path_top(_tf_top.mkdtemp(prefix="clipper_smoke_")) / "feedback.jsonl")

r = client.get("/api/health")
print("GET /api/health ->", r.status_code, r.json())
assert r.status_code == 200 and r.json()["status"] == "ok"

_fail_script = _root / "fail_pipeline.py"
_fail_script.write_text("import sys; print('Intentional smoke pipeline failure'); sys.exit(1)\n")
os.environ["CLIPPER_PIPELINE_SCRIPT"] = str(_fail_script)
r = client.post("/api/jobs", json={
    "source_type": "youtube",
    "url": "https://www.youtube.com/watch?v=INVALID0000",
    "options": {"num_clips": 3},
})
print("POST /api/jobs ->", r.status_code, r.json())
assert r.status_code == 202
job_id = r.json()["id"]
_checks = client.get("/api/diagnostics").json()
assert len(_checks) == 10 and all(c["ready"] or c["fix"] for c in _checks)
# VRAM guard: GPU check carries machine-readable vram_gb (float or None
# when undetectable — sandbox has no GPU), health mirrors it. Warning
# only; nothing here may change a model choice.
_gpu = next(c for c in _checks if c["name"] == "GPU / CUDA")
assert "vram_gb" in _gpu and (_gpu["vram_gb"] is None or _gpu["vram_gb"] > 0), _gpu
assert client.get("/api/health").json()["gpu_vram_gb"] == _gpu["vram_gb"]
print("VRAM guard diagnostics OK -> vram_gb:", _gpu["vram_gb"])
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
os.environ.pop("CLIPPER_PIPELINE_SCRIPT", None)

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
probe_log.write_text(
    "[download]  12.4% of    2.47GiB at   11.83MiB/s ETA 03:07\n"
    "[download]  30.1% of    2.47GiB at   13.10MiB/s ETA 02:14\n",
    encoding="utf-8")
assert backend._step_progress(probe, 0) == 30.1  # Ingesting: yt-dlp %
probe_log.unlink(missing_ok=True)
print("step_progress parser OK (download 30.1%, transcribe 45.2%, render 2/4 = 50%)")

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

# ── Factory P0: mandatory human approval ────────────────────────────────────
# A fresh clip is pending; publishing it must be refused by the BACKEND
# (403), not just hidden in the UI. Rejected also refuses. Only an
# explicit approve decision (persisted, timestamped) opens the gate.
assert backend.JobOptions().model == "medium", "factory default model"
assert backend._initial_max_parallel() == 1 or os.environ.get("CLIPPER_MAX_PARALLEL"), \
    "one GPU-heavy worker by default"
assert backend._restart_requeue_allowed({}) is True
assert backend._restart_requeue_allowed({"restart_count": 1}) is False
r = client.get(f"/api/jobs/{fab_id}")
assert r.json()["clips"][0]["approval"] == {"status": "pending", "decided_at": None}
r = client.post(f"/api/jobs/{fab_id}/clips/1/publish", json={"platform": "youtube"})
print("POST publish pending clip ->", r.status_code)
assert r.status_code == 403 and "not approved" in r.json()["detail"]
r = client.post(f"/api/jobs/{fab_id}/clips/1/approval", json={"decision": "rejected"})
assert r.status_code == 200
_appr = r.json()["clips"][0]["approval"]
assert _appr["status"] == "rejected" and _appr["decided_at"] > 0
r = client.post(f"/api/jobs/{fab_id}/clips/1/publish", json={"platform": "youtube"})
assert r.status_code == 403, "rejected clip must never publish"
r = client.post(f"/api/jobs/{fab_id}/clips/approval",
                json={"clip_ids": ["1"], "decision": "approved"})
assert r.status_code == 200
assert r.json()["clips"][0]["approval"]["status"] == "approved"
# Trim invalidation: editing the rendered clip resets approval.
backend._invalidate_clip_approval(fab_id, "1")
r = client.get(f"/api/jobs/{fab_id}")
assert r.json()["clips"][0]["approval"]["status"] == "pending"
r = client.post(f"/api/jobs/{fab_id}/clips/1/approval", json={"decision": "approved"})
assert r.status_code == 200
# Health exposes GPU + worker state (values may be None without a GPU).
_h = client.get("/api/health").json()
assert "gpu" in _h and _h["workers"]["limit"] >= 1 and "queued" in _h["workers"]
print("FACTORY P0 APPROVAL CHECKS PASSED")

# Reject & delete ALL clips of a job (explicit user call): unpublished
# clips are rejected+deleted with their files; published and
# mid-publish clips are KEPT and counted, history preserved.
_purge_id = "smokepurge1"
_purge_dir = backend.OUTPUTS_DIR / _purge_id
_purge_dir.mkdir(parents=True, exist_ok=True)
for _n in ("a.mp4", "b.mp4", "c.mp4", "a_thumb.jpg"):
    (_purge_dir / _n).write_bytes(b"x")
_purge_job = {
    "id": _purge_id, "source_type": "youtube",
    "source": "https://www.youtube.com/watch?v=INVALID0000",
    "status": "done", "step": "Complete", "error": None,
    "created_at": 1700000000.0, "started_at": 1700000000.0,
    "finished_at": 1700000060.0,
    "options": {"num_clips": 3, "language": None, "model": "base"},
    "clips": [
        {"clip_id": "1", "title": "Drop me", "score": 0.4,
         "duration": 10.0, "filename": "a.mp4",
         "thumbnail_file": "a_thumb.jpg"},
        {"clip_id": "2", "title": "Published", "score": 0.9,
         "duration": 10.0, "filename": "b.mp4",
         "publish": {"youtube": {"status": "published",
                                 "url": "https://youtu.be/x"}}},
        {"clip_id": "3", "title": "Publishing", "score": 0.8,
         "duration": 10.0, "filename": "c.mp4",
         "publish": {"instagram": {"status": "publishing"}}},
    ],
}
with backend._store_lock:
    _jobs = backend._load_jobs()
    _jobs[_purge_id] = _purge_job
    backend._save_jobs(_jobs)
r = client.post(f"/api/jobs/{_purge_id}/clips/reject-delete-all")
assert r.status_code == 200, r.text
_body = r.json()
assert _body["deleted"] == 1, _body
assert _body["skipped_published"] == 1, _body
assert _body["skipped_publishing"] == 1, _body
assert [c["clip_id"] for c in _body["job"]["clips"]] == ["2", "3"]
assert not (_purge_dir / "a.mp4").exists()
assert not (_purge_dir / "a_thumb.jpg").exists()
assert (_purge_dir / "b.mp4").exists() and (_purge_dir / "c.mp4").exists()
with backend._store_lock:
    _stored = backend._load_jobs()[_purge_id]
assert _stored["clip_deletions"][0]["decision"] == "rejected"
assert _stored["clip_deletions"][0]["clip_id"] == "1"
r = client.post("/api/jobs/nope/clips/reject-delete-all")
assert r.status_code == 404
print("REJECT-DELETE-ALL CHECKS PASSED")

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
for _reason, _action in [("403 insufficient scopes", "grant upload"),
                         ("invalid_grant", "sign in again"),
                         ("No module named moviepy.editor", "pip install")]:
    _hint = backend._publish_error_tail("Traceback (most recent call last):\n" + _reason)
    assert _action in _hint and "Traceback" not in _hint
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
backend.TEMP_WORK_DIR.mkdir(exist_ok=True)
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

# ── Factory P1: sub-scores, duplicate-overlap rejection, keyframes ─────────
# Sub-scores ride along on every scored clip, ints in 0-100, and the
# question/energy opening out-hooks the quiet tail.
for _c in _clips_a:
    _sub = _c["sub_scores"]
    assert set(_sub) == {"hook", "emotion", "clarity", "shareability"}, _sub
    assert all(isinstance(v, int) and 0 <= v <= 100 for v in _sub.values()), _sub
assert _qa["sub_scores"]["hook"] > 0
assert _sc.score_window([], 0, 0)["sub_scores"] == {
    "hook": 0, "emotion": 0, "clarity": 0, "shareability": 0}
print("P1 sub-scores OK (present, int 0-100, empty window zeros)")

# Overlap = overlap/min-duration (symmetric): a short clip fully
# inside a long selected one is a duplicate (ratio 1.0), exactly 50%
# is kept, >50% is rejected and the next best backfills.
assert _sc.overlap_ratio({"start": 10, "end": 20},
                         {"start": 0, "end": 100}) == 1.0
assert _sc.overlap_ratio({"start": 0, "end": 60},
                         {"start": 30, "end": 90}) == 0.5
assert _sc.overlap_ratio({"start": 0, "end": 10},
                         {"start": 20, "end": 30}) == 0.0
_p1_cands = [{"start": 0, "end": 60, "score": 0.9},
             {"start": 10, "end": 40, "score": 0.8},    # inside #1 -> reject
             {"start": 100, "end": 160, "score": 0.7},  # backfill
             {"start": 120, "end": 180, "score": 0.6}]  # 40/60 overlap -> reject
_p1_sel = _sc.select_non_overlapping(_p1_cands, 3)
assert [(c["start"], c["end"]) for c in _p1_sel] == [(0, 60), (100, 160)], _p1_sel
assert len(_sc.select_non_overlapping(
    [{"start": 0, "end": 60}, {"start": 30, "end": 90}], 2)) == 2
print("P1 overlap rejection OK (>50% of shorter rejected, backfilled)")

# Keyframes endpoint: real 6s clip -> 3 cached JPEGs (start/mid/end)
# for both a rendered clip and a review candidate; unknown ids 404;
# a missing clip file fails soft with an empty list, never a 500.
_p1_dir = backend.OUTPUTS_DIR / "p1keyframes"
_p1_dir.mkdir(parents=True, exist_ok=True)
_p1_src = _p1_dir / "src.mp4"
_sp.run([_ffmpeg, "-y", "-f", "lavfi", "-i",
         "color=c=blue:s=180x320:d=6:r=10", "-pix_fmt", "yuv420p",
         str(_p1_src)], capture_output=True, check=True)
_shutil.copy2(_p1_src, _p1_dir / "clip1.mp4")
_p1_job = {
    "id": "p1keyframes", "source_type": "upload", "source": "src.mp4",
    "source_path": str(_p1_src), "video_id": None,
    "thumbnail_url": None, "embed_url": None,
    "status": "awaiting_selection", "step": "Awaiting selection",
    "error": None, "created_at": 1700000000.0,
    "started_at": 1700000000.0, "finished_at": None,
    "options": {"num_clips": 1, "language": None, "model": "medium"},
    "clips": [{"clip_id": "1", "title": "P1 clip", "score": 0.5,
               "duration": 6.0, "filename": "clip1.mp4", "size_mb": 0.1,
               "tracking_mode": None,
               "sub_scores": {"hook": 80, "emotion": 70, "clarity": 90,
                              "shareability": 75}},
              {"clip_id": "2", "title": "Missing file", "score": 0.4,
               "duration": 6.0, "filename": "gone.mp4", "size_mb": None,
               "tracking_mode": None}],
    "candidates": [{"candidate_id": "1", "start": 1.0, "end": 5.0,
                    "duration": 4.0, "hook_title": "P1 candidate",
                    "base_score": 50.0, "excerpt": "", "tags": None,
                    "signals": {}, "final_score": 50.0, "agent": None,
                    "sub_scores": {"hook": 60, "emotion": 55,
                                   "clarity": 65, "shareability": 58}}],
}
with backend._store_lock:
    _jobs = backend._load_jobs()
    _jobs["p1keyframes"] = _p1_job
    backend._save_jobs(_jobs)
r = client.get("/api/jobs/p1keyframes/clips/1/keyframes")
assert r.status_code == 200 and len(r.json()["keyframes"]) == 3, r.text
for _url in r.json()["keyframes"]:
    _fr = client.get(_url)
    assert _fr.status_code == 200
    assert _fr.headers["content-type"].startswith("image/jpeg")
    assert _fr.content[:2] == b"\xff\xd8"  # JPEG magic
# Second call reuses the cache (same URLs, still 3).
assert client.get("/api/jobs/p1keyframes/clips/1/keyframes").json() == r.json()
r = client.get("/api/jobs/p1keyframes/candidates/1/keyframes")
assert r.status_code == 200 and len(r.json()["keyframes"]) == 3, r.text
assert client.get(r.json()["keyframes"][1]).status_code == 200
# Job payload carries sub_scores + cached keyframe URLs additively.
_p1_out = client.get("/api/jobs/p1keyframes").json()
assert _p1_out["clips"][0]["sub_scores"]["hook"] == 80
assert len(_p1_out["clips"][0]["keyframes"]) == 3
assert _p1_out["clips"][1]["sub_scores"] is None
assert _p1_out["candidates"][0]["sub_scores"]["clarity"] == 65
assert len(_p1_out["candidates"][0]["keyframes"]) == 3
# Fail-soft + 404 safety.
r = client.get("/api/jobs/p1keyframes/clips/2/keyframes")
assert r.status_code == 200 and r.json() == {"keyframes": []}, r.text
assert client.get("/api/jobs/nope/clips/1/keyframes").status_code == 404
assert client.get("/api/jobs/p1keyframes/clips/99/keyframes").status_code == 404
assert client.get(
    "/api/jobs/p1keyframes/candidates/99/keyframes").status_code == 404
assert client.get(
    "/api/jobs/p1keyframes/clips/1/keyframes/9").status_code == 404
assert client.delete("/api/jobs/p1keyframes").status_code == 204
print("P1 keyframes OK (3 cached JPEGs clip+candidate, 404/empty-safe)")
print("FACTORY P1 CHECKS PASSED")

# B) Channel monitors — the yt-dlp listing is stubbed; no network.
_orig_listing = backend._list_channel_uploads
_listings: dict = {}


def _entry(vid, title):
    return {"video_id": vid, "title": title,
            "url": f"https://www.youtube.com/watch?v={vid}"}


def _fake_listing(channel_input, limit=8):
    return {"channel_name": "Smoke Channel", "channel_id": "UCsmoke",
            "entries": [dict(e) for e in _listings.get(channel_input, [])]}


from unittest.mock import patch as _patch_monitor
_monitor_queue = _patch_monitor.object(backend._job_queue, "put")
_monitor_queue.start()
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
    _monitor_queue.stop()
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


# Exercise recording, cutting and child creation without downloading Whisper
# or occupying the worker pool used by the parallelism checks below.
from unittest.mock import patch as _patch_live
_live_queue = _patch_live.object(backend._job_queue, "put")
_queued_windows = _live_queue.start()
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
_live_queue.stop()
assert _queued_windows.call_count == 3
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
         "video_id": stem, "video_title": "Fake " + job_id, "source_channel": "Channel", "source_duration": 70, "clips": []}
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
    assert _both_running, [(s["status"], s["error"]) for s in _states.values()]
    for _i in _pair:
        assert _steps[_i] == f"FakeStep-{_i}", _steps
    print("parallel steps OK ->", _steps)
    _states = _wait_done(_pair)
    for _i in _pair:
        assert _states[_i]["status"] == "done", _states[_i]
        assert _states[_i]["clips"][0]["title"] == f"Fake hook {_i}"
        assert _states[_i]["source_title"] == "Fake " + _i
        assert _states[_i]["source_channel"] == "Channel" and _states[_i]["source_duration"] == 70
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

# B2) Cancel/delete kills the running process TREE (2026-12-15 incident:
# a deleted 132-min job kept eating GPU because delete never stopped
# the pipeline). Fake pipeline spawns a child sleeper (like ffmpeg /
# Whisper under the real pipeline), records both PIDs, then sleeps
# 120 s. Deleting the job must kill BOTH, fast, and clean up.
_FAKE_SLEEPER = '''
import json, os, subprocess, sys, time
from pathlib import Path
child = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(120)"])
Path(os.environ["CLIPPER_JOB_WORKDIR"], "pids.json").write_text(
    json.dumps({"pid": os.getpid(), "child_pid": child.pid}),
    encoding="utf-8")
print("sleeper pipeline running", flush=True)
time.sleep(120)
'''
_sleeper_path = os.path.join(_fake_dir, "fake_sleeper_pipeline.py")
with open(_sleeper_path, "w", encoding="utf-8") as _fh:
    _fh.write(_FAKE_SLEEPER)


def _pid_alive(pid):
    if os.name == "nt":
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


os.environ["CLIPPER_PIPELINE_SCRIPT"] = _sleeper_path
try:
    _sleep_id = _post_fake_job()
    _pids = None
    _deadline = time.time() + 30
    while time.time() < _deadline:
        _pid_file = backend._job_workdir(_sleep_id) / "pids.json"
        if _pid_file.exists() and backend._job_processes.get(_sleep_id):
            _pids = _json.loads(_pid_file.read_text(encoding="utf-8"))
            break
        time.sleep(0.2)
    assert _pids, "sleeper pipeline never registered / wrote pids"
    assert _pid_alive(_pids["pid"]) and _pid_alive(_pids["child_pid"])
    _t0 = time.time()
    r = client.delete(f"/api/jobs/{_sleep_id}")
    _delete_seconds = time.time() - _t0
    assert r.status_code == 204, r.text
    assert _delete_seconds < 30, _delete_seconds  # not the 120 s sleep
    _deadline = time.time() + 10
    while time.time() < _deadline and (
            _pid_alive(_pids["pid"]) or _pid_alive(_pids["child_pid"])):
        time.sleep(0.2)
    assert not _pid_alive(_pids["pid"]), "pipeline survived delete"
    assert not _pid_alive(_pids["child_pid"]), "child survived delete"
    assert not backend._job_processes.get(_sleep_id)
    assert client.get(f"/api/jobs/{_sleep_id}").status_code == 404
    assert not backend._job_workdir(_sleep_id).exists()
    print(f"cancel-kill OK (delete in {_delete_seconds:.1f}s killed "
          f"pipeline pid {_pids['pid']} + child {_pids['child_pid']})")
finally:
    os.environ.pop("CLIPPER_PIPELINE_SCRIPT", None)
print("CANCEL-KILL CHECKS PASSED")

# B3) Pause/resume: a fake two-stage pipeline honouring the pause flag
# file exactly like run_pipeline.wait_if_paused (between stages only).
_FAKE_PAUSABLE = """
import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
out_dir = Path(args[args.index("--output-dir") + 1])
out_dir.mkdir(parents=True, exist_ok=True)
job_id = out_dir.name
workdir = Path(os.environ["CLIPPER_JOB_WORKDIR"])
state_file = Path(os.environ["CLIPPER_STATE_FILE"])
pause_file = Path(os.environ["CLIPPER_PAUSE_FILE"])
temp = workdir / "temp_work"; temp.mkdir(parents=True, exist_ok=True)
stem = "fake" + job_id
def state(**kw):
    base = {"status": "running", "current_step": 2, "step_name": "Stage1",
            "video_id": stem, "video_title": "Fake " + job_id,
            "source_channel": "Channel", "source_duration": 70,
            "clips": [], "paused": False}
    base.update(kw); state_file.write_text(json.dumps(base), encoding="utf-8")
state()
(workdir / "stage1.done").write_text("1", encoding="utf-8")
time.sleep(2)  # stage 1 running: a pause click now must NOT freeze it
if pause_file.exists():
    state(paused=True, step_name="Paused — next: Stage2")
    while pause_file.exists():
        time.sleep(0.2)
    state(step_name="Stage2")
(workdir / "stage2.done").write_text("1", encoding="utf-8")
clip_name = stem + "_clip01_score50.mp4"
(out_dir / clip_name).write_bytes(b"fake mp4")
(out_dir / "render_summary.json").write_text(json.dumps({"clips": [
    {"clip_idx": 1, "filename": clip_name, "score": 0.5,
     "duration": 5.0, "size_mb": 0.1, "tracking_mode": "Fake"}]}),
    encoding="utf-8")
(temp / (stem + "_clips.json")).write_text(json.dumps([
    {"start": 0.0, "end": 5.0, "score": 0.5,
     "hook_text": "Fake hook " + job_id}]), encoding="utf-8")
state(status="complete", current_step=5, step_name="Complete")
"""
_pausable_path = os.path.join(_fake_dir, "fake_pausable_pipeline.py")
with open(_pausable_path, "w", encoding="utf-8") as _fh:
    _fh.write(_FAKE_PAUSABLE)
os.environ["CLIPPER_PIPELINE_SCRIPT"] = _pausable_path
try:
    _pause_id = _post_fake_job()
    _deadline = time.time() + 30
    while time.time() < _deadline and not (
            backend._job_workdir(_pause_id) / "stage1.done").exists():
        time.sleep(0.2)
    r = client.post(f"/api/jobs/{_pause_id}/pause")
    assert r.status_code == 200, r.text
    assert r.json()["pause_requested"] is True
    # Stage boundary: paused flips true, stage 2 must not start.
    _deadline = time.time() + 30
    _seen_paused = False
    while time.time() < _deadline:
        _j = client.get(f"/api/jobs/{_pause_id}").json()
        if _j["paused"]:
            _seen_paused = True
            break
        time.sleep(0.25)
    assert _seen_paused, _j
    time.sleep(2)
    assert not (backend._job_workdir(_pause_id) / "stage2.done").exists(), \
        "stage 2 started while paused"
    assert client.get(f"/api/jobs/{_pause_id}").json()["status"] == "running"
    r = client.post(f"/api/jobs/{_pause_id}/resume")
    assert r.status_code == 200 and r.json()["pause_requested"] is False
    _states = _wait_done([_pause_id])
    assert _states[_pause_id]["status"] == "done", _states[_pause_id]
    assert _states[_pause_id]["paused"] is False
    # Guards: done job cannot pause; non-paused cannot resume; 404s.
    assert client.post(f"/api/jobs/{_pause_id}/pause").status_code == 409
    assert client.post(f"/api/jobs/{_pause_id}/resume").status_code == 409
    assert client.post("/api/jobs/nope123/pause").status_code == 404
    client.delete(f"/api/jobs/{_pause_id}")
    print("pause/resume OK (held at stage boundary, resumed to done)")
finally:
    os.environ.pop("CLIPPER_PIPELINE_SCRIPT", None)
print("PAUSE CHECKS PASSED")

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
    # The detail poll must show Rendering, not the pipeline state
    # file's stale "Scoring complete — awaiting selection" (the
    # 2026-12-11 stuck-looking render). Complete is also fine if
    # the render somehow finished before this poll.
    _sel_job = client.get(f"/api/jobs/{_j1}").json()
    assert "awaiting selection" not in (_sel_job["step_label"] or ""), _sel_job
    assert _sel_job["step_index"] >= 3, _sel_job
    print("selection-render step label OK ->", _sel_job["step_label"])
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

# ── Series 6: model brain (feedback dataset + visual signals + rubric) ──
import hashlib as _hashlib6

import feedback as _fb6

# A) Pure functions: clip_key, torn-line-tolerant reads, summary counts.
assert _fb6.clip_key("job1", 4.5, 8.5) == _fb6.clip_key("job1", 4.50, 8.50)
assert _fb6.clip_key("job1", 4.5, 8.5) == _hashlib6.sha1(
    b"job1|4.50|8.50").hexdigest()[:12]
assert _fb6.clip_key("job1", None, 8.5) is None
_fb6_dir = tempfile.mkdtemp(prefix="s6_feedback_")
_fb6_orig = _fb6.FEEDBACK_FILE
_fb6.FEEDBACK_FILE = Path(_fb6_dir) / "feedback.jsonl"
try:
    assert _fb6.append_rows([
        {"type": "review_decision", "clip_key": "k1", "selected": True},
        {"type": "review_decision", "clip_key": "k2", "selected": False},
        {"type": "performance", "clip_key": "k1", "views": 5},
        {"type": "auto_outcome", "clip_key": "k3", "selected": True},
    ]) == 4
    with open(_fb6.FEEDBACK_FILE, "a", encoding="utf-8") as _fh:
        _fh.write('{"type": "performance", "clip_key": "tor')  # torn tail
    assert len(_fb6.read_rows()) == 4  # torn line skipped, rest intact
    _sum = _fb6.summary()
    assert _sum["total_rows"] == 4 and _sum["labelled_clips"] == 1, _sum
    assert _sum["review_decisions"] == {"selected": 1, "rejected": 1}
    assert _sum["by_type"]["auto_outcome"] == 1
finally:
    _fb6.FEEDBACK_FILE = _fb6_orig
    _shutil.rmtree(_fb6_dir, ignore_errors=True)
print("S6 feedback store OK (clip_key stable, torn tail tolerated, summary)")

# A2) Rubric parser: clamping, partial axes, absent/garbage → no key.
_rb = llm._parse_candidate_tags(
    '[{"id": "1", "category": "comedy", "score": 90, "reason": "funny",'
    '  "rubric": {"hook": 80, "standalone": 70, "payoff": 140, "replay": -3}},'
    ' {"id": "2", "category": "general", "score": 10, "reason": "meh",'
    '  "rubric": {"hook": 55}},'
    ' {"id": "3", "category": "general", "score": 10, "reason": "none"},'
    ' {"id": "4", "category": "general", "score": 10, "reason": "junk",'
    '  "rubric": "nope"}]',
    {"1", "2", "3", "4"})
assert _rb["1"]["rubric"] == {"hook": 80, "standalone": 70,
                              "payoff": 100, "replay": 0}, _rb["1"]
assert _rb["2"]["rubric"] == {"hook": 55, "standalone": None,
                              "payoff": None, "replay": None}
assert "rubric" not in _rb["3"] and "rubric" not in _rb["4"]
print("S6 rubric parser OK (clamp, partial axes, absent/garbage inert)")

# A3) final_score v2: v1 values reproduced exactly without Series 6
# data; rubric blend + signal nudges land on hand-computed values.
_fs6 = backend._final_score
assert _fs6("comedy", 80, {"category": "comedy", "score": 90},
            {"reaction": True, "replay_heat": 0.5}) == 94.5  # v1 intact
_tags_rb = {"category": "comedy", "score": 80,
            "rubric": {"hook": 50, "standalone": 50, "payoff": 50, "replay": 50}}
assert _fs6("comedy", 80, _tags_rb, {}) == 71.0        # 0.7*80 + 0.3*50
assert _fs6("mixed", 80, _tags_rb, {}) == 71.0         # blend in mixed too
assert _fs6("comedy", 80, _tags_rb, {"expression": 60}) == 75.0   # +4
assert _fs6("comedy", 80, _tags_rb, {"expression": 59.9}) == 71.0
assert _fs6("comedy", 80, _tags_rb,
            {"expression": 75, "scene_cuts_per_min": 8}) == 78.0  # +4 +3
assert _fs6("comedy", 80, _tags_rb, {"scene_cuts_per_min": 7.9}) == 71.0
print("S6 final_score v2 OK (v1 compat, rubric blend, nudges, thresholds)")

# B) Visual signals: canned-output parser, synthetic-landmark geometry,
# and the REAL ffmpeg scene detector on a white/black/white video.
import visual_signals as _vs6

_canned = (
    "[Parsed_metadata_1 @ 0x1] frame:0    pts:4096    pts_time:4.096\n"
    "[Parsed_metadata_1 @ 0x1] lavfi.scene_score=0.512000\n"
    "junk line\n"
    "[Parsed_metadata_1 @ 0x1] frame:1    pts:8192    pts_time:8.5\n"
    "[Parsed_metadata_1 @ 0x1] lavfi.scene_score=0.210000\n"
    "[Parsed_metadata_1 @ 0x1] frame:2    pts:12000   pts_time:12.25\n"
    "[Parsed_metadata_1 @ 0x1] lavfi.scene_score=0.900000\n")
assert _vs6.parse_scene_cut_times(_canned, 0.4) == [4.096, 12.25]


def _face6(mouth_w, lift, lip_gap):
    pts = [(0.5, 0.5)] * 468
    pts[234] = (0.30, 0.50); pts[454] = (0.70, 0.50)
    pts[10] = (0.50, 0.15); pts[152] = (0.50, 0.85)
    pts[61] = (0.50 - mouth_w / 2, 0.68 - lift)
    pts[291] = (0.50 + mouth_w / 2, 0.68 - lift)
    pts[13] = (0.50, 0.68 - lip_gap / 2); pts[14] = (0.50, 0.68 + lip_gap / 2)
    pts[105] = (0.40, 0.38); pts[159] = (0.40, 0.44)
    pts[334] = (0.60, 0.38); pts[386] = (0.60, 0.44)
    return pts


_neutral6 = [_vs6.frame_metrics(_face6(0.145, 0.0, 0.008)) for _ in range(6)]
_anim6 = [_vs6.frame_metrics(_face6(0.20, 0.016, g))
          for g in (0.01, 0.05, 0.02, 0.06, 0.015, 0.055)]
assert _vs6.aggregate_expression(_neutral6) < 30
assert _vs6.aggregate_expression(_anim6) > 60
assert _vs6.aggregate_expression([]) is None
print("S6 geometry OK (neutral low, animated/smiling high, empty -> None)")

_ws6 = Path(tempfile.mkdtemp(prefix="s6_visual_"))
for _name, _color in (("w1", "white"), ("b", "black"), ("w2", "white")):
    _sp.run([_ffmpeg, "-y", "-f", "lavfi",
             "-i", f"color=c={_color}:size=320x240:duration=2:rate=10",
             "-c:v", "libx264", "-pix_fmt", "yuv420p",
             str(_ws6 / f"seg_{_name}.mp4")],
            check=True, capture_output=True)
(_ws6 / "list.txt").write_text(
    "file 'seg_w1.mp4'\nfile 'seg_b.mp4'\nfile 'seg_w2.mp4'\n",
    encoding="utf-8")
_sp.run([_ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i",
         str(_ws6 / "list.txt"), "-f", "lavfi", "-i",
         "sine=frequency=440:duration=6", "-shortest", "-c:v", "libx264",
         "-pix_fmt", "yuv420p", "-c:a", "aac", str(_ws6 / "wbw.mp4")],
        check=True, capture_output=True)
_cuts6 = _vs6.detect_scene_cuts(str(_ws6 / "wbw.mp4"))
print("real scene cuts ->", _cuts6)
assert _cuts6 is not None and len(_cuts6) >= 2
assert any(abs(t - 2.0) < 0.3 for t in _cuts6)
assert any(abs(t - 4.0) < 0.3 for t in _cuts6)
_cache6 = _ws6 / "wbw_cuts.json"
_vs6.save_cuts_cache(_cache6, str(_ws6 / "wbw.mp4"), _cuts6)
assert _vs6.load_cuts_cache(_cache6, str(_ws6 / "wbw.mp4")) == _cuts6
print("S6 scene detection OK (real ffmpeg cuts at 2s/4s, cache round-trip)")

# B2) Scorer integration: keys present with a visual context,
# byte-identical output without one; then the real scorer CLI with
# --visual-signals (cuts real here; expression null — this sandbox has
# no cv2/mediapipe, which is exactly the designed degradation).
_words6 = [{"word": f"w{i}", "start": round(i * 0.45, 2),
            "end": round(i * 0.45 + 0.4, 2)} for i in range(240)]
_off6 = _scorer.find_best_clips({"words": _words6}, top_n=3)
assert all("scene_cuts_per_min" not in c and "expression" not in c
           for c in _off6)


class _FakeSampler6:
    def metrics_for(self, start, end):
        return [_vs6.frame_metrics(_face6(0.20, 0.016, 0.05))
                for _ in range(4)]

    def close(self):
        pass


_on6 = _scorer.find_best_clips(
    {"words": _words6}, top_n=3,
    visual={"cuts": [10.0, 30.0, 50.0, 70.0, 90.0],
            "sampler": _FakeSampler6()})
assert _on6 and all("scene_cuts_per_min" in c and "expression" in c
                    for c in _on6)
assert [c["score"] for c in _on6] == [c["score"] for c in _off6]
assert all(c["expression"] and c["expression"] > 0 for c in _on6)
print("S6 scorer integration OK (keys on with context, identical scores)")

(_ws6 / "wbw_transcript.json").write_text(_json.dumps(
    {"language": "en", "duration": 6.0, "words": [
        {"word": f"word{i}" + ("." if i % 4 == 3 else ""),
         "start": round(i * 0.09, 2), "end": round(i * 0.09 + 0.08, 2)}
        for i in range(66)]}), encoding="utf-8")
for _suffix, _extra in (("off", []), ("on", ["--visual-signals"])):
    _proc6 = _sp.run(
        [_sys.executable,
         str(backend.REPO_ROOT / "pipeline" / "score_clips.py"),
         "--transcript", str(_ws6 / "wbw_transcript.json"),
         "--output", str(_ws6 / f"scored_{_suffix}.json"),
         "--video", str(_ws6 / "wbw.mp4"), "--top-n", "2",
         "--min-duration", "2", "--max-duration", "6", *_extra],
        capture_output=True, text=True, timeout=300)
    assert _proc6.returncode == 0, _proc6.stdout[-1500:] + _proc6.stderr[-500:]
_cli_off = _json.loads((_ws6 / "scored_off.json").read_text(encoding="utf-8"))
_cli_on = _json.loads((_ws6 / "scored_on.json").read_text(encoding="utf-8"))
assert _cli_off and len(_cli_off) == len(_cli_on)
assert all("scene_cuts_per_min" not in c for c in _cli_off)
assert all("scene_cuts_per_min" in c and "expression" in c for c in _cli_on)
assert [c["score"] for c in _cli_off] == [c["score"] for c in _cli_on]
assert (_ws6 / "wbw_cuts.json").exists()  # cuts cached beside transcript
print("S6 scorer CLI OK (flag adds keys + cuts cache, scores unchanged)")
_shutil.rmtree(_ws6, ignore_errors=True)

# C) End-to-end with a Series 6 fake pipeline (scored entries carry the
# visual signals): review decisions + auto outcomes land in the
# feedback store with clip_keys; export + summary serve them.
_FAKE6 = _FAKE5.replace("s5fake", "s6fake").replace(
    '"hook_text": "the secret hook nobody expected"}',
    '"hook_text": "the secret hook nobody expected",\n'
    '     "scene_cuts_per_min": 3.0, "expression": 40.0}')
_FAKE6 = _FAKE6.replace(
    '"hook_text": "why did this happen?", "reaction": True}',
    '"hook_text": "why did this happen?", "reaction": True,\n'
    '     "scene_cuts_per_min": 10.0, "expression": 72.0}')
_FAKE6 = _FAKE6.replace(
    '"hook_text": "5 things you missed today"}',
    '"hook_text": "5 things you missed today",\n'
    '     "scene_cuts_per_min": None, "expression": None}')
assert "s6fake" in _FAKE6 and '"expression": 72.0' in _FAKE6
_fake6_dir = tempfile.mkdtemp(prefix="fake6_pipeline_")
_fake6_path = os.path.join(_fake6_dir, "fake6_pipeline.py")
with open(_fake6_path, "w", encoding="utf-8") as _fh:
    _fh.write(_FAKE6)


def _fb_rows_for(job_id, rtype=None):
    return [r for r in _fb6.read_rows()
            if r.get("job_id") == job_id
            and (rtype is None or r.get("type") == rtype)]


_s6_jobs: list = []
os.environ["CLIPPER_PIPELINE_SCRIPT"] = _fake6_path
os.environ.pop("GEMINI_API_KEY", None)
try:
    # Review mode, comedy focus, no key. v2 finals: cand2 = 82.8 (v1)
    # + 4 (expression 72) + 3 (cuts 10/min) = 89.8; cand3 = 66.8;
    # cand1 = 52.4 (expression 40 / cuts 3 earn no nudges).
    _k1 = _post_s5_job({"num_clips": 1, "selection_mode": "review",
                        "focus": "comedy"})
    _s6_jobs.append(_k1)
    _job = _wait_status(_k1, ("awaiting_selection", "failed"))
    assert _job["status"] == "awaiting_selection", _job
    _by_id = {c["candidate_id"]: c for c in _job["candidates"]}
    assert _by_id["2"]["final_score"] == 89.8, _by_id["2"]
    assert _by_id["3"]["final_score"] == 66.8, _by_id["3"]
    assert _by_id["1"]["final_score"] == 52.4, _by_id["1"]
    assert _by_id["2"]["signals"]["expression"] == 72.0
    assert _by_id["2"]["signals"]["scene_cuts_per_min"] == 10.0
    assert _by_id["1"]["signals"]["expression"] == 40.0
    assert _by_id["3"]["signals"]["expression"] is None
    assert [c["candidate_id"] for c in _job["candidates"]] == ["2", "3", "1"]
    print("S6 review signals OK (visual signals plumbed, v2 finals 89.8/66.8/52.4)")

    # The pick writes one review_decision row PER CANDIDATE.
    r = client.post(f"/api/jobs/{_k1}/select",
                    json={"candidate_ids": ["2"]})
    assert r.status_code == 202, r.text
    _rows = _fb_rows_for(_k1, "review_decision")
    assert len(_rows) == 3, _rows
    _sel = {row["candidate_id"]: row for row in _rows}
    assert _sel["2"]["selected"] is True
    assert _sel["1"]["selected"] is False and _sel["3"]["selected"] is False
    assert all(row["label_source"] == "review" for row in _rows)
    assert _sel["2"]["clip_key"] == _fb6.clip_key(_k1, 4.5, 8.5)
    _feat = _sel["2"]["features"]
    assert _feat["focus"] == "comedy" and _feat["source_type"] == "youtube"
    assert _feat["base_score"] == 70.0 and _feat["final_score"] == 89.8
    assert _feat["signals"]["expression"] == 72.0
    assert _feat["signals"]["reaction"] is True
    print("S6 review_decision rows OK (3 rows, flags, clip_key, snapshot)")
    _job = _wait_status(_k1, ("done", "failed"), timeout=180)
    assert _job["status"] == "done", _job.get("error")
    assert _fb_rows_for(_k1, "auto_outcome") == []  # reviewed, not auto
    print("S6 reviewed job OK (no auto_outcome rows for a human pick)")
    _trim_id = _job["clips"][0]["clip_id"]
    backend._run_trim(_k1, _trim_id, 4.25, 8.75)
    _log = client.get(f"/api/jobs/{_k1}/clips/{_trim_id}/render.log")
    assert _log.status_code == 200 and _log.content and 'attachment' in _log.headers['content-disposition']
    assert backend._safe_log("Authorization: test\nError: invalid codec") == "Error: invalid codec"
    _changed = backend._get_job(_k1)["clips"][0]
    assert (_changed["start"], _changed["end"]) == (4.25, 8.75), _changed
    # Record synthetic outcomes only, with no uploader or external API.
    backend._record_publish(_k1, _trim_id, "youtube", "https://example.invalid/fixture")
    backend._record_performance(_k1, _changed, {"views": 7})
    for _kind in ("publish", "performance"):
        assert _fb_rows_for(_k1, _kind)[0]["clip_key"] == _sel["2"]["clip_key"]
    print("Review -> trim -> publish -> performance join OK")

    # Auto mode: the machine's picks are recorded as auto_outcome.
    _k2 = _post_s5_job({"num_clips": 1, "selection_mode": "auto"})
    _s6_jobs.append(_k2)
    _job = _wait_status(_k2, ("done", "failed"))
    assert _job["status"] == "done", _job
    _rows = _fb_rows_for(_k2, "auto_outcome")
    assert len(_rows) == 1 and len(_job["clips"]) == 1, _rows
    _clip = _job["clips"][0]
    assert _rows[0]["selected"] is True
    assert _rows[0]["label_source"] == "auto"
    assert _rows[0]["clip_key"] == _fb6.clip_key(
        _k2, _clip["start"], _clip["end"])
    assert _rows[0]["features"]["base_score"] == round(_clip["score"] * 100, 1)
    assert _rows[0]["features"]["final_score"] is None
    assert _rows[0]["features"]["signals"]["expression"] == 40.0
    print("S6 auto_outcome rows OK (machine picks labelled 'auto')")

    # Export + summary endpoints serve the same store.
    r = client.get("/api/feedback/summary")
    assert r.status_code == 200, r.text
    _summary = r.json()
    assert _summary["total_rows"] == len(_fb6.read_rows())
    assert _summary["by_type"]["review_decision"] >= 3
    assert _summary["by_type"]["auto_outcome"] >= 1
    r = client.get("/api/feedback/export")
    assert r.status_code == 200
    _exported = [_json.loads(ln) for ln in r.text.splitlines() if ln.strip()]
    assert len(_exported) == _summary["total_rows"]
    print("S6 feedback endpoints OK (summary counts match, export streams)")

    # Stubbed Gemini WITH rubric: grades land on candidates and the v2
    # blend moves the finals (cand1: v1 74.9 -> 0.7*74.9+0.3*100 = 82.4;
    # cand2: v1 69.3 -> 63.5, + 4 + 3 nudges = 70.5; cand3: 60.8).
    _tag_payload6 = [
        {"id": "1", "category": "comedy", "score": 100,
         "reason": "pure punchline energy throughout",
         "rubric": {"hook": 100, "standalone": 100, "payoff": 100,
                    "replay": 100}},
        {"id": "2", "category": "comedy", "score": 40,
         "reason": "mildly amusing question hook",
         "rubric": {"hook": 50, "standalone": 50, "payoff": 50,
                    "replay": 50}},
        {"id": "3", "category": "insightful", "score": 80,
         "reason": "useful list of missed details"},
    ]
    _tag_body6 = {"candidates": [{"content": {"parts": [
        {"text": _json.dumps(_tag_payload6)}]}}]}

    class _FakeResp6:
        def read(self):
            return _json.dumps(_tag_body6).encode()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    _orig_urlopen6 = _urlreq.urlopen
    _urlreq.urlopen = lambda req, timeout=None: _FakeResp6()
    os.environ["GEMINI_API_KEY"] = "smoke-test-key"
    try:
        _k3 = _post_s5_job({"num_clips": 1, "selection_mode": "review",
                            "focus": "comedy"})
        _s6_jobs.append(_k3)
        _job = _wait_status(_k3, ("awaiting_selection", "failed"))
        assert _job["status"] == "awaiting_selection", _job
        _by_id = {c["candidate_id"]: c for c in _job["candidates"]}
        assert _by_id["1"]["tags"]["rubric"]["hook"] == 100
        assert _by_id["1"]["final_score"] == 82.4, _by_id["1"]
        assert _by_id["2"]["final_score"] == 70.5, _by_id["2"]
        assert _by_id["3"]["final_score"] == 60.8, _by_id["3"]
        assert _by_id["3"]["tags"]["rubric"] is None
        print("S6 rubric E2E OK (grades on candidates, v2 finals 82.4/70.5/60.8)")
    finally:
        _urlreq.urlopen = _orig_urlopen6
        os.environ.pop("GEMINI_API_KEY", None)
finally:
    os.environ.pop("CLIPPER_PIPELINE_SCRIPT", None)
    for _jid in _s6_jobs:
        client.delete(f"/api/jobs/{_jid}")

# D) Publish + performance rows: a fabricated published clip joins the
# dataset on the same clip_key its features will carry.
_pub6_id = "smokeseries6pub"
_pub6_dir = backend.OUTPUTS_DIR / _pub6_id
_pub6_dir.mkdir(parents=True, exist_ok=True)
(_pub6_dir / "clip1.mp4").write_bytes(b"fake mp4 bytes")
_pub6_job = {
    "id": _pub6_id, "source_type": "youtube",
    "source": "https://www.youtube.com/watch?v=INVALID0000",
    "source_path": None, "video_id": "INVALID0000",
    "thumbnail_url": None, "embed_url": None,
    "status": "done", "step": "Complete", "error": None,
    "created_at": 1700000000.0, "started_at": 1700000000.0,
    "finished_at": 1700000060.0,
    "options": {"num_clips": 1, "language": None, "model": "base"},
    "clips": [{"clip_id": "1", "title": "S6 publish clip", "score": 0.5,
               "duration": 4.0, "filename": "clip1.mp4", "size_mb": 0.1,
               "tracking_mode": None, "start": 1.0, "end": 5.0}],
}
with backend._store_lock:
    _jobs = backend._load_jobs()
    _jobs[_pub6_id] = _pub6_job
    backend._save_jobs(_jobs)


class _FakeProc6:
    stdout = '{"status":"uploaded","provider_id":"ABCDEFGHIJK"}'
    stderr = ""
    returncode = 0


# Publish/trim renders go through _run_registered (cancel-kill
# registry), so the stub patches that seam, not subprocess.run.
_orig_run6 = backend._run_registered
backend._run_registered = lambda *a, **kw: _FakeProc6()
# Even a reserved upload must re-validate approval before sending.
def _reserve_smoke_upload():
    backend._update_clip(_pub6_id, "1", publish={
        "youtube": {"status": "publishing", "attempt_id": "smoke"}})


_reserve_smoke_upload()
backend._run_publish(_pub6_id, "1", "youtube", "smoke")
assert _fb_rows_for(_pub6_id, "publish") == [], "unapproved publish must not run"
backend._set_clip_approval(_pub6_id, ["1"], "approved")
_reserve_smoke_upload()
try:
    backend._run_publish(_pub6_id, "1", "youtube", "smoke")
finally:
    backend._run_registered = _orig_run6
_pub_rows = _fb_rows_for(_pub6_id, "publish")
assert len(_pub_rows) == 1, _pub_rows
assert _pub_rows[0]["platform"] == "youtube"
assert _pub_rows[0]["url"] == "https://youtube.com/shorts/ABCDEFGHIJK"
assert _pub_rows[0]["clip_key"] == _fb6.clip_key(_pub6_id, 1.0, 5.0)
assert _pub_rows[0]["features"]["base_score"] == 50.0
print("S6 publish row OK (platform, url, clip_key, feature snapshot)")

_token6 = backend.REPO_ROOT / "youtube_token.json"
_token6.write_text("{}", encoding="utf-8")
_orig_stats6 = backend._youtube_stats_via_fetch_stats
backend._youtube_stats_via_fetch_stats = lambda ids: {
    "ABCDEFGHIJK": {"views": 1234, "likes": 56, "comments": 7,
                    "fetched_at": 1700000100.0}}
try:
    r = client.post(f"/api/jobs/{_pub6_id}/refresh-stats")
    assert r.status_code == 200, r.text
finally:
    backend._youtube_stats_via_fetch_stats = _orig_stats6
    _token6.unlink(missing_ok=True)
_perf_rows = _fb_rows_for(_pub6_id, "performance")
assert len(_perf_rows) == 1, _perf_rows
assert _perf_rows[0]["views"] == 1234 and _perf_rows[0]["likes"] == 56
assert _perf_rows[0]["clip_key"] == _pub_rows[0]["clip_key"]  # joins!
assert client.get("/api/feedback/summary").json()["labelled_clips"] >= 1
r = client.delete(f"/api/jobs/{_pub6_id}")
assert r.status_code == 204
print("S6 performance row OK (outcome label joins the publish row's key)")
print("SERIES 6 CHECKS PASSED")


# ── Series 8: interactive clips (punch-in zooms + keyword emphasis) ─────
# All three toggles are opt-in, default off; off must be byte-identical.
import json as _json8
import subprocess as _sp8
import sys as _sys8
import tempfile as _tf8

_sys8.path.insert(0, str(backend.REPO_ROOT / "pipeline"))
import render_clips as _rc8

# A) Options plumbing: defaults off, flag mapping, stored on the job.
_opts8 = backend.JobOptions()
assert (_opts8.punch_in, _opts8.caption_emphasis, _opts8.caption_emoji) == (False, False, False)
assert backend._interactive_args({}) == []
assert backend._interactive_args({"punch_in": True}) == ["--punch-in"]
assert backend._interactive_args({"caption_emoji": True}) == []  # needs emphasis
assert backend._interactive_args(
    {"punch_in": True, "caption_emphasis": True, "caption_emoji": True}
) == ["--punch-in", "--caption-emphasis", "--caption-emoji"]
print("S8 options OK (default off, emoji gated on emphasis)")

# B) ASS emphasis: off = byte-identical to the classic baseline (hardcoded
# expected output), on = exactly one pop per page, strongest word wins.
_words8 = [{"word": w, "start": a, "end": b} for w, a, b in [
    ("This", 0.0, 0.3), ("secret", 0.3, 0.7), ("trick", 0.7, 1.0),
    ("works.", 1.0, 1.4),
    ("You", 2.2, 2.5), ("save", 2.5, 2.8), ("5000", 2.8, 3.2),
    ("money", 3.2, 3.6), ("fast.", 3.6, 4.0),
    ("save", 4.2, 4.5), ("money", 4.5, 4.9), ("today", 4.9, 5.3),
    ("please.", 5.3, 5.7),
]]
_ass_off8 = _rc8.build_ass_captions(_words8, 0, 6)
assert _ass_off8 == _rc8.build_ass_captions(
    _words8, 0, 6, emphasis=False, emoji=False)
assert "\\fscx" not in _ass_off8
_expected8 = (
    "Dialogue: 0,0:00:00.00,0:00:01.39,Default,,0,0,0,,"
    "{\\k30}This {\\k40\\c&H0000FFFF&}secret{\\c&H00FFFFFF&} "
    "{\\k30\\c&H0000FFFF&}trick{\\c&H00FFFFFF&} {\\k39}works.")
assert _expected8 in _ass_off8, _ass_off8
_ass_on8 = _rc8.build_ass_captions(_words8, 0, 6, emphasis=True)
# One pop per caption page (3 pages), accent colour on the chosen words:
# page 1 "secret" (power), page 2 "5000" (number beats money), page 3 "money".
assert _ass_on8.count("\\fscx132") == 3, _ass_on8
assert "\\c&H0000A5FF&" in _ass_on8  # default orange accent
assert "5000{" in _ass_on8 and "money{" in _ass_on8
# Emoji only with the sub-toggle, appended after the concept word.
assert "💰" not in _ass_on8
_ass_emoji8 = _rc8.build_ass_captions(_words8, 0, 6, emphasis=True, emoji=True)
assert "money 💰{" in _ass_emoji8, _ass_emoji8
# Brand colour becomes the accent when set; templates still work.
_ass_brand8 = _rc8.build_ass_captions(
    _words8, 0, 6, template="bold", emphasis=True,
    emphasis_colour=_rc8.hex_to_ass_colour("#047857"))
assert "SECRET" in _ass_brand8 and "\\c&H00577804&" in _ass_brand8
print("S8 ASS emphasis OK (off byte-identical, 1 pop/page, emoji gated)")

# C) Punch-in keyframes: sentence + pause triggers, min hold, alternating.
_kf8 = _rc8.punch_in_keyframes(_words8, 0, 6)
assert _kf8 == [(0.0, 1.0), (2.2, 1.15), (4.2, 1.0)], _kf8
_words8b = [{"word": w, "start": a, "end": b} for w, a, b in [
    ("One.", 0.0, 0.4), ("Two", 0.5, 0.8), ("three.", 0.8, 1.2),
    ("Four", 2.0, 2.4), ("five.", 2.4, 2.8), ("Six", 4.0, 4.4),
    ("seven", 4.4, 4.8), ("eight.", 4.8, 5.2), ("Nine", 6.5, 6.9),
    ("ten", 6.9, 7.3)]]
_kf8b = _rc8.punch_in_keyframes(_words8b, 0, 8)
assert [z for _, z in _kf8b] == [1.0, 1.15, 1.0, 1.15], _kf8b
assert all(b[0] - a[0] >= 1.6 for a, b in zip(_kf8b, _kf8b[1:]))
print("S8 keyframes OK (triggers, min hold, alternating 1.0/1.15)")

# D) Filtergraph: off = exact pre-Series-8 strings; on = zoom stage with
# captions still burned last, in output space.
_vf_off8, _cx8 = _rc8._video_filter(
    "x.ass", {"x": 1, "y": 2, "w": 405, "h": 720})
assert (_vf_off8, _cx8) == ("crop=405:720:1:2,scale=1080:1920,ass=x.ass", False)
_vf_blur8, _cx8 = _rc8._video_filter("x.ass", None)
assert _cx8 and "[fg]scale=1080:-2[scaled]" in _vf_blur8
_vf_on8, _ = _rc8._video_filter(
    "x.ass", {"x": 1, "y": 2, "w": 405, "h": 720}, _kf8b, (0.5, 0.4), (1280, 720))
assert "zoompan=" in _vf_on8 and _vf_on8.endswith("ass=x.ass"), _vf_on8
print("S8 filtergraph OK (off identical, on = zoom then captions)")

# E) Synthetic renders: grid + red marker + sine audio. Blur mode via the
# real CLI (no face in a synthetic frame), face-crop mode via render_clip
# with a fabricated crop. Zoom must move the marker's size, not its centre.
_tmp8 = _Path_top(_tf8.mkdtemp(prefix="clipper_s8_"))
_src8 = _tmp8 / "src.mp4"
_sp8.run([_ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i",
          "color=c=0x204060:s=1280x720:r=30:d=6", "-f", "lavfi", "-i",
          "sine=frequency=440:d=6", "-vf",
          "drawgrid=w=80:h=80:t=4:c=white,"
          "drawbox=x=600:y=320:w=80:h=80:color=red:t=fill",
          "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
          "-shortest", str(_src8)], check=True)
(_tmp8 / "transcript.json").write_text(
    _json8.dumps({"words": _words8}), encoding="utf-8")
(_tmp8 / "clips.json").write_text(
    _json8.dumps([{"start": 0, "end": 6, "score": 0.9}]), encoding="utf-8")
_proc8 = _sp8.run(
    [_sys8.executable, str(backend.REPO_ROOT / "pipeline" / "render_clips.py"),
     "--video", str(_src8), "--clips", str(_tmp8 / "clips.json"),
     "--transcript", str(_tmp8 / "transcript.json"),
     "--output-dir", str(_tmp8 / "out"),
     "--punch-in", "--caption-emphasis", "--caption-emoji"],
    cwd=str(_tmp8), capture_output=True, text=True,
    encoding="utf-8", errors="replace", timeout=300)
assert _proc8.returncode == 0, (_proc8.stdout + _proc8.stderr)[-800:]
_out8 = next((_tmp8 / "out").glob("*.mp4"))


def _probe8(path):
    out = _sp8.run(["ffprobe", "-v", "error", "-show_entries",
                    "stream=width,height,codec_type", "-show_entries",
                    "format=duration", "-of", "json", str(path)],
                   capture_output=True, text=True, check=True).stdout
    return _json8.loads(out)


def _red_bbox8(video, at):
    frame = _tmp8 / f"frame_{at}.png"
    _sp8.run([_ffmpeg, "-y", "-v", "error", "-ss", str(at), "-i", str(video),
              "-frames:v", "1", str(frame)], check=True)
    im = _Image.open(frame).convert("RGB")
    pts = [(x, y) for y in range(0, im.height, 2) for x in range(0, im.width, 2)
           if im.getpixel((x, y))[0] > 180 and im.getpixel((x, y))[1] < 90]
    xs = [q[0] for q in pts]
    return im.size, min(xs), max(xs)


_meta8 = _probe8(_out8)
_vid8 = next(st for st in _meta8["streams"] if st["codec_type"] == "video")
assert (_vid8["width"], _vid8["height"]) == (1080, 1920), _meta8
assert any(st["codec_type"] == "audio" for st in _meta8["streams"])
assert abs(float(_meta8["format"]["duration"]) - 6.0) < 0.2, _meta8
_, _x0, _x1 = _red_bbox8(_out8, 1)   # before the 2.2 s trigger: zoom 1.0
_, _y0, _y1 = _red_bbox8(_out8, 3)   # after: zoomed in 1.15x
assert (_y1 - _y0) > (_x1 - _x0) * 1.08, ((_x0, _x1), (_y0, _y1))
assert abs((_y0 + _y1) / 2 - (_x0 + _x1) / 2) <= 16  # centre anchored
print("S8 synthetic blur render OK (1080x1920, audio, zoom in, anchored)")

# Face-crop path directly (fabricated crop around the marker).
_ass8 = _tmp8 / "cap.ass"
_ass8.write_text(_ass_emoji8, encoding="utf-8")
_face_out8 = _tmp8 / "face.mp4"
assert _rc8.render_clip(
    str(_src8), str(_ass8), str(_face_out8), 0, 6,
    crop={"x": 437, "y": 0, "w": 405, "h": 720,
          "vid_w": 1280, "vid_h": 720, "cx": 640, "cy": 360},
    punch_keyframes=_kf8, anchor=(0.5, 0.5), video_size=(1280, 720))
_, _x0, _x1 = _red_bbox8(_face_out8, 1)
_, _y0, _y1 = _red_bbox8(_face_out8, 3)
assert (_y1 - _y0) > (_x1 - _x0) * 1.08, ((_x0, _x1), (_y0, _y1))
assert abs((_y0 + _y1) / 2 - (_x0 + _x1) / 2) <= 16
print("S8 synthetic face-crop render OK (zoom in, face anchored)")

# F) Trim re-renders honour the job's stored interactive options.
_trim8_id = "smokeseries8trim"
_trim8_dir = backend.OUTPUTS_DIR / _trim8_id
_trim8_dir.mkdir(parents=True, exist_ok=True)
(_trim8_dir / "transcript.json").write_text('{"words": []}', encoding="utf-8")
_trim8_job = {
    "id": _trim8_id, "source_type": "upload", "source": "src.mp4",
    "source_path": str(_src8), "video_id": None, "thumbnail_url": None,
    "embed_url": None, "status": "done", "step": "Complete", "error": None,
    "created_at": 1700000000.0, "started_at": 1700000000.0,
    "finished_at": 1700000060.0,
    "options": {"num_clips": 1, "language": None, "model": "base",
                "punch_in": True, "caption_emphasis": True,
                "caption_emoji": True},
    "clips": [{"clip_id": "1", "title": "S8 trim", "score": 0.5,
               "duration": 6.0, "filename": "clip1.mp4", "size_mb": 0.1,
               "tracking_mode": None, "start": 0.0, "end": 6.0}],
}
with backend._store_lock:
    _jobs = backend._load_jobs()
    _jobs[_trim8_id] = _trim8_job
    backend._save_jobs(_jobs)
_captured8 = {}


class _FakeProc8:
    stdout = ""
    stderr = "stubbed"
    returncode = 1


_orig_run8 = backend._run_registered
backend._run_registered = lambda job_id, cmd, **kw: (
    _captured8.update(cmd=cmd), _FakeProc8())[1]
try:
    backend._run_trim(_trim8_id, "1", 0.0, 5.0)
finally:
    backend._run_registered = _orig_run8
for _flag8 in ("--punch-in", "--caption-emphasis", "--caption-emoji"):
    assert _flag8 in _captured8["cmd"], _captured8
assert client.delete(f"/api/jobs/{_trim8_id}").status_code == 204
print("S8 trim OK (re-render carries the job's interactive flags)")
print("SERIES 8 CHECKS PASSED")


# ── Series 8 Steps 2+3: SFX layer + hook/progress/CTA cards ─────────────
# Same rule: opt-in, default off, off = identical. Reuses the Step 1
# synthetic source/words (6 s clip) defined above.
import math as _math83
import struct as _struct83
import wave as _wave83

# A) Options plumbing: defaults off, flag mapping, cta_text gating.
_opts83 = backend.JobOptions()
assert (_opts83.sfx, _opts83.hook_overlay, _opts83.progress_bar,
        _opts83.cta_card, _opts83.cta_text) == (
            False, False, False, False, "Follow for more")
assert backend._interactive_args({"cta_text": "Subscribe!"}) == []
assert backend._interactive_args({"sfx": True, "hook_overlay": True,
                                  "progress_bar": True,
                                  "cta_card": True}) == [
    "--sfx", "--hook-overlay", "--progress-bar", "--cta-card"]
assert backend._interactive_args(
    {"cta_card": True, "cta_text": "Subscribe karo!"}) == [
    "--cta-card", "--cta-text", "Subscribe karo!"]
print("S8.23 options OK (default off, cta_text gated on cta_card)")

# B) SFX pack: generated automatically on a fresh checkout; regeneration is
# byte-identical (deterministic synth, no third-party audio).
import make_sfx as _msfx83
assert _rc8.ensure_sfx_pack()
for _name83 in ("whoosh", "pop", "riser", "ding", "thud"):
    _p83 = _rc8.SFX_DIR / f"{_name83}.wav"
    assert _p83.exists(), _p83
    with _wave83.open(str(_p83)) as _w83:
        _frames83 = _w83.readframes(_w83.getnframes())
        _dur83 = _w83.getnframes() / _w83.getframerate()
        assert _w83.getframerate() == 48000 and _w83.getnchannels() == 1
    _samples83 = _struct83.unpack(f"<{len(_frames83) // 2}h", _frames83)
    _rms83 = _math83.sqrt(sum(x * x for x in _samples83)
                          / len(_samples83)) / 32767
    assert _dur83 <= 1.2 and _rms83 > 0.02, (_name83, _dur83, _rms83)
_regen83 = _tmp8 / "sfx_regen"
_msfx83.make_pack(_regen83)
for _name83 in ("whoosh", "pop", "riser", "ding", "thud"):
    assert (_regen83 / f"{_name83}.wav").read_bytes() == (
        _rc8.SFX_DIR / f"{_name83}.wav").read_bytes(), _name83
print("S8.23 SFX pack OK (48kHz mono, <=1.2s, non-silent, deterministic)")

# C) SFX placement: riser always; whoosh/pop/ding only with their
# visual toggles; spacing + priority caps.
assert _rc8.plan_sfx_events(_words8, 0, 6) == [("riser", 0.0)]
assert _rc8.plan_sfx_events(_words8, 0, 6, cta=True) == [
    ("riser", 0.0), ("ding", 4.5)]
_plan83 = _rc8.plan_sfx_events(_words8, 0, 6, punch_keyframes=_kf8,
                               emphasis=True, cta=True)
# pop@0.3 dropped (too close to riser), pop@4.5 loses to ding priority.
assert _plan83 == [("riser", 0.0), ("whoosh", 2.1), ("pop", 2.8),
                   ("whoosh", 4.1), ("ding", 4.5)], _plan83
assert all(b[1] - a[1] >= 0.35 for a, b in zip(_plan83, _plan83[1:]))
_many83 = [{"word": f"w{i}.", "start": i * 0.5, "end": i * 0.5 + 0.4}
           for i in range(60)]
assert len(_rc8.plan_sfx_events(
    _many83, 0, 30,
    punch_keyframes=_rc8.punch_in_keyframes(_many83, 0, 30),
    emphasis=True, cta=True)) <= 12
print("S8.23 SFX placement OK (gating, spacing, priority, cap)")

# D) Overlay ASS: hook/CTA events, wrap/ellipsis, escaping, cta cap;
# off stays byte-identical (Step 1 asserts above cover the baseline).
_ass_hook83 = _rc8.build_ass_captions(
    _words8, 0, 6, hook_text="This SECRET trick: 100% sach {hai}!")
assert "Style: Hook" in _ass_hook83 and ",Hook,,0,0,0,," in _ass_hook83
assert "(hai)!" in _ass_hook83 and "{hai}" not in _ass_hook83  # escaped
assert ",CTA,,0,0,0,," not in _ass_hook83  # no CTA event without cta_text
_ass_cta83 = _rc8.build_ass_captions(
    _words8, 0, 6, cta_text="Follow karo bhai " * 4)
assert ",CTA,,0,0,0,," in _ass_cta83
_cta_line83 = next(l for l in _ass_cta83.splitlines() if ",CTA," in l)
assert len(_cta_line83.split("}", 1)[1].replace("\\N", " ")) <= 41
_long83 = _rc8.build_ass_captions(
    _words8, 0, 6,
    hook_text=" ".join(["bahut"] * 30) + " lambi hook line hai ye")
_hook_line83 = next(l for l in _long83.splitlines() if ",Hook," in l)
assert _hook_line83.count("\\N") <= 1 and "…" in _hook_line83
assert _rc8.build_ass_captions(_words8, 0, 6, hook_text="  ",
                               cta_text="") == _ass_off8
print("S8.23 overlay ASS OK (events, wrap, escape, caps, empty=identical)")

# E) Progress-bar filtergraph: bar stage appended, captions still
# burned before it; off strings unchanged (asserted in Step 1).
_vf_prog83, _cx83 = _rc8._video_filter(
    "x.ass", {"x": 1, "y": 2, "w": 405, "h": 720},
    progress=("047857", 6.0), bar_input=1)
assert _cx83 and "[1:v]scale=w='max(2,trunc(1080*min(t/6.000" in _vf_prog83
assert _vf_prog83.endswith("[base][pbar]overlay=0:0[outv]"), _vf_prog83
_vf_prog_blur83, _ = _rc8._video_filter(
    "x.ass", None, progress=("047857", 6.0), bar_input=1)
assert "[base][pbar]overlay=0:0[outv]" in _vf_prog_blur83
print("S8.23 progress filtergraph OK (eval=frame bar, overlay last)")


# F) Synthetic renders: each toggle alone + full stack + off baseline,
# via the real CLI on the Step 1 source (blur mode). Pixel sampling
# proves hook pill / growing bar / CTA pill; audio diff proves SFX.
(_tmp8 / "clips_hook.json").write_text(_json8.dumps([{
    "start": 0, "end": 6, "score": 0.9,
    "hook_text": "This SECRET trick saves 5000 rupees: 100% sach hai!"}]),
    encoding="utf-8")


def _render83(tag, extra_args, clips="clips_hook.json"):
    out_dir = _tmp8 / f"out_{tag}"
    proc = _sp8.run(
        [_sys8.executable,
         str(backend.REPO_ROOT / "pipeline" / "render_clips.py"),
         "--video", str(_src8), "--clips", str(_tmp8 / clips),
         "--transcript", str(_tmp8 / "transcript.json"),
         "--output-dir", str(out_dir), *extra_args],
        cwd=str(_tmp8), capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=300)
    assert proc.returncode == 0, (tag, (proc.stdout + proc.stderr)[-800:])
    return next(out_dir.glob("*.mp4"))


def _frame83(video, at, tag):
    frame = _tmp8 / f"f83_{tag}_{at}.png"
    _sp8.run([_ffmpeg, "-y", "-v", "error", "-ss", str(at), "-i",
              str(video), "-frames:v", "1", str(frame)], check=True)
    return _Image.open(frame).convert("RGB")


def _bar_edge83(im):
    xs = [x for x in range(1080)
          if im.getpixel((x, 4))[1] > 90 and im.getpixel((x, 4))[0] < 60]
    return max(xs) if xs else None


_off83 = _render83("off", [])
_hook83 = _render83("hook", ["--hook-overlay"])
_prog83 = _render83("prog", ["--progress-bar"])
_cta83 = _render83("cta", ["--cta-card"])
_sfx83 = _render83("sfx", ["--sfx"])
_full83 = _render83("full", ["--punch-in", "--caption-emphasis",
                             "--caption-emoji", "--sfx", "--hook-overlay",
                             "--progress-bar", "--cta-card",
                             "--cta-text", "Follow karo {bhai} 100%"])

# Hook pill present at t=1, absent in baseline; gone by t=4.
assert _frame83(_hook83, 1, "hook").getpixel((540, 300))[0] < 40
assert _frame83(_off83, 1, "off").getpixel((540, 300))[0] > 40
# Progress bar actually grows: ~25% at 1.5s, ~50% at 3s, ~92% at 5.5s.
for _at83, _exp83 in [(1.5, 270), (3, 540), (5.5, 990)]:
    _edge83 = _bar_edge83(_frame83(_prog83, _at83, "prog"))
    assert _edge83 is not None and abs(_edge83 - _exp83) < 40, (
        _at83, _edge83)
assert _bar_edge83(_frame83(_off83, 3, "off")) is None
# CTA emerald pill at t=5.3, absent in baseline. (Polish: pill bottom
# anchor moved 1500 -> 1400, above the raised caption zone; scan the
# pill band for emerald pixels instead of one point sample.)
def _emerald_px83(im):
    return sum(1 for y in range(1250, 1430, 4) for x in range(150, 930, 4)
               if im.getpixel((x, y))[1] > 90
               and im.getpixel((x, y))[0] < 60)


assert _emerald_px83(_frame83(_cta83, 5.3, "cta")) > 200
assert _emerald_px83(_frame83(_off83, 5.3, "off")) == 0
# Full stack: hook + bar + CTA together, duration/dims intact.
assert _frame83(_full83, 1, "full").getpixel((540, 300))[0] < 40
assert abs(_bar_edge83(_frame83(_full83, 3, "full")) - 540) < 40
assert _emerald_px83(_frame83(_full83, 5.3, "full")) > 200
_meta83 = _probe8(_full83)
assert abs(float(_meta83["format"]["duration"]) - 6.0) < 0.2, _meta83
print("S8.23 synthetic renders OK (each alone + full stack, pixel-proved)")

# G) SFX audio: difference vs the off render is concentrated in the
# riser window; no clipping; duration unchanged.
def _audio83(video, tag):
    wav = _tmp8 / f"a83_{tag}.wav"
    _sp8.run([_ffmpeg, "-y", "-v", "error", "-i", str(video),
              "-ac", "1", "-ar", "48000", str(wav)], check=True)
    with _wave83.open(str(wav)) as w:
        frames = w.readframes(w.getnframes())
    return [x / 32767 for x in
            _struct83.unpack(f"<{len(frames) // 2}h", frames)]


_off_a83, _sfx_a83 = _audio83(_off83, "off"), _audio83(_sfx83, "sfx")
assert abs(len(_off_a83) - len(_sfx_a83)) < 4800  # duration unchanged
assert max(abs(x) for x in _sfx_a83) <= 0.944  # peak <= -0.5 dBFS


def _goertzel83(samples, freq, t0, t1):
    """Single-frequency DFT magnitude (amplitude estimate). The riser
    sweeps 300→1200 Hz over 0.8 s, so at 0.55–0.75 s it sits near
    1050 Hz — far from the 440 Hz test-tone speech. (A waveform diff
    won't work: loudnorm latency differs between the two audio paths,
    so the speech itself doesn't sample-align.)"""
    seg = samples[int(t0 * 48000):int(t1 * 48000)]
    w = 2 * _math83.pi * freq / 48000
    coeff = 2 * _math83.cos(w)
    s_prev = s_prev2 = 0.0
    for x in seg:
        s = x + coeff * s_prev - s_prev2
        s_prev2, s_prev = s_prev, s
    power = s_prev2 ** 2 + s_prev ** 2 - coeff * s_prev * s_prev2
    return 2 * _math83.sqrt(max(power, 0.0)) / len(seg)


_riser83 = _goertzel83(_sfx_a83, 1050, 0.55, 0.75)
_off83_mag = _goertzel83(_off_a83, 1050, 0.55, 0.75)
_late83 = _goertzel83(_sfx_a83, 1050, 1.6, 1.8)  # after the riser ends
assert _riser83 > 0.005 and _riser83 > 4 * max(_off83_mag, _late83), (
    _riser83, _off83_mag, _late83)
print("S8.23 SFX audio OK (energy at trigger, no clipping, same length)")

# H) Trim re-renders carry the Step 2+3 flags too.
_trim83_id = "smokeseries823trim"
_trim83_dir = backend.OUTPUTS_DIR / _trim83_id
_trim83_dir.mkdir(parents=True, exist_ok=True)
(_trim83_dir / "transcript.json").write_text('{"words": []}',
                                             encoding="utf-8")
_trim83_job = {
    "id": _trim83_id, "source_type": "upload", "source": "src.mp4",
    "source_path": str(_src8), "video_id": None, "thumbnail_url": None,
    "embed_url": None, "status": "done", "step": "Complete",
    "error": None, "created_at": 1700000000.0,
    "started_at": 1700000000.0, "finished_at": 1700000060.0,
    "options": {"num_clips": 1, "language": None, "model": "base",
                "sfx": True, "hook_overlay": True, "progress_bar": True,
                "cta_card": True, "cta_text": "Subscribe karo!"},
    "clips": [{"clip_id": "1", "title": "S8.23 trim", "score": 0.5,
               "duration": 6.0, "filename": "clip1.mp4", "size_mb": 0.1,
               "tracking_mode": None, "start": 0.0, "end": 6.0}],
}
with backend._store_lock:
    _jobs = backend._load_jobs()
    _jobs[_trim83_id] = _trim83_job
    backend._save_jobs(_jobs)
_captured83 = {}
_orig_run83 = backend._run_registered
backend._run_registered = lambda job_id, cmd, **kw: (
    _captured83.update(cmd=cmd), _FakeProc8())[1]
try:
    backend._run_trim(_trim83_id, "1", 0.0, 5.0)
finally:
    backend._run_registered = _orig_run83
for _flag83 in ("--sfx", "--hook-overlay", "--progress-bar", "--cta-card",
                "--cta-text", "Subscribe karo!"):
    assert _flag83 in _captured83["cmd"], _captured83
assert client.delete(f"/api/jobs/{_trim83_id}").status_code == 204
print("S8.23 trim OK (re-render carries Step 2+3 flags + cta text)")
print("SERIES 8 STEPS 2+3 CHECKS PASSED")


# ── Series 8 Step 4: thumbnail v2 ("bold" style, classic default) ────────
assert backend.JobOptions().thumbnail_style == "classic"
assert backend._shorten_thumb_title(
    "This secret money trick saves you thousands") == \
    "THIS SECRET MONEY TRICK SAVES"
assert backend._shorten_thumb_title("") == ""
assert backend._brand_rgb(None) == (4, 120, 87)
assert backend._brand_rgb("#FF5733") == (255, 87, 51)
# Emoji: gated on the toggle; concept word required.
assert backend._thumb_emoji("money trick", False) == (None, None)
assert backend._thumb_emoji("plain words here", True) == (None, None)
print("S8.4 thumbnail units OK (classic default, 5-word cap, emoji gating)")

_thumb4_id = "smokeseries84thumb"
_thumb4_dir = backend.OUTPUTS_DIR / _thumb4_id
_thumb4_dir.mkdir(parents=True, exist_ok=True)
import shutil as _shutil84
_shutil84.copy(_full83, _thumb4_dir / "clip1.mp4")
_clip84 = {"clip_id": "1", "filename": "clip1.mp4", "duration": 6.0,
           "title": "This secret money trick saves you thousands easily",
           "score": 0.9, "size_mb": 0.1, "tracking_mode": None,
           "start": 0.0, "end": 6.0}
# Classic: unchanged path, deterministic bytes for a fixed input.
assert backend._make_thumbnail(_thumb4_id, _clip84) == "clip1_thumb.jpg"
_classic84 = (_thumb4_dir / "clip1_thumb.jpg").read_bytes()
assert backend._make_thumbnail(_thumb4_id, _clip84,
                               style="classic") == "clip1_thumb.jpg"
assert (_thumb4_dir / "clip1_thumb.jpg").read_bytes() == _classic84
# Bold: 1080x1920, brand border, pill, scrim; differs from classic.
# (Synthetic grid has no face → 40% fallback frame, same treatment.)
assert backend._make_thumbnail(_thumb4_id, _clip84, style="bold",
                               emoji=True) == "clip1_thumb.jpg"
_bold84 = (_thumb4_dir / "clip1_thumb.jpg").read_bytes()
assert _bold84 != _classic84
_im84 = _Image.open(_thumb4_dir / "clip1_thumb.jpg").convert("RGB")
assert _im84.size == (1080, 1920), _im84.size
_border84 = _im84.getpixel((5, 960))
assert _border84[1] > 90 and _border84[0] < 60, _border84  # emerald frame
_pill84 = _im84.getpixel((494, 1600))
assert _pill84[1] > 90 and _pill84[0] < 60, _pill84  # brand pill zone
# Scrim: bottom corner much darker than the un-scrimmed top area.
assert sum(_im84.getpixel((100, 1900))) < sum(_im84.getpixel((100, 200)))
# Text region non-empty: white-ish pixels inside the pill band.
_white84 = sum(1 for y in range(1400, 1680, 4) for x in range(100, 900, 4)
               if sum(_im84.getpixel((x, y))) > 600)
assert _white84 > 50, _white84
print("S8.4 bold thumbnail OK (1080x1920, border/pill/scrim/text, fallback)")

# Stored style honoured by _generate_thumbnails (trim uses same call).
_job84 = {
    "id": _thumb4_id, "source_type": "upload", "source": "src.mp4",
    "source_path": str(_src8), "video_id": None, "thumbnail_url": None,
    "embed_url": None, "status": "done", "step": "Complete",
    "error": None, "created_at": 1700000000.0,
    "started_at": 1700000000.0, "finished_at": 1700000060.0,
    "options": {"num_clips": 1, "language": None, "model": "base",
                "thumbnail_style": "bold"},
    "clips": [dict(_clip84)],
}
with backend._store_lock:
    _jobs = backend._load_jobs()
    _jobs[_thumb4_id] = _job84
    backend._save_jobs(_jobs)
(_thumb4_dir / "clip1_thumb.jpg").unlink()
backend._generate_thumbnails(_thumb4_id)
assert (_thumb4_dir / "clip1_thumb.jpg").exists()
_im84b = _Image.open(_thumb4_dir / "clip1_thumb.jpg").convert("RGB")
assert _im84b.getpixel((5, 960))[1] > 90  # bold border → style honoured
assert client.delete(f"/api/jobs/{_thumb4_id}").status_code == 204
print("S8.4 stored style OK (_generate_thumbnails honours bold)")
print("SERIES 8 STEP 4 CHECKS PASSED")


# ── Series 8 polish (from the user's first real full-interactive clip) ──
# 1) Smoother zoom constants; 2) CTA/thumbnail pill contrast by
# luminance; 3) caption safe zone; 4) clip-end trailing trim;
# 5) page-level emoji. (Keyframe/synthetic-zoom asserts above already
# cover the new 1.15 depth + 1.6 s hold on real renders.)
assert (_rc8.PUNCH_ZOOM, _rc8.PUNCH_MIN_HOLD, _rc8.PUNCH_EASE) == \
    (1.15, 1.6, 0.5)
assert "pow(" in _rc8._zoom_expr(_kf8) and "6*" in _rc8._zoom_expr(_kf8)
print("S8 polish zoom OK (1.15 depth, 1.6s hold, 0.5s smootherstep)")

# 2) Contrast: light pills get ink text, dark pills keep white — in the
# renderer (CTA style line) and the backend (bold thumbnail pill).
for _rgb_pol, _want_pol in [((255, 212, 0), (28, 42, 33)),      # yellow
                            ((4, 120, 87), (255, 255, 255)),     # emerald
                            ((255, 255, 255), (28, 42, 33)),     # white
                            ((0, 0, 0), (255, 255, 255))]:       # black
    assert _rc8.pill_text_rgb(_rgb_pol) == _want_pol, _rgb_pol
    assert backend._pill_text_rgb(_rgb_pol) == _want_pol, _rgb_pol
_ass_yellow_pol = _rc8.build_ass_captions(
    _words8, 0, 6, cta_text="Follow for more",
    cta_colour=_rc8.hex_to_ass_colour("#FFD400"))
_cta_style_pol = next(l for l in _ass_yellow_pol.splitlines()
                      if l.startswith("Style: CTA"))
assert "&H00212A1C" in _cta_style_pol, _cta_style_pol  # ink text
assert ",60,60,520,1" in _cta_style_pol  # above raised captions
_ass_emerald_pol = _rc8.build_ass_captions(
    _words8, 0, 6, cta_text="Follow for more")
assert "&H00FFFFFF,&H00FFFFFF,&H00577804" in _ass_emerald_pol
print("S8 polish contrast OK (yellow/white->ink, emerald/black->white)")

# Yellow bold thumbnail: pill band carries dark (ink) text pixels.
_pol_id = "smokeseries8polish"
_pol_dir = backend.OUTPUTS_DIR / _pol_id
_pol_dir.mkdir(parents=True, exist_ok=True)
_shutil84.copy(_full83, _pol_dir / "clip1.mp4")
assert backend._make_thumbnail(
    _pol_id, dict(_clip84), style="bold",
    brand_color="#FFD400") == "clip1_thumb.jpg"
_im_pol = _Image.open(_pol_dir / "clip1_thumb.jpg").convert("RGB")
_dark_pol = sum(1 for y in range(1400, 1680, 4) for x in range(100, 900, 4)
                if sum(_im_pol.getpixel((x, y))) < 200)
assert _dark_pol > 50, _dark_pol  # ink text on the yellow pill
print("S8 polish thumbnail OK (ink text on yellow brand pill)")

# 3) Caption safe zone: every template's MarginV clears the bottom
# ~13% (250 px) of 1920; synthetic frame proves caption pixels sit
# above the danger zone on a plain background.
for _tpl_pol in ("classic", "bold", "minimal"):
    assert _rc8.CAPTION_TEMPLATES[_tpl_pol]["margin_v"] >= 250, _tpl_pol
    _hdr_pol = _rc8.build_ass_header(_tpl_pol)
    _style_pol = next(l for l in _hdr_pol.splitlines()
                      if l.startswith("Style: Default"))
    assert ",15,15,260,1" in _style_pol, _style_pol
_plain_pol = _tmp8 / "plain.mp4"
_sp8.run([_ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i",
          "color=c=0x102030:s=1280x720:r=30:d=3", "-f", "lavfi", "-i",
          "sine=frequency=440:d=3", "-c:v", "libx264",
          "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
          str(_plain_pol)], check=True)
_cap_ass_pol = _tmp8 / "cap_pol.ass"
_cap_ass_pol.write_text(_rc8.build_ass_captions(_words8, 0, 6),
                        encoding="utf-8")
_cap_out_pol = _tmp8 / "cap_pol.mp4"
assert _rc8.render_clip(str(_plain_pol), str(_cap_ass_pol),
                        str(_cap_out_pol), 0, 3)
_cap_frame_pol = _frame83(_cap_out_pol, 0.7, "cappol")
_bright_ys_pol = [y for y in range(0, 1920, 2) for x in range(0, 1080, 2)
                  if sum(_cap_frame_pol.getpixel((x, y))) > 600]
assert _bright_ys_pol, "caption text not found in frame"
assert max(_bright_ys_pol) <= 1920 - 250, max(_bright_ys_pol)
print("S8 polish safe zone OK (MarginV 260, captions above bottom 13%)")

# 4) Trailing trim: gap > 1.5 s caps at last word + 0.5 s; smaller
# gaps and wordless clips are untouched; synthetic render duration.
_words_pol = [{"word": "done.", "start": 2.5, "end": 3.0}]
assert _rc8.effective_clip_end(_words_pol, 0, 11.0) == 3.5
assert _rc8.effective_clip_end(_words_pol, 0, 4.5) == 4.5   # gap = 1.5
assert _rc8.effective_clip_end(_words_pol, 0, 4.4) == 4.4
assert _rc8.effective_clip_end([], 0, 11.0) == 11.0
assert _rc8.effective_clip_end(_words8, 0, 6) == 6  # gap 0.3, untouched
(_tmp8 / "clips_trail.json").write_text(_json8.dumps([{
    "start": 0, "end": 6, "score": 0.9}]), encoding="utf-8")
(_tmp8 / "transcript_trail.json").write_text(
    _json8.dumps({"words": _words_pol}), encoding="utf-8")
_trail_dir_pol = _tmp8 / "out_trail"
_proc_pol = _sp8.run(
    [_sys8.executable,
     str(backend.REPO_ROOT / "pipeline" / "render_clips.py"),
     "--video", str(_src8), "--clips", str(_tmp8 / "clips_trail.json"),
     "--transcript", str(_tmp8 / "transcript_trail.json"),
     "--output-dir", str(_trail_dir_pol)],
    cwd=str(_tmp8), capture_output=True, text=True,
    encoding="utf-8", errors="replace", timeout=300)
assert _proc_pol.returncode == 0, (_proc_pol.stdout + _proc_pol.stderr)[-800:]
assert "trailing trim" in _proc_pol.stdout, _proc_pol.stdout[-800:]
_trail_out_pol = next(_trail_dir_pol.glob("*.mp4"))
assert abs(float(_probe8(_trail_out_pol)["format"]["duration"]) - 3.5) < 0.2
print("S8 polish trailing trim OK (gap>1.5 caps, else untouched, render)")

# 5) Page-level emoji: number wins emphasis, concept word still gets
# the emoji; max one per page; off = identical.
_words_emoji_pol = [{"word": w, "start": a, "end": b} for w, a, b in [
    ("Only", 0.0, 0.3), ("20", 0.3, 0.6), ("hours", 0.6, 1.0),
    ("to", 1.0, 1.2), ("learn", 1.2, 1.6), ("it.", 1.6, 2.0)]]
_ass_emoji_pol = _rc8.build_ass_captions(
    _words_emoji_pol, 0, 3, emphasis=True, emoji=True)
assert "hours ⏰" in _ass_emoji_pol, _ass_emoji_pol
assert "📚" not in _ass_emoji_pol  # max one emoji per page
assert _ass_emoji_pol.count("⏰") == 1
_ass_noemoji_pol = _rc8.build_ass_captions(
    _words_emoji_pol, 0, 3, emphasis=True, emoji=False)
assert "⏰" not in _ass_noemoji_pol
# Existing Step 1 words: page 2 (5000 emphasised, money concept) now
# also earns its emoji — two money emojis across the three pages.
assert _ass_emoji8.count("💰") == 2, _ass_emoji8
print("S8 polish emoji OK (page-level, max 1/page, off identical)")
print("SERIES 8 POLISH CHECKS PASSED")


# ── Series 8 Step 5: b-roll overlays + split-screen layout ──────────────
# Opt-in, default off/standard. Pexels is stubbed (no key/network in
# the sandbox); renders use a generated magenta "stock" clip.
import broll as _broll85

# A) Options plumbing + split ASS geometry; standard unchanged.
_opts85 = backend.JobOptions()
assert (_opts85.broll, _opts85.layout) == (False, "standard")
assert backend._interactive_args({"broll": True, "layout": "split"}) == [
    "--broll", "--layout", "split"]
assert backend._interactive_args({"layout": "standard"}) == []
_ass_split85 = _rc8.build_ass_captions(
    _words8, 0, 6, layout="split", cta_text="Follow for more",
    hook_text="Hook here")
_style85 = next(l for l in _ass_split85.splitlines()
                if l.startswith("Style: Default"))
assert ",15,15,800,1" in _style85, _style85  # captions below the seam
assert "\\move(540,960,540,900,0,300)" in _ass_split85  # CTA above them
assert ",60,60,1020,1" in _ass_split85
assert _rc8.build_ass_captions(_words8, 0, 6) == _ass_off8
print("S8.5 options/ASS OK (default off/standard, split seam geometry)")

# B) Concept detection: deterministic queries, spacing + cap.
_words85 = [{"word": w, "start": a, "end": a + 0.4} for w, a in [
    ("money", 0.5), ("city", 2.0), ("gym", 8.0), ("code", 15.0),
    ("food", 22.0), ("travel", 29.0), ("paise", 36.0)]]
_moments85 = _broll85.detect_broll_moments(_words85, 0, 40)
assert [m["query"] for m in _moments85] == [
    "money cash", "gym workout", "programming code", "food cooking"], \
    _moments85  # city skipped (<6s), cap 4
assert all(b["start"] - a["start"] >= 6
           for a, b in zip(_moments85, _moments85[1:]))
assert all(m["duration"] == 2.5 for m in _moments85)
print("S8.5 concept detection OK (queries, 6s spacing, max 4)")

# C) File choice: smallest >=720p, portrait preferred; else largest.
_video85 = {"video_files": [
    {"width": 1920, "height": 1080, "link": "https://x/big.mp4"},
    {"width": 720, "height": 1280, "link": "https://x/portrait.mp4"},
    {"width": 540, "height": 960, "link": "https://x/small.mp4"}]}
assert _broll85.choose_video_file(_video85)["link"].endswith("portrait.mp4")
assert _broll85.choose_video_file({"video_files": [
    {"width": 640, "height": 360, "link": "https://x/a.mp4"},
    {"width": 854, "height": 480, "link": "https://x/b.mp4"}]}
)["link"].endswith("b.mp4")
assert _broll85.choose_video_file({"video_files": []}) is None
print("S8.5 file choice OK (portrait >=720p smallest, fallback largest)")

# D) Stubbed fetch: cache + credits manifest; cache hit needs no
# network/key; no-key and API-failure degrade gracefully.
_cache85 = _tmp8 / "broll_cache"
_calls85 = []


def _fetch85(url, headers):
    _calls85.append((url, headers))
    assert headers["Authorization"] == "stub-key"
    return {"videos": [{
        "id": 4242, "url": "https://www.pexels.com/video/4242/",
        "user": {"name": "Stub Photographer",
                 "url": "https://www.pexels.com/@stub"},
        "video_files": [
            {"width": 720, "height": 1280,
             "link": "https://videos.pexels.com/stub.mp4"}]}]}


def _download85(url, dest):
    dest.write_bytes(b"stub stock bytes")


_clip85 = [{"start": 0, "end": 10}]
_words_money85 = [{"word": "money", "start": 1.0, "end": 1.4}]
_plan85, _status85, _msg85 = _broll85.prepare_broll_plan(
    _clip85, _words_money85, _cache85, api_key="stub-key",
    fetch_json=_fetch85, download=_download85)
assert _status85 == "ready" and _msg85 is None, (_status85, _msg85)
_moment85 = _plan85["clips"][0]["moments"][0]
assert _moment85["start"] == 1.0 and _moment85["query"] == "money cash"
assert _Path_top(_moment85["path"]).exists()
assert _plan85["clips"][0]["split_files"] == [_moment85["path"]]
_manifest85 = _json8.loads((_cache85 / "credits.json").read_text())
assert len(_manifest85) == 1, _manifest85
_entry85 = _manifest85[0]
assert _entry85["query"] == "money cash" and _entry85["pexels_id"] == 4242
assert _entry85["provider"] == "pexels" and _entry85["provider_id"] == 4242
assert "_pexels4242" in _entry85["file"]
assert _entry85["photographer"] == "Stub Photographer"
assert _entry85["page_url"] == "https://www.pexels.com/video/4242/"
assert "Pexels licence" in _entry85["licence"]
# Cache hit: fetch must not be called, no key needed.
_plan85b, _status85b, _ = _broll85.prepare_broll_plan(
    _clip85, _words_money85, _cache85, api_key=None,
    fetch_json=lambda *a: (_ for _ in ()).throw(AssertionError("network!")),
    download=_download85)
assert _status85b == "ready"
assert _plan85b["clips"][0]["moments"][0]["path"] == _moment85["path"]
# No key + empty cache -> not_configured, empty plan, no raise.
os.environ.pop("PEXELS_API_KEY", None)
os.environ.pop("PIXABAY_API_KEY", None)
os.environ.pop("COVERR_API_KEY", None)
_plan85c, _status85c, _msg85c = _broll85.prepare_broll_plan(
    _clip85, _words_money85, _tmp8 / "broll_cache_empty")
assert _status85c == "not_configured" and "PEXELS_API_KEY" in _msg85c
assert "PIXABAY_API_KEY" in _msg85c and "paused" in _msg85c
assert "pixabay.com/api/docs" in _msg85c
assert "COVERR_API_KEY" in _msg85c and "broll_local" in _msg85c
assert _plan85c["clips"][0]["moments"] == []
# API failure -> failed, empty plan, no raise.
_plan85d, _status85d, _msg85d = _broll85.prepare_broll_plan(
    _clip85, _words_money85, _tmp8 / "broll_cache_fail",
    api_key="stub-key",
    fetch_json=lambda *a: (_ for _ in ()).throw(OSError("api down")),
    download=_download85)
assert _status85d == "failed" and "api down" in _msg85d
assert "Pexels" in _msg85d
assert _plan85d["clips"][0]["moments"] == []
# No concept words -> ready with an explanatory message.
_, _status85e, _msg85e = _broll85.prepare_broll_plan(
    _clip85, [{"word": "hello", "start": 1.0, "end": 1.4}], _cache85)
assert _status85e == "ready" and "No visual concept" in _msg85e
print("S8.5 fetch/cache OK (manifest, cache hit, no-key, failure)")

# D2) Pixabay fallback provider (Pexels paused new key issuance):
# precedence, file choice, stubbed fetch -> cache + manifest with
# provider, cache hit, failure, and legacy Pexels cache entries.
assert _broll85.select_provider("p", "x", "c") == ("pexels", "p")
assert _broll85.select_provider(None, "x", "c") == ("pixabay", "x")
assert _broll85.select_provider("", "x", "c") == ("pixabay", "x")
assert _broll85.select_provider(None, None, "c") == ("coverr", "c")
assert _broll85.select_provider(None, None, None) == (None, None)
_hit85 = {"id": 777, "pageURL": "https://pixabay.com/videos/777/",
          "user": "Stub Pixabay User",
          "videos": {
              "large": {"url": "https://cdn.pixabay.com/big.mp4",
                        "width": 1920, "height": 1080, "size": 9},
              "medium": {"url": "https://cdn.pixabay.com/portrait.mp4",
                         "width": 720, "height": 1280, "size": 5},
              "small": {"url": "https://cdn.pixabay.com/small.mp4",
                        "width": 640, "height": 360, "size": 2},
              "tiny": {"url": "https://cdn.pixabay.com/tiny.mp4",
                       "width": 320, "height": 180, "size": 1}}}
assert _broll85.choose_pixabay_video_file(_hit85)["link"].endswith(
    "portrait.mp4")
assert _broll85.choose_pixabay_video_file({"videos": {
    "small": {"url": "https://x/a.mp4", "width": 640, "height": 360},
    "medium": {"url": "https://x/b.mp4", "width": 854, "height": 480}}
})["link"].endswith("b.mp4")  # nothing >=720p -> largest
assert _broll85.choose_pixabay_video_file({"videos": {}}) is None
assert _broll85.choose_pixabay_video_file({}) is None

_pix_calls85 = []


def _fetch_pix85(url, headers):
    _pix_calls85.append((url, headers))
    assert url.startswith("https://pixabay.com/api/videos/?"), url
    assert "key=pix-stub" in url and "q=money+cash" in url, url
    assert "per_page=5" in url, url
    assert "Authorization" not in headers, headers
    return {"total": 1, "totalHits": 1, "hits": [_hit85]}


_pix_cache85 = _tmp8 / "broll_cache_pixabay"
_plan_pix85, _status_pix85, _msg_pix85 = _broll85.prepare_broll_plan(
    _clip85, _words_money85, _pix_cache85, api_key="",
    pixabay_api_key="pix-stub", fetch_json=_fetch_pix85,
    download=_download85)
assert _status_pix85 == "ready" and _msg_pix85 is None
_moment_pix85 = _plan_pix85["clips"][0]["moments"][0]
assert _Path_top(_moment_pix85["path"]).exists()
assert "_pixabay777" in _moment_pix85["path"]
_manifest_pix85 = _json8.loads((_pix_cache85 / "credits.json").read_text())
assert len(_manifest_pix85) == 1, _manifest_pix85
_entry_pix85 = _manifest_pix85[0]
assert _entry_pix85["provider"] == "pixabay"
assert _entry_pix85["provider_id"] == 777
assert _entry_pix85["pixabay_id"] == 777
assert _entry_pix85["query"] == "money cash"
assert _entry_pix85["photographer"] == "Stub Pixabay User"
assert _entry_pix85["page_url"] == "https://pixabay.com/videos/777/"
assert "Pixabay" in _entry_pix85["licence"]
assert (_entry_pix85["width"], _entry_pix85["height"]) == (720, 1280)
# Pixabay cache hit: no network, no keys of either kind.
_plan_pix85b, _status_pix85b, _ = _broll85.prepare_broll_plan(
    _clip85, _words_money85, _pix_cache85, api_key="",
    pixabay_api_key="",
    fetch_json=lambda *a: (_ for _ in ()).throw(AssertionError("network!")),
    download=_download85)
assert _status_pix85b == "ready"
assert _plan_pix85b["clips"][0]["moments"][0]["path"] == \
    _moment_pix85["path"]
# Both keys set -> Pexels wins (fetch sees the Pexels endpoint).
_both_calls85 = []


def _fetch_both85(url, headers):
    _both_calls85.append((url, headers))
    if "api.pexels.com" in url:
        assert headers["Authorization"] == "pex-stub"
        return {"videos": [{
            "id": 4242, "url": "https://www.pexels.com/video/4242/",
            "user": {"name": "Stub Photographer", "url": None},
            "video_files": [{"width": 720, "height": 1280,
                             "link": "https://videos.pexels.com/s.mp4"}]}]}
    raise AssertionError(f"Pixabay must not be called: {url}")


_plan_both85, _status_both85, _ = _broll85.prepare_broll_plan(
    _clip85, _words_money85, _tmp8 / "broll_cache_both",
    api_key="pex-stub", pixabay_api_key="pix-stub",
    fetch_json=_fetch_both85, download=_download85)
assert _status_both85 == "ready" and len(_both_calls85) == 1
assert "_pexels4242" in _plan_both85["clips"][0]["moments"][0]["path"]
# Pixabay API failure -> failed naming Pixabay, empty plan, no raise.
_plan_pixfail85, _status_pixfail85, _msg_pixfail85 = \
    _broll85.prepare_broll_plan(
        _clip85, _words_money85, _tmp8 / "broll_cache_pixfail",
        api_key="", pixabay_api_key="pix-stub",
        fetch_json=lambda *a: (_ for _ in ()).throw(OSError("pix down")),
        download=_download85)
assert _status_pixfail85 == "failed" and "pix down" in _msg_pixfail85
assert "Pixabay" in _msg_pixfail85
assert _plan_pixfail85["clips"][0]["moments"] == []
# Legacy cache entry (no provider field, pexels_id only) still hits
# with no keys at all.
_legacy85 = _tmp8 / "broll_cache_legacy"
_legacy85.mkdir(parents=True, exist_ok=True)
(_legacy85 / "money-cash_pexels99.mp4").write_bytes(b"legacy bytes")
(_legacy85 / "credits.json").write_text(_json8.dumps([{
    "query": "money cash", "pexels_id": 99,
    "file": "money-cash_pexels99.mp4"}]), encoding="utf-8")
_plan_legacy85, _status_legacy85, _ = _broll85.prepare_broll_plan(
    _clip85, _words_money85, _legacy85, api_key="", pixabay_api_key="",
    fetch_json=lambda *a: (_ for _ in ()).throw(AssertionError("network!")),
    download=_download85)
assert _status_legacy85 == "ready"
assert _plan_legacy85["clips"][0]["moments"][0]["path"].endswith(
    "money-cash_pexels99.mp4")
print("S8.5 pixabay OK (precedence, file choice, manifest, cache, "
      "failure, legacy cache)")

# D3) Coverr third provider + local-folder zero-API route.
# Coverr file choice: urls dict, mp4_download preferred, junk ignored.
assert _broll85.choose_coverr_video_file({
    "urls": {"preview": "https://x/prev.jpg",
             "mp4": "https://x/plain.mp4",
             "mp4_download": "https://x/dl.mp4"}})["link"].endswith("dl.mp4")
assert _broll85.choose_coverr_video_file(
    {"download_url": "https://x/direct.mp4"})["link"].endswith("direct.mp4")
assert _broll85.choose_coverr_video_file(
    {"url": "https://coverr.co/videos/abc"}) is None  # page, not a file
assert _broll85.choose_coverr_video_file({}) is None
_cov_calls85 = []


def _fetch_cov85(url, headers):
    _cov_calls85.append((url, headers))
    assert url.startswith("https://api.coverr.co/videos?"), url
    assert "query=money+cash" in url, url
    assert headers["Authorization"] == "Bearer cov-stub", headers
    return {"hits": [{
        "id": "cov123", "width": 1920, "height": 1080,
        "urls": {"mp4_download": "https://storage.coverr.co/cov.mp4",
                 "preview": "https://storage.coverr.co/cov.jpg"},
        "user": {"name": "Stub Coverr User", "url": None}}]}


_cov_cache85 = _tmp8 / "broll_cache_coverr"
_plan_cov85, _status_cov85, _msg_cov85 = _broll85.prepare_broll_plan(
    _clip85, _words_money85, _cov_cache85, api_key="",
    pixabay_api_key="", coverr_api_key="cov-stub",
    fetch_json=_fetch_cov85, download=_download85)
assert _status_cov85 == "ready" and _msg_cov85 is None
assert "_coverrcov123" in _plan_cov85["clips"][0]["moments"][0]["path"]
_entry_cov85 = _json8.loads((_cov_cache85 / "credits.json").read_text())[0]
assert _entry_cov85["provider"] == "coverr"
assert _entry_cov85["provider_id"] == "cov123"
assert _entry_cov85["photographer"] == "Stub Coverr User"
assert "Coverr" in _entry_cov85["licence"]
# Coverr failure -> failed naming Coverr, no raise.
_, _status_covfail85, _msg_covfail85 = _broll85.prepare_broll_plan(
    _clip85, _words_money85, _tmp8 / "broll_cache_covfail",
    api_key="", pixabay_api_key="", coverr_api_key="cov-stub",
    fetch_json=lambda *a: (_ for _ in ()).throw(OSError("cov down")),
    download=_download85)
assert _status_covfail85 == "failed" and "Coverr" in _msg_covfail85
# Local folder: concept dir wins with NO keys and NO network, and
# beats an API key that is also set (fetch must not be called).
_local85 = _tmp8 / "local_case" / "broll_local"
(_local85 / "money").mkdir(parents=True, exist_ok=True)
(_local85 / "money" / "b-second.mp4").write_bytes(b"local b")
(_local85 / "money" / "a-first.mp4").write_bytes(b"local a")
(_local85 / "money" / "notes.txt").write_bytes(b"not a video")
_local_cache85 = _tmp8 / "broll_cache_local"
_plan_local85, _status_local85, _msg_local85 = \
    _broll85.prepare_broll_plan(
        _clip85, _words_money85, _local_cache85, api_key="pex-stub",
        pixabay_api_key="pix-stub", coverr_api_key="cov-stub",
        local_dir=_local85,
        fetch_json=lambda *a: (_ for _ in ()).throw(
            AssertionError("API must not be called when local exists")),
        download=_download85)
assert _status_local85 == "ready" and _msg_local85 is None
_moment_local85 = _plan_local85["clips"][0]["moments"][0]
assert _moment_local85["path"].endswith("a-first.mp4"), _moment_local85
_entry_local85 = _json8.loads(
    (_local_cache85 / "credits.json").read_text())[0]
assert _entry_local85["provider"] == "local"
assert _entry_local85["concept"] == "money"
assert _entry_local85["provider_id"] == "a-first.mp4"
# Default local dir is the cache dir's broll_local sibling.
assert _broll85.default_local_dir(_tmp8 / "broll_cache") == \
    _tmp8 / "broll_local"
assert "money" in _broll85.BROLL_CONCEPT_SLUGS
assert "success" in _broll85.BROLL_CONCEPT_SLUGS
print("S8.5 coverr+local OK (stub fetch, manifest, local wins, "
      "no key/network)")

# E) Synthetic renders: magenta stock clip; window present only
# during the moment, border visible, captions intact; split seam,
# bottom footage, seam captions, CTA; split blur fallback.
_stock85 = _tmp8 / "stock85.mp4"
_sp8.run([_ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i",
          "color=c=magenta:s=1280x720:r=30:d=4", "-c:v", "libx264",
          "-pix_fmt", "yuv420p", str(_stock85)], check=True)
_plan_file85 = _tmp8 / "broll_plan85.json"
_plan_file85.write_text(_json8.dumps({"version": 1, "clips": [{
    "moments": [{"concept": "money", "query": "money cash",
                 "word": "money", "start": 1.0, "duration": 2.5,
                 "path": str(_stock85)}],
    "split_files": [str(_stock85)]}]}), encoding="utf-8")


def _is_magenta85(px):
    return px[0] > 180 and px[1] < 90 and px[2] > 180


_broll_out85 = _render83("broll", ["--broll", "--broll-plan",
                                   str(_plan_file85), "--hook-overlay"])
assert not _is_magenta85(_frame83(_broll_out85, 0.5, "broll").getpixel((540, 740)))
assert _is_magenta85(_frame83(_broll_out85, 2.0, "broll").getpixel((540, 740)))
assert not _is_magenta85(_frame83(_broll_out85, 4.5, "broll").getpixel((540, 740)))
_border85 = _frame83(_broll_out85, 2.0, "broll").getpixel((41, 700))
assert _border85[1] > 90 and _border85[0] < 60, _border85  # emerald border
_cap85 = _frame83(_broll_out85, 3.0, "broll")
assert any(sum(_cap85.getpixel((x, y))) > 600
           for y in range(1400, 1700, 4) for x in range(0, 1080, 4))
print("S8.5 b-roll overlay OK (window timing, border, captions intact)")

_split_out85 = _render83("split", ["--broll", "--broll-plan",
                                   str(_plan_file85), "--layout", "split",
                                   "--hook-overlay", "--progress-bar",
                                   "--cta-card"])
_split_frame85 = _frame83(_split_out85, 2.0, "split")
assert not _is_magenta85(_split_frame85.getpixel((540, 480)))   # speaker
assert _is_magenta85(_split_frame85.getpixel((540, 1440)))      # footage
assert not _is_magenta85(_split_frame85.getpixel((200, 955)))   # seam
assert _is_magenta85(_split_frame85.getpixel((200, 965)))
_cap_split85 = _frame83(_split_out85, 3.0, "split")
_bright_ys85 = [y for y in range(960, 1250, 2)
                if any(sum(_cap_split85.getpixel((x, y))) > 600
                       for x in range(0, 1080, 4))]
assert _bright_ys85 and min(_bright_ys85) <= 1200, _bright_ys85[:3]
_cta_split85 = _frame83(_split_out85, 5.3, "split")
assert sum(1 for y in range(780, 960, 4) for x in range(150, 930, 4)
           if _cta_split85.getpixel((x, y))[1] > 90
           and _cta_split85.getpixel((x, y))[0] < 60) > 200
_meta85 = _probe8(_split_out85)
_vid85 = next(st for st in _meta85["streams"]
              if st["codec_type"] == "video")
assert (_vid85["width"], _vid85["height"]) == (1080, 1920)
assert abs(float(_meta85["format"]["duration"]) - 6.0) < 0.2, _meta85
print("S8.5 split OK (seam 960, footage bottom, seam captions, CTA)")

_blur_out85 = _render83("splitblur", ["--layout", "split"])
_blur_frame85 = _frame83(_blur_out85, 2.0, "splitblur")
assert not _is_magenta85(_blur_frame85.getpixel((540, 1440)))
assert sum(_blur_frame85.getpixel((540, 1440))) < \
    sum(_blur_frame85.getpixel((540, 480)))  # darkened blur fallback
print("S8.5 split blur fallback OK (no footage -> blurred source)")

# F) Trim re-renders carry broll/layout flags + a prepared plan, and
# the job records the b-roll status (no key -> not_configured).
_trim85_id = "smokeseries85trim"
_trim85_dir = backend.OUTPUTS_DIR / _trim85_id
_trim85_dir.mkdir(parents=True, exist_ok=True)
(_trim85_dir / "transcript.json").write_text(
    _json8.dumps({"words": _words_money85}), encoding="utf-8")
_trim85_job = {
    "id": _trim85_id, "source_type": "upload", "source": "src.mp4",
    "source_path": str(_src8), "video_id": None, "thumbnail_url": None,
    "embed_url": None, "status": "done", "step": "Complete",
    "error": None, "created_at": 1700000000.0,
    "started_at": 1700000000.0, "finished_at": 1700000060.0,
    "options": {"num_clips": 1, "language": None, "model": "base",
                "broll": True, "layout": "split"},
    "clips": [{"clip_id": "1", "title": "S8.5 trim", "score": 0.5,
               "duration": 6.0, "filename": "clip1.mp4", "size_mb": 0.1,
               "tracking_mode": None, "start": 0.0, "end": 6.0}],
}
with backend._store_lock:
    _jobs = backend._load_jobs()
    _jobs[_trim85_id] = _trim85_job
    backend._save_jobs(_jobs)
_captured85 = {}
_orig_run85 = backend._run_registered
_orig_cache85 = backend.BROLL_CACHE_DIR
backend.BROLL_CACHE_DIR = _tmp8 / "broll_cache_trim"
backend._run_registered = lambda job_id, cmd, **kw: (
    _captured85.update(cmd=cmd), _FakeProc8())[1]
try:
    backend._run_trim(_trim85_id, "1", 0.0, 5.0)
finally:
    backend._run_registered = _orig_run85
    backend.BROLL_CACHE_DIR = _orig_cache85
for _flag85 in ("--broll", "--layout", "split", "--broll-plan"):
    assert _flag85 in _captured85["cmd"], _captured85
_job85 = client.get(f"/api/jobs/{_trim85_id}").json()
assert _job85["broll_status"] == "not_configured", _job85["broll_status"]
assert _job85["options"]["broll"] is True
assert _job85["options"]["layout"] == "split"
assert client.delete(f"/api/jobs/{_trim85_id}").status_code == 204
print("S8.5 trim OK (flags + plan carried, status recorded)")
print("SERIES 8 STEP 5 CHECKS PASSED")

# ── Review recovery + render error surfacing (2026-12-11 incident) ──────
# A review job reached awaiting_selection, every picked candidate failed
# in FFmpeg, and the error showed only "FFmpeg failed" (the tail picker
# discarded FFmpeg's stderr). Fixes under test: stderr tail surfacing,
# _enter_review failure marks the job failed (never stuck running),
# startup recovery returns failed/stuck review jobs to
# awaiting_selection, a pipeline that hangs after writing
# candidates.json is terminated by the watchdog, and the full
# interactive stack renders through the selection path.
_tail_rec = backend._render_error_tail(
    "[Render] Running FFmpeg for x.mp4...\n"
    "[Render][ERROR] FFmpeg failed:\n"
    "line one\nDecoder not found for stream 0\n"
    "Error while opening decoder\n")
assert "Decoder not found" in _tail_rec, _tail_rec
assert "FFmpeg failed" not in _tail_rec
print("render error tail OK (FFmpeg stderr surfaced, not just the header)")

os.environ.pop("GEMINI_API_KEY", None)


def _fab_review_job(job_id, status, with_candidates=True, clips=None,
                    options=None):
    out_dir = backend.OUTPUTS_DIR / job_id
    out_dir.mkdir(parents=True, exist_ok=True)
    if with_candidates:
        (out_dir / "candidates.json").write_text(_json8.dumps([
            {"start": 0.0, "end": 6.0, "duration": 6.0, "score": 0.62,
             "hook_text": "save 5000 money fast"}]), encoding="utf-8")
    (out_dir / "transcript.json").write_text(
        _json8.dumps({"words": _words8}), encoding="utf-8")
    job = {
        "id": job_id, "source_type": "youtube",
        "source": "https://www.youtube.com/watch?v=RECOVER0000",
        "source_path": str(_src8), "video_id": "RECOVER0000",
        "thumbnail_url": None, "embed_url": None,
        "status": status, "step": "Rendering",
        "error": "None of the selected candidates could be rendered.",
        "created_at": 1700000000.0, "started_at": 1700000000.0,
        "finished_at": 1700000060.0,
        "options": options or {"num_clips": 1, "language": None,
                               "model": "base",
                               "selection_mode": "review"},
        "clips": clips or [], "candidates": [],
    }
    with backend._store_lock:
        _jobs = backend._load_jobs()
        _jobs[job_id] = job
        backend._save_jobs(_jobs)
    return job


# _enter_review raising must fail the job cleanly, with traceback logged.
_fab_review_job("smokerecguard", "running")
_orig_enter_rec = backend._enter_review
backend._enter_review = lambda jid: (_ for _ in ()).throw(
    RuntimeError("boom-enter-review"))
try:
    assert backend._enter_review_guarded("smokerecguard") is False
finally:
    backend._enter_review = _orig_enter_rec
_job_rec = client.get("/api/jobs/smokerecguard").json()
assert _job_rec["status"] == "failed", _job_rec
assert "RuntimeError" in _job_rec["error"]
assert "boom-enter-review" in _job_rec["error"]
_log_rec = (backend.LOG_DIR / "smokerecguard.log").read_text(
    encoding="utf-8")
assert "boom-enter-review" in _log_rec and "Traceback" in _log_rec
assert client.delete("/api/jobs/smokerecguard").status_code == 204
print("enter-review guard OK (exception -> failed + traceback in log)")

# Failed selection-render job recovers to awaiting_selection; jobs
# without candidates or with clips already rendered are untouched.
_full_opts_rec = {
    "num_clips": 1, "language": None, "model": "base",
    "selection_mode": "review", "focus": "mixed",
    "caption_template": "bold", "brand_color": "#FFD400",
    "punch_in": True, "caption_emphasis": True, "caption_emoji": True,
    "sfx": True, "hook_overlay": True, "progress_bar": True,
    "cta_card": True, "layout": "split", "broll": False,
    "thumbnail_style": "bold",
}
_fab_review_job("smokerecover1", "failed", options=_full_opts_rec)
_fab_review_job("smokerecover2", "failed", with_candidates=False)
_fab_review_job("smokerecover3", "failed", clips=[{
    "clip_id": "1", "title": "already rendered", "score": 0.5,
    "duration": 6.0, "filename": "x.mp4", "size_mb": 0.1,
    "tracking_mode": None}])
_recovered_rec = backend._recover_stuck_review_jobs()
assert "smokerecover1" in _recovered_rec, _recovered_rec
assert "smokerecover2" not in _recovered_rec
assert "smokerecover3" not in _recovered_rec
_job_rec = client.get("/api/jobs/smokerecover1").json()
assert _job_rec["status"] == "awaiting_selection", _job_rec
assert _job_rec["error"] is None and len(_job_rec["candidates"]) == 1
assert client.get("/api/jobs/smokerecover2").json()["status"] == "failed"
assert client.get("/api/jobs/smokerecover3").json()["status"] == "failed"
print("failed-review recovery OK (re-pick without starting from zero; "
      "no-candidates/with-clips untouched)")

# Full interactive stack through the SELECTION render path (the exact
# combination that failed live: split + punch-in + emphasis/emoji +
# SFX + hook + progress + CTA, Bold template, yellow brand, b-roll off).
_cand_rec = _job_rec["candidates"][0]
backend._run_selection_render("smokerecover1", [_cand_rec])
_job_rec = client.get("/api/jobs/smokerecover1").json()
assert _job_rec["status"] == "done", _job_rec.get("error")
assert len(_job_rec["clips"]) == 1
_clip_rec = _job_rec["clips"][0]
assert "Split" in (_clip_rec["tracking_mode"] or ""), _clip_rec
assert (backend.OUTPUTS_DIR / "smokerecover1"
        / _clip_rec["filename"]).stat().st_size > 10000
print("selection full-stack render OK (split+punch+sfx+hook+progress+"
      "cta+emphasis/emoji, Bold/yellow) ->", _clip_rec["tracking_mode"])
# Full renderer output persists per candidate for diagnosis.
_render_log_rec = (backend.OUTPUTS_DIR / "smokerecover1" / "_select"
                   / f"cand{_cand_rec['candidate_id']}" / "render.log")
assert _render_log_rec.exists(), _render_log_rec
assert "[Render]" in _render_log_rec.read_text(encoding="utf-8")
print("selection render.log persisted OK ->", _render_log_rec.name)
for _jid_rec in ("smokerecover1", "smokerecover2", "smokerecover3"):
    client.delete(f"/api/jobs/{_jid_rec}")

# Watchdog: pipeline writes candidates.json then hangs in shutdown —
# the backend terminates it after the grace period and still pauses
# for selection instead of spinning at "running" forever.
_FAKE_HANG = """
import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
out_dir = Path(args[args.index("--output-dir") + 1])
out_dir.mkdir(parents=True, exist_ok=True)
state_file = Path(os.environ["CLIPPER_STATE_FILE"])
state_file.write_text(json.dumps({
    "status": "running", "current_step": 3,
    "step_name": "Scoring complete \\u2014 awaiting selection",
    "video_id": "hangfake", "video_title": "Hang Fake"}),
    encoding="utf-8")
(out_dir / "candidates.json").write_text(json.dumps([
    {"start": 0.0, "end": 5.0, "duration": 5.0, "score": 0.5,
     "hook_text": "hang candidate"}]), encoding="utf-8")
print("[Pipeline] Stopping after scoring", flush=True)
time.sleep(120)
"""
_hang_dir = tempfile.mkdtemp(prefix="fake_hang_pipeline_")
_hang_path = os.path.join(_hang_dir, "fake_hang.py")
with open(_hang_path, "w", encoding="utf-8") as _fh:
    _fh.write(_FAKE_HANG)
os.environ["CLIPPER_PIPELINE_SCRIPT"] = _hang_path
_orig_grace_rec = backend._REVIEW_EXIT_GRACE_SECONDS
backend._REVIEW_EXIT_GRACE_SECONDS = 1.0
try:
    r = client.post("/api/jobs", json={
        "source_type": "youtube",
        "url": "https://www.youtube.com/watch?v=HANGFAKE000",
        "options": {"num_clips": 1, "selection_mode": "review"}})
    assert r.status_code == 202, r.text
    _hang_id = r.json()["id"]
    _job_rec = _wait_status(_hang_id, ("awaiting_selection", "failed"),
                            timeout=60)
    assert _job_rec["status"] == "awaiting_selection", _job_rec
    assert len(_job_rec["candidates"]) == 1
    print("review watchdog OK (hung pipeline terminated, job paused "
          "for selection)")
    client.delete(f"/api/jobs/{_hang_id}")
finally:
    backend._REVIEW_EXIT_GRACE_SECONDS = _orig_grace_rec
    os.environ.pop("CLIPPER_PIPELINE_SCRIPT", None)
print("REVIEW RECOVERY CHECKS PASSED")


# ── Series 7: reviewer agent (Assist MVP) ──────────────────────────────────
# Verdict parse + gate, taste summary, agreement maths, default mode,
# no-key/off/error fail-soft, and a stubbed-Gemini review E2E proving
# Assist AND Auto both park in awaiting_selection (never auto-render,
# never publish) and agent_decision rows land at selection time.
import feedback as _fb7
import reviewer as _reviewer7

# Gate thresholds (boundaries inclusive as documented).
assert _reviewer7.gate_for(0.80) == "approve"
assert _reviewer7.gate_for(0.79) == "needs_your_eye"
assert _reviewer7.gate_for(0.50) == "needs_your_eye"
assert _reviewer7.gate_for(0.31) == "needs_your_eye"
assert _reviewer7.gate_for(0.30) == "reject"
assert _reviewer7.gate_for("junk") == "needs_your_eye"

# Parse: good payload.
_v7 = _reviewer7.parse_verdicts(_json.dumps([
    {"id": "1", "verdict": "approve", "confidence": 0.9,
     "reason": "punchline lands cleanly", "suggested_rank": 1},
    {"id": "2", "verdict": "reject", "confidence": 0.1,
     "reason": "needs the full video", "suggested_rank": 3},
    {"id": "3", "verdict": "approve", "confidence": 0.55,
     "reason": "decent hook, weak payoff", "suggested_rank": 2},
]), {"1", "2", "3"})
assert _v7["1"]["gate"] == "approve" and _v7["1"]["pre_selected"] is True
assert _v7["2"]["gate"] == "reject" and _v7["2"]["pre_selected"] is False
assert _v7["3"]["gate"] == "needs_your_eye"
assert _v7["3"]["needs_your_eye"] is True and _v7["3"]["pre_selected"] is False
assert _v7["1"]["suggested_rank"] == 1
# Parse: fenced, prose-wrapped, and {"verdicts": [...]} wrapper.
_fenced7 = "```json\n" + _json.dumps(
    [{"id": "1", "verdict": "approve", "confidence": 0.85,
      "reason": "strong", "suggested_rank": 1}]) + "\n```"
assert _reviewer7.parse_verdicts(_fenced7, {"1"})["1"]["gate"] == "approve"
_prose7 = "Here you go: " + _json.dumps(
    [{"id": "1", "confidence": 0.2, "reason": "weak"}]) + " hope that helps"
assert _reviewer7.parse_verdicts(_prose7, {"1"})["1"]["verdict"] == "reject"
_wrap7 = _json.dumps({"verdicts": [
    {"id": "1", "verdict": "approve", "confidence": 0.9, "reason": "x"}]})
assert _reviewer7.parse_verdicts(_wrap7, {"1"})["1"]["gate"] == "approve"
# Parse: garbage never raises; partial + bad types clamp/abstain.
assert _reviewer7.parse_verdicts("not json at all {{{", {"1"}) == {}
assert _reviewer7.parse_verdicts("", {"1"}) == {}
assert _reviewer7.parse_verdicts('{"nope": true}', {"1"}) == {}
_partial7 = _reviewer7.parse_verdicts(_json.dumps([
    {"id": "1", "verdict": "maybe", "confidence": "85",
     "reason": "percent-scale confidence"},
    {"id": "2", "confidence": "high", "reason": "bad type"},
    {"id": "2", "verdict": "approve", "confidence": 0.99,
     "reason": "duplicate must be dropped"},
    {"id": "9", "verdict": "approve", "confidence": 0.99,
     "reason": "unknown id must be dropped"},
    {"verdict": "approve", "confidence": 0.99, "reason": "no id"},
    "not-a-dict",
]), {"1", "2", "3"})
assert _partial7["1"]["confidence"] == 0.85
assert _partial7["1"]["verdict"] == "approve"  # derived from confidence
assert _partial7["2"]["confidence"] == 0.5  # abstains, not the duplicate
assert _partial7["2"]["gate"] == "needs_your_eye"
assert "9" not in _partial7 and "3" not in _partial7  # skipped = absent
assert _partial7["1"]["suggested_rank"] == 1  # filled by confidence order
assert _partial7["2"]["suggested_rank"] == 2
_clamp7 = _reviewer7.parse_verdicts(_json.dumps([
    {"id": "1", "confidence": 1.7, "reason": "over"},
    {"id": "2", "confidence": -0.5, "reason": "under"},
]), {"1", "2"})
assert _clamp7["1"]["confidence"] == 1.0 and _clamp7["2"]["confidence"] == 0.0
print("S7 verdict parse OK (good/fenced/prose/wrapper/garbage/partial/"
      "bad-types/clamp, gate boundaries)")

# Taste summary from a synthetic feedback fixture + empty history.
_taste_rows7 = [
    {"type": "review_decision", "selected": True, "features": {
        "hook_title": "the punchline nobody saw coming",
        "final_score": 88.0, "tags": {"category": "comedy"}}},
    {"type": "review_decision", "selected": True, "features": {
        "hook_title": "funniest reaction of the stream",
        "final_score": 82.0, "tags": {"category": "comedy"}}},
    {"type": "review_decision", "selected": False, "features": {
        "hook_title": "slow intro explaining the setup",
        "final_score": 41.0, "tags": {"category": "general"}}},
    {"type": "publish", "selected": True, "features": {
        "hook_title": "must not count as taste"}},
]
_taste7 = _reviewer7.build_taste_summary(_taste_rows7)
assert "picked 2, rejected 1" in _taste7, _taste7
assert "comedy x2" in _taste7 and "general x1" in _taste7
assert "punchline nobody saw coming" in _taste7
assert "must not count" not in _taste7
assert "No labelled examples yet" in _reviewer7.build_taste_summary([])
print("S7 taste summary OK (synthetic picks/rejects, empty = generic)")

# Agreement maths + clean empty state.
assert _reviewer7.agreement_report([])["agreement_rate"] is None
_agree7 = _reviewer7.agreement_report([
    {"type": "agent_decision", "selected": True,
     "agent": {"gate": "approve", "confidence": 0.9}},
    {"type": "agent_decision", "selected": False,
     "agent": {"gate": "approve", "confidence": 0.85}},
    {"type": "agent_decision", "selected": False,
     "agent": {"gate": "reject", "confidence": 0.1}},
    {"type": "agent_decision", "selected": True,
     "agent": {"gate": "needs_your_eye", "confidence": 0.5}},
    {"type": "review_decision", "selected": True, "agent": {"gate": "approve"}},
])
assert _agree7["total"] == 4 and _agree7["decided"] == 3
assert _agree7["agreed"] == 2 and _agree7["agreement_rate"] == 0.667
assert _agree7["approve_agreed"] == 1 and _agree7["reject_agreed"] == 1
assert _agree7["needs_your_eye_total"] == 1
print("S7 agreement calc OK (2/3 decided, abstention excluded, empty null)")

# Default setting is Assist; monitor jobs store off + auto selection.
assert backend.JobOptions().review_agent == "assist"
try:
    backend.JobOptions(review_agent="yolo")
    raise AssertionError("invalid review_agent must be rejected")
except Exception:
    pass
_mon_opts7 = backend._monitor_job_options({})
assert _mon_opts7["review_agent"] == "off"
assert _mon_opts7["selection_mode"] == "auto"
print("S7 default OK (assist; monitor jobs off/auto, invalid rejected)")

# Fail-soft unit paths: off / no-key / reviewer blowing up.
_cands7 = [{"candidate_id": "1", "hook_title": "h", "excerpt": "e",
            "duration": 10.0, "base_score": 50.0, "final_score": 50.0,
            "tags": None, "signals": {}, "agent": "stale"}]
os.environ.pop("GEMINI_API_KEY", None)
assert backend._review_candidates_for(
    {"options": {"review_agent": "off"}}, _cands7) == "off"
assert _cands7[0]["agent"] is None
assert backend._review_candidates_for(
    {"options": {"review_agent": "assist"}}, _cands7) == "not_configured"
assert _cands7[0]["agent"] is None
_orig_review7 = _reviewer7.review_candidates
_reviewer7.review_candidates = lambda *a, **k: (_ for _ in ()).throw(
    RuntimeError("gemini exploded"))
os.environ["GEMINI_API_KEY"] = "smoke-test-key"
try:
    assert backend._review_candidates_for(
        {"options": {"review_agent": "assist"}}, _cands7) == "error"
    assert _cands7[0]["agent"] is None
finally:
    _reviewer7.review_candidates = _orig_review7
    os.environ.pop("GEMINI_API_KEY", None)
print("S7 fail-soft OK (off / not_configured / error -> verdicts null)")

# Stubbed-Gemini E2E: tagging and reviewer share the HTTP seam; the
# fake routes on prompt content. Assist (default) and Auto must BOTH
# park in awaiting_selection with pre-ticks — never auto-render.
_s7_calls = {"reviewer": 0, "tagging": 0}
_verdict_payload7 = [
    {"id": "1", "verdict": "approve", "confidence": 0.92,
     "reason": "secret hook pays off fast", "suggested_rank": 1},
    {"id": "2", "verdict": "approve", "confidence": 0.55,
     "reason": "question hook, payoff unclear", "suggested_rank": 2},
    {"id": "3", "verdict": "reject", "confidence": 0.12,
     "reason": "list with no payoff shown", "suggested_rank": 3},
]
_tag_payload7 = [
    {"id": str(i), "category": "general", "score": 50,
     "reason": "smoke tag"} for i in (1, 2, 3)]


class _FakeResp7:
    def __init__(self, payload):
        self._body = {"candidates": [{"content": {"parts": [
            {"text": _json.dumps(payload)}]}}]}

    def read(self):
        return _json.dumps(self._body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_urlopen7(req, timeout=None):
    prompt = _json.loads(req.data.decode())["contents"][0]["parts"][0]["text"]
    if "reviewer agent" in prompt:
        _s7_calls["reviewer"] += 1
        return _FakeResp7(_verdict_payload7)
    _s7_calls["tagging"] += 1
    return _FakeResp7(_tag_payload7)


_s7_jobs = []
_orig_urlopen7 = _urlreq.urlopen
os.environ["CLIPPER_PIPELINE_SCRIPT"] = _fake5_path
try:
    # No key: Assist default, clean not_configured, flow unchanged.
    os.environ.pop("GEMINI_API_KEY", None)
    _j7a = _post_s5_job({"num_clips": 1, "selection_mode": "review"})
    _s7_jobs.append(_j7a)
    _job = _wait_status(_j7a, ("awaiting_selection", "failed"))
    assert _job["status"] == "awaiting_selection", _job
    assert _job["options"]["review_agent"] == "assist"  # the default
    assert _job["agent_status"] == "not_configured", _job["agent_status"]
    assert all(c["agent"] is None for c in _job["candidates"])
    print("S7 no-key E2E OK (parks normally, agent_status not_configured)")

    _urlreq.urlopen = _fake_urlopen7
    os.environ["GEMINI_API_KEY"] = "smoke-test-key"
    try:
        # Assist with stubbed Gemini: verdicts land, only the
        # high-confidence approve is pre-selected, job still parks.
        _j7b = _post_s5_job({"num_clips": 1, "selection_mode": "review"})
        _s7_jobs.append(_j7b)
        _job = _wait_status(_j7b, ("awaiting_selection", "failed"))
        assert _job["status"] == "awaiting_selection", _job
        assert _job["agent_status"] == "ok", _job["agent_status"]
        _by7 = {c["candidate_id"]: c for c in _job["candidates"]}
        assert _by7["1"]["agent"]["gate"] == "approve"
        assert _by7["1"]["agent"]["pre_selected"] is True
        assert _by7["2"]["agent"]["needs_your_eye"] is True
        assert _by7["2"]["agent"]["pre_selected"] is False
        assert _by7["3"]["agent"]["gate"] == "reject"
        assert _job["clips"] == []  # nothing rendered without his click
        print("S7 assist E2E OK (verdicts + gate + pre-tick, still parked)")

        # Auto: deliberate opt-in, SAME pause — pre-selected only.
        _j7c = _post_s5_job({"num_clips": 1, "selection_mode": "review",
                             "review_agent": "auto"})
        _s7_jobs.append(_j7c)
        _job = _wait_status(_j7c, ("awaiting_selection", "failed"))
        assert _job["status"] == "awaiting_selection", _job
        assert _job["options"]["review_agent"] == "auto"
        assert _job["agent_status"] == "ok"
        assert _job["clips"] == []  # auto NEVER auto-renders/publishes
        print("S7 auto E2E OK (pre-selected, still needs Render click)")

        # Off: no reviewer call at all, verdicts null.
        _before7 = _s7_calls["reviewer"]
        _j7d = _post_s5_job({"num_clips": 1, "selection_mode": "review",
                             "review_agent": "off"})
        _s7_jobs.append(_j7d)
        _job = _wait_status(_j7d, ("awaiting_selection", "failed"))
        assert _job["status"] == "awaiting_selection", _job
        assert _job["agent_status"] == "off"
        assert all(c["agent"] is None for c in _job["candidates"])
        assert _s7_calls["reviewer"] == _before7
        print("S7 off E2E OK (no reviewer call, verdicts null)")
    finally:
        _urlreq.urlopen = _orig_urlopen7
        os.environ.pop("GEMINI_API_KEY", None)

    # Selection records agent_decision rows + report card moves.
    _card_before7 = client.get("/api/reviewer/report-card").json()
    r = client.post(f"/api/jobs/{_j7b}/select",
                    json={"candidate_ids": ["1"]})
    assert r.status_code == 202, r.text
    _job = _wait_status(_j7b, ("done", "failed"), timeout=180)
    assert _job["status"] == "done", _job.get("error")
    _agent_rows7 = [row for row in _fb7.read_rows()
                    if row.get("type") == "agent_decision"
                    and row.get("job_id") == _j7b]
    assert len(_agent_rows7) == 3, _agent_rows7
    _sel7 = {row["candidate_id"]: row["selected"] for row in _agent_rows7}
    assert _sel7 == {"1": True, "2": False, "3": False}, _sel7
    assert all(row["agent"]["gate"] for row in _agent_rows7)
    _card7 = client.get("/api/reviewer/report-card").json()
    assert _card7["decided"] == _card_before7["decided"] + 2, _card7
    assert _card7["agreed"] == _card_before7["agreed"] + 2, _card7
    assert (_card7["needs_your_eye_total"]
            == _card_before7["needs_your_eye_total"] + 1), _card7
    assert _card7["agreement_rate"] is not None
    print("S7 feedback OK (3 agent_decision rows, report card +2/+2, "
          f"rate {_card7['agreement_rate']})")
finally:
    _urlreq.urlopen = _orig_urlopen7
    os.environ.pop("GEMINI_API_KEY", None)
    os.environ.pop("CLIPPER_PIPELINE_SCRIPT", None)
    for _jid7 in _s7_jobs:
        client.delete(f"/api/jobs/{_jid7}")
print("SERIES 7 CHECKS PASSED")

# ── Render stall hardening (2026-12-11 live failure) ────────────────────────
# FFmpeg froze at frame=299 on the user's Windows laptop for every
# selected candidate. The graph itself renders fine here (H.264 and
# AV1), so the defences are: a stall watchdog, an AV1/VP9 H.264
# intermediate, and a retry ladder that drops suspects one by one.
import io as _io_hard
import contextlib as _ctx_hard

# Watchdog: a fake FFmpeg that prints one progress line then hangs
# must be killed at the stall limit with the frame named.
_hard_dir = tempfile.mkdtemp(prefix="render_hardening_")
_fake_ff = os.path.join(_hard_dir, "fake_ffmpeg.py")
with open(_fake_ff, "w", encoding="utf-8") as _fh:
    _fh.write("import time\n"
              "print('frame=  299 fps=7.9 time=00:00:11.64', flush=True)\n"
              "time.sleep(120)\n")
os.environ["CLIPPER_FFMPEG_STALL_SECONDS"] = "5"
try:
    _t_hard = time.time()
    _code_hard, _out_hard, _stall_hard = _rc8._run_ffmpeg(
        [_sys8.executable, _fake_ff], 37.0)
finally:
    os.environ.pop("CLIPPER_FFMPEG_STALL_SECONDS", None)
assert _stall_hard and "frame 299" in _stall_hard, _stall_hard
assert time.time() - _t_hard < 30
print("ffmpeg stall watchdog OK ->", _stall_hard)

# Retry ladder: first two attempts fail, third (no SFX/progress)
# succeeds — clip still produced, tracking_mode names the fallback.
_hard_src = os.path.join(_hard_dir, "src.mp4")
_sp8.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
          "-i", "testsrc2=size=640x360:rate=30:duration=8",
          "-f", "lavfi", "-i", "sine=frequency=440:duration=8",
          "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt",
          "yuv420p", "-c:a", "aac", "-shortest", _hard_src],
         check=True)
_hard_words = [{"word": w, "start": 0.5 + i * 0.4,
                "end": 0.8 + i * 0.4}
               for i, w in enumerate(
                   "money fire time secret truth growth warning".split())]
_hard_clips = os.path.join(_hard_dir, "clips.json")
_hard_transcript = os.path.join(_hard_dir, "transcript.json")
with open(_hard_clips, "w", encoding="utf-8") as _fh:
    _json8.dump([{"start": 0.0, "end": 6.0, "title": "money fire",
                "score": 0.6}], _fh)
with open(_hard_transcript, "w", encoding="utf-8") as _fh:
    _json8.dump({"words": _hard_words}, _fh)
_orig_render_clip_hard = _rc8.render_clip
_attempts_hard = []


def _flaky_render_clip(*args, **kwargs):
    _attempts_hard.append((kwargs.get("sfx_events") is not None,
                           kwargs.get("progress") is not None,
                           kwargs.get("layout")))
    if len(_attempts_hard) < 3:
        return False
    return _orig_render_clip_hard(*args, **kwargs)


_rc8.render_clip = _flaky_render_clip
try:
    _buf_hard = _io_hard.StringIO()
    with _ctx_hard.redirect_stdout(_buf_hard):
        _info_hard = _rc8.render_all(
            _hard_src, _hard_clips, _hard_transcript,
            os.path.join(_hard_dir, "out_ladder"),
            caption_template="bold", brand_color="#FFFF00",
            punch_in=True, caption_emphasis=True, caption_emoji=True,
            sfx=True, hook_overlay=True, progress_bar=True,
            cta_card=True, layout="split")
finally:
    _rc8.render_clip = _orig_render_clip_hard
assert len(_attempts_hard) == 3, _attempts_hard
assert _attempts_hard[0][0] and _attempts_hard[0][1]  # SFX+progress on
assert not _attempts_hard[2][0] and not _attempts_hard[2][1]
assert len(_info_hard) == 1, _buf_hard.getvalue()
assert "fallback" in _info_hard[0]["tracking_mode"], _info_hard
print("render retry ladder OK ->", _info_hard[0]["tracking_mode"])

# AV1 source: segment pre-transcodes to H.264, then renders.
_enc_hard = _sp8.run(["ffmpeg", "-hide_banner", "-encoders"],
                     capture_output=True, text=True).stdout
if "libsvtav1" in _enc_hard:
    _hard_av1 = os.path.join(_hard_dir, "src_av1.mp4")
    _sp8.run(["ffmpeg", "-y", "-v", "error", "-i", _hard_src,
              "-c:v", "libsvtav1", "-preset", "10", "-crf", "40",
              "-pix_fmt", "yuv420p", "-c:a", "copy", _hard_av1],
             check=True)
    assert _rc8.probe_video_codec(_hard_av1) == "av1"
    _buf_hard = _io_hard.StringIO()
    with _ctx_hard.redirect_stdout(_buf_hard):
        _info_hard = _rc8.render_all(
            _hard_av1, _hard_clips, _hard_transcript,
            os.path.join(_hard_dir, "out_av1"),
            caption_template="bold", brand_color="#FFFF00",
            punch_in=True, caption_emphasis=True, caption_emoji=True,
            sfx=True, hook_overlay=True, progress_bar=True,
            cta_card=True, layout="split")
    assert "transcoding segment" in _buf_hard.getvalue()
    assert len(_info_hard) == 1, _buf_hard.getvalue()
    assert not list(_Path_top(_hard_dir, "out_av1").glob("_source_h264*"))
    print("AV1 intermediate transcode render OK")
else:
    print("AV1 intermediate check skipped (no libsvtav1 encoder)")

# Truncated/gapped intermediate detection + corrupt-AV1 recovery
# (2026-12-11 second live failure: plain AV1 transcode exited 0 with
# a ~12 s hole in the video stream; every render graph froze there).
_trunc_inter = os.path.join(_hard_dir, "inter_truncated.mp4")
_sp8.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
          "-i", "testsrc2=size=640x360:rate=30:duration=3",
          "-f", "lavfi", "-i", "sine=frequency=440:duration=8",
          "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt",
          "yuv420p", "-c:a", "aac", _trunc_inter], check=True)
_ok_t, _info_t, _reason_t = _rc8.validate_intermediate(_trunc_inter, 8.0)
assert not _ok_t and "truncated" in _reason_t, (_info_t, _reason_t)
print("truncated intermediate rejected OK ->", _reason_t)
if "libsvtav1" in _enc_hard:
    _corrupt_av1 = os.path.join(_hard_dir, "src_av1_corrupt.mp4")
    _data_c = bytearray(open(_hard_av1, "rb").read())
    for _i in range(int(len(_data_c) * 0.45), int(len(_data_c) * 0.80)):
        _data_c[_i] = 0
    open(_corrupt_av1, "wb").write(_data_c)
    # Plain (legacy) transcode of the corrupt segment must NOT pass
    # validation — that silent pass was the live bug.
    _plain_inter = os.path.join(_hard_dir, "inter_plain.mp4")
    _sp8.run(["ffmpeg", "-y", "-v", "error", "-ss", "0",
              "-i", _corrupt_av1, "-t", "6", "-map", "0:v:0",
              "-map", "0:a?", "-c:v", "libx264", "-preset", "veryfast",
              "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac",
              _plain_inter], check=False)
    _ok_p, _info_p, _reason_p = _rc8.validate_intermediate(
        _plain_inter, 6.0)
    assert not _ok_p, (_info_p, _reason_p)
    print("gapped/truncated plain transcode rejected OK ->", _reason_p)
    # Full render from the corrupt AV1 source recovers via fps-fill.
    _buf_c = _io_hard.StringIO()
    with _ctx_hard.redirect_stdout(_buf_c):
        _info_c = _rc8.render_all(
            _corrupt_av1, _hard_clips, _hard_transcript,
            os.path.join(_hard_dir, "out_corrupt_av1"),
            caption_template="bold", brand_color="#FFFF00",
            punch_in=True, caption_emphasis=True, caption_emoji=True,
            sfx=True, hook_overlay=True, progress_bar=True,
            cta_card=True, layout="split")
    assert "Intermediate transcode" in _buf_c.getvalue(), _buf_c.getvalue()
    assert len(_info_c) == 1, _buf_c.getvalue()
    print("corrupt AV1 recovery render OK")
else:
    print("corrupt AV1 recovery check skipped (no libsvtav1 encoder)")

# Stall #2 (2026-12-11 night): intermediate validated ok on pts yet
# every graph froze ~4.5 s in, just after the first punch-in
# transition. Defences: clamped/even punch crop maths, full-decode
# validation of the intermediate, deeper retry ladder.
for _w2, _h2 in [(1080, 960), (1080, 1920)]:
    for _ax2 in (0.0, 0.2, 0.5, 0.8, 1.0):
        for _ay2 in (0.0, 0.5, 1.0):
            for _zi2 in range(0, 151):
                _z2 = 1 + _zi2 * 0.001
                _sw2, _sh2, _x2, _y2 = _rc8.zoom_crop_rect(
                    _w2, _h2, _z2, _ax2, _ay2)
                assert _sw2 >= _w2 and _sh2 >= _h2
                assert 0 <= _x2 <= _sw2 - _w2 and _x2 % 2 == 0
                assert 0 <= _y2 <= _sh2 - _h2 and _y2 % 2 == 0
print("punch crop rect extremes OK (even, in-bounds, z=1..1.15)")

_ok_d2, _frames_d2, _secs_d2, _reason_d2 = _rc8.decode_validate(
    _hard_src, 8.0, 30.0)
assert _ok_d2 and _frames_d2 >= 200, (_frames_d2, _secs_d2, _reason_d2)
_ok_d3, _frames_d3, _secs_d3, _reason_d3 = _rc8.decode_validate(
    _trunc_inter, 8.0, 30.0)
assert not _ok_d3 and "short" in _reason_d3, (_frames_d3, _reason_d3)
print("intermediate decode validation OK ->", _reason_d3)

# Ladder: fail until the no-punch-in rung, which must succeed and be
# named in tracking_mode. Attempts: as requested, no emoji,
# no SFX/progress, no punch-in.
_attempts2 = []


def _flaky2(*args, **kwargs):
    _attempts2.append(kwargs.get("punch_keyframes") is not None)
    if len(_attempts2) < 4:
        return False
    return _orig_render_clip_hard(*args, **kwargs)


# Pause-triggered words so punch-in actually has transitions
# (the shared _hard_words produce none).
_words2 = [{"word": "money.", "start": 0.5, "end": 0.9},
           {"word": "fire", "start": 2.2, "end": 2.6},
           {"word": "secret.", "start": 3.0, "end": 3.4},
           {"word": "truth", "start": 4.6, "end": 5.0}]
assert len(_rc8.punch_in_keyframes(_words2, 0, 6)) > 1
_transcript2 = os.path.join(_hard_dir, "transcript2.json")
with open(_transcript2, "w", encoding="utf-8") as _fh:
    _json8.dump({"words": _words2}, _fh)
_rc8.render_clip = _flaky2
try:
    _buf2 = _io_hard.StringIO()
    with _ctx_hard.redirect_stdout(_buf2):
        _info2 = _rc8.render_all(
            _hard_src, _hard_clips, _transcript2,
            os.path.join(_hard_dir, "out_ladder2"),
            caption_template="bold", brand_color="#FFFF00",
            punch_in=True, caption_emphasis=True, caption_emoji=True,
            sfx=True, hook_overlay=True, progress_bar=True,
            cta_card=True, layout="split")
finally:
    _rc8.render_clip = _orig_render_clip_hard
assert _attempts2 == [True, True, True, False], _attempts2
assert len(_info2) == 1, _buf2.getvalue()
assert "without punch-in" in _info2[0]["tracking_mode"], _info2
assert "without punch-in zooms" in _buf2.getvalue()
print("retry ladder no-punch rung OK ->", _info2[0]["tracking_mode"])

print("RENDER HARDENING CHECKS PASSED")


print("SMOKE TEST PASSED")
