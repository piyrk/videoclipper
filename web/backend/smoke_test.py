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

print("SMOKE TEST PASSED")
