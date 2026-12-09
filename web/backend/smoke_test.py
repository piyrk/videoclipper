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

r = client.delete(f"/api/jobs/{job_id}")
print("DELETE /api/jobs/{id} ->", r.status_code)
assert r.status_code == 204
assert client.get(f"/api/jobs/{job_id}").status_code == 404

print("SMOKE TEST PASSED")
