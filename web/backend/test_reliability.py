"""Offline regression checks for security, persistence and concurrency."""
import os
import shutil
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

# Reuse the smoke-suite isolation approach: no user's state or tokens.
sandbox = tempfile.TemporaryDirectory(prefix="clipper_reliability_")
root = Path(sandbox.name)
backend_dir = root / "web" / "backend"
backend_dir.mkdir(parents=True)
for name in ("app.py", "feedback.py", "llm.py", "reviewer.py", "state_store.py"):
    shutil.copy2(Path(__file__).parent / name, backend_dir)
import sys
sys.path.insert(0, str(backend_dir))
os.environ["CLIPPER_MIN_FREE_BYTES"] = "0"
os.environ.pop("CLIPPER_ADMIN_PASSWORD", None)
os.environ.pop("CLIPPER_REQUIRE_AUTH", None)
os.environ.pop("CLIPPER_TEST_MODE", None)
import app as backend
import state_store


def fixture(job_id):
    return {"id": job_id, "source_type": "upload", "source": "x.mp4",
            "status": "done", "created_at": time.time(),
            "options": {"num_clips": 1}, "clips": [
                {"clip_id": "1", "filename": "clip.mp4", "title": "Clip",
                 "score": .5, "duration": 5, "size_mb": .1,
                 "approval": {"status": "approved"}}]}


class ReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(backend.app, client=("127.0.0.1", 12345),
                                 base_url="http://localhost")
        with backend._store_lock:
            backend._save_jobs({})

    def tearDown(self):
        self.client.close()

    def store(self, job):
        with backend._store_lock:
            jobs = backend._load_jobs()
            jobs[job["id"]] = job
            backend._save_jobs(jobs)

    def test_url_and_file_guards(self):
        for url in ("http://localhost/x", "https://youtube.com.evil.test/watch?v=abcdefghijk",
                    "https://www.youtube.com/redirect?q=http://localhost", "https://youtube.com@evil.test/",
                    "https://www.youtube.com:123/watch?v=abcdefghijk"):
            self.assertEqual(self.client.post("/api/jobs", json={"source_type": "youtube", "url": url}).status_code, 422)
        self.assertEqual(self.client.post("/api/live-sessions", json={"source_file": __file__}).status_code, 422)
        self.assertEqual(self.client.post("/api/monitors", json={"channel_input": "https://evil.test/youtube.com"}).status_code, 422)
        self.assertEqual(backend._validated_youtube_url("https://youtu.be/abcdefghijk?t=10"),
                         "https://www.youtube.com/watch?v=abcdefghijk")

    def test_remote_access_requires_password_and_cross_origin_writes_blocked(self):
        with TestClient(backend.app) as remote:
            self.assertEqual(remote.get("/api/jobs").status_code, 403)
        self.assertEqual(self.client.get("/api/jobs").status_code, 200)
        self.assertEqual(self.client.post("/api/storage/prune", headers={"Origin": "https://evil.test"}).status_code, 403)
        with patch.dict(os.environ, {"CLIPPER_ADMIN_PASSWORD": "test-only-password"}):
            self.assertEqual(self.client.get("/api/jobs").status_code, 401)
            self.assertEqual(self.client.post("/api/auth/login", json={"password": "test-only-password"}).status_code, 200)
            self.assertEqual(self.client.get("/api/jobs").status_code, 200)

    def test_migration_does_not_overwrite_legacy_or_corruption(self):
        with tempfile.TemporaryDirectory() as directory:
            legacy = Path(directory) / "jobs.json"
            legacy.write_text('{"a":{"status":"queued"}}')
            self.assertEqual(state_store.load(legacy), {"a": {"status": "queued"}})
            state_store.save(legacy, {"b": {"status": "done"}})
            self.assertEqual(state_store.load(legacy), {"b": {"status": "done"}})
            self.assertIn('"a"', legacy.read_text())
            bad = Path(directory) / "monitors.json"
            bad.write_text("{bad")
            with self.assertRaises(ValueError):
                state_store.load(bad)
            self.assertEqual(bad.read_text(), "{bad")

    def test_single_instance_guard(self):
        with self.assertRaises(RuntimeError):
            state_store.claim_instance(backend.DATA_DIR)

    def test_publish_is_atomic_and_idempotent(self):
        jid = "publish-atomic"
        self.store(fixture(jid))
        url = f"/api/jobs/{jid}/clips/1/publish"
        with patch.object(backend, "_publish_setup", return_value=(True, "")), patch.object(backend, "_run_publish") as worker:
            def post(_):
                return self.client.post(url, json={"platform": "youtube"}).status_code
            with ThreadPoolExecutor(max_workers=8) as pool:
                self.assertEqual(list(pool.map(post, range(8))), [202] * 8)
            deadline = time.time() + 2
            while not worker.called and time.time() < deadline:
                time.sleep(.01)
            self.assertEqual(worker.call_count, 1)
            attempt = worker.call_args.args[-1]
            backend._update_clip_publish(jid, "1", "youtube", {
                "status": "failed", "retry_confirmation_required": True}, attempt)
            self.assertEqual(post(0), 409)
            for token in (None, "stale"):
                self.assertEqual(self.client.post(url, json={"platform": "youtube",
                    "confirm_retry_unknown": True, "attempt_id": token}).status_code, 409)
            self.assertEqual(self.client.post(url, json={"platform": "youtube",
                "confirm_retry_unknown": True, "attempt_id": attempt}).status_code, 202)
            current = backend._get_job(jid)["clips"][0]["publish"]["youtube"]["attempt_id"]
            self.assertNotEqual(current, attempt)
            self.assertIsNone(backend._update_clip_publish(jid, "1", "youtube", {"status": "failed"}, attempt))
            backend._update_clip_publish(jid, "1", "youtube", backend._receipt("youtube", "abcdefghijk"), current)
            self.assertEqual(post(0), 202)
            self.assertEqual(worker.call_count, 2)

    def test_storage_cleanup_only_old_unreferenced_uploads(self):
        old = time.time() - 45 * 86400
        retained = backend.UPLOADS_DIR / "111111111111_keep.mp4"
        orphan = backend.UPLOADS_DIR / "222222222222_old.mp4"
        fresh = backend.UPLOADS_DIR / "333333333333_new.mp4"
        for path in (retained, orphan, fresh):
            path.write_bytes(b"media")
        for path in (retained, orphan):
            os.utime(path, (old, old))
        job = fixture("111111111111")
        job["source_path"] = str(retained)
        self.store(job)
        self.assertEqual(self.client.get("/api/storage").json()["eligible_files"], 1)
        self.assertEqual(self.client.post("/api/storage/prune").json()["deleted"], 1)
        self.assertFalse(orphan.exists())
        self.assertTrue(retained.exists() and fresh.exists())
        self.assertEqual(self.client.delete("/api/jobs/111111111111?delete_source=true").status_code, 204)
        self.assertFalse(retained.exists())
        fresh.unlink()

    def test_scheduler_bounds_waiting_threads(self):
        import threading
        gate = threading.Event()
        entered = threading.Event()
        def task(job_id):
            entered.set()
            gate.wait(5)
        backend._set_pool_limit(1)
        try:
            for n in range(10):
                jid = f"queue-{n}"
                self.store(fixture(jid))
                backend._schedule_render(jid, task)
            self.assertTrue(entered.wait(2))
            time.sleep(.2)
            self.assertEqual(backend._pool_active, 1)
            self.assertEqual(backend._job_queue.qsize(), 9)
        finally:
            gate.set()
            deadline = time.time() + 5
            while (backend._pool_active or backend._job_queue.qsize()) and time.time() < deadline:
                time.sleep(.02)


if __name__ == "__main__":
    unittest.main(verbosity=2)
