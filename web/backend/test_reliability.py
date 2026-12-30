"""Offline regression checks for security, persistence and concurrency."""
import json
import os
import sqlite3
import subprocess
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
os.environ.pop("CLIPPER_PUBLIC_ORIGIN", None)
os.environ.pop("CLIPPER_SECURE_COOKIE", None)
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

    def test_all_collections_migrate_or_none_do(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / (name + ".json") for name in
                     ("jobs", "clients", "monitors", "live_sessions")]
            job = fixture("old")
            job["clips"][0]["publish"] = {"youtube": {"status": "failed"}}
            original = json.dumps({"old": job})
            paths[0].write_text(original)
            for path in paths:
                path.write_text('{"bad":{}}')
                with self.assertRaises(ValueError):
                    state_store.migrate(paths, backend._validate_state)
                with sqlite3.connect(Path(tmp) / "state.sqlite3") as db:
                    self.assertEqual(db.execute("SELECT * FROM namespaces").fetchall(), [])
                path.write_text(original if path == paths[0] else "{}")
            real_write = state_store._write
            def interrupted(db, path, rows):
                real_write(db, path, rows)
                if path == paths[2]:
                    raise sqlite3.OperationalError("interrupted")
            with patch.object(state_store, "_write", side_effect=interrupted):
                with self.assertRaises(sqlite3.OperationalError):
                    state_store.migrate(paths, backend._validate_state)
            with sqlite3.connect(Path(tmp) / "state.sqlite3") as db:
                self.assertEqual(db.execute("SELECT * FROM namespaces").fetchall(), [])
            state_store.migrate(paths, backend._validate_state)
            self.assertEqual(paths[0].read_text(), original)
            stored = state_store.load(paths[0])
            st = stored["old"]["clips"][0]["publish"]["youtube"]
            self.assertTrue(st["retry_confirmation_required"] and st["attempt_id"])
            paths[0].write_text("{}")
            state_store.migrate(paths, backend._validate_state)
            self.assertEqual(state_store.load(paths[0]), stored)

    def test_partial_migration_preserves_sqlite_and_upgrades_safe_urls(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / (name + ".json") for name in
                     ("jobs", "clients", "monitors", "live_sessions")]
            job = fixture("old")
            job.update(status="queued", source_type="youtube", source="http://youtu.be/abcdefghijk")
            state_store.save(paths[0], {"old": job})
            paths[0].write_text("{}")
            paths[1].write_text('{"client":{"id":"client","name":"Name","created_at":1}}')
            state_store.migrate(paths, backend._validate_state)
            self.assertEqual(state_store.load(paths[0])["old"]["source"],
                             "https://www.youtube.com/watch?v=abcdefghijk")
            self.assertIn("client", state_store.load(paths[1]))
            with self.assertRaises(ValueError):
                backend._legacy_youtube("http://example.test/abcdefghijk")

    def test_restart_recovery_and_origin_with_real_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for file in backend_dir.glob("*.py"):
                shutil.copy2(file, directory)
            data = directory / "data"
            data.mkdir()
            job = fixture("old")
            job["clips"][0]["publish"] = {"youtube": {"status": "publishing"}}
            (data / "jobs.json").write_text(json.dumps({"old": job}))
            live = {"id": "live", "status": "recording", "window_minutes": 5,
                    "num_clips_per_window": 1, "created_at": time.time()}
            (data / "live_sessions.json").write_text(json.dumps({"live": live}))
            script = """
import app
from fastapi.testclient import TestClient
assert not app._sessions
assert app._get_live_session("live")["status"] == "failed"
state = app._get_job("old")["clips"][0]["publish"]["youtube"]
assert state["status"] == "failed" and state["retry_confirmation_required"]
with TestClient(app.app, base_url="https://api.example.test") as client:
    headers = {"Origin":"https://ui.example.test","Access-Control-Request-Method":"POST",
               "Access-Control-Request-Headers":"content-type"}
    assert client.options("/api/auth/login", headers=headers).status_code == 200
    assert client.post("/api/auth/login", headers=headers, json={"password":"tést-pass"}).status_code == 200
    assert client.get("/api/jobs").status_code == 200
    headers["Origin"] = "https://other.example.test"
    assert client.options("/api/auth/login", headers=headers).status_code == 400
    assert client.post("/api/auth/logout", headers=headers).status_code == 403
"""
            env = dict(os.environ, CLIPPER_ADMIN_PASSWORD="tést-pass",
                       CLIPPER_PUBLIC_ORIGIN="https://ui.example.test", CLIPPER_SECURE_COOKIE="1")
            for _ in range(2):
                subprocess.run([sys.executable, "-c", script], cwd=directory,
                               env=env, timeout=20, check=True)

    def test_unknown_outcome_is_protected_and_reconcilable(self):
        jid = "uncertain"
        job = fixture(jid)
        out = backend.OUTPUTS_DIR / jid
        out.mkdir(exist_ok=True)
        (out / "clip.mp4").write_bytes(b"fixture")
        url = f"/api/jobs/{jid}/clips/1/publish"
        for code, output in [(1, "Title https://youtube.com/shorts/abcdefghijk"),
                             (0, "connection lost"), (0, '{"status":"unknown"}')]:
            job["clips"][0]["publish"] = {"youtube": {"status": "publishing", "attempt_id": "a"}}
            self.store(job)
            self.assertEqual(self.client.delete(f"/api/jobs/{jid}").status_code, 409)
            with patch.object(backend, "_run_registered",
                              return_value=subprocess.CompletedProcess([], code, output, "")):
                backend._run_publish(jid, "1", "youtube", "a")
            st = backend._get_job(jid)["clips"][0]["publish"]["youtube"]
            self.assertEqual(st["status"], "failed")
            self.assertTrue(st["retry_confirmation_required"])
            self.assertEqual(self.client.post(url, json={"platform": "youtube"}).status_code, 409)
            self.assertEqual(self.client.post(f"/api/jobs/{jid}/clips/reject-delete-all").json()["deleted"], 0)
            self.assertEqual(self.client.delete(f"/api/jobs/{jid}").status_code, 409)
        with patch.object(backend, "_run_publish") as worker:
            result = self.client.post(url, json={"platform": "youtube",
                "existing_provider_id": "abcdefghijk", "attempt_id": "a"})
            self.assertEqual(result.json()["clips"][0]["publish"]["youtube"]["status"], "published")
            self.assertEqual(self.client.post(url, json={"platform": "youtube"}).status_code, 202)
            worker.assert_not_called()
        self.assertEqual(self.client.post(f"/api/jobs/{jid}/clips/1/trim",
            json={"start_delta": 1, "end_delta": 0}).status_code, 409)
        self.assertEqual(self.client.delete(f"/api/jobs/{jid}").status_code, 204)
        with sqlite3.connect(backend.DATA_DIR / "state.sqlite3") as db:
            rows = db.execute("SELECT payload FROM publish_events WHERE job_id=?", (jid,))
            self.assertTrue(any(json.loads(r[0]).get("provider_id") == "abcdefghijk" for r in rows))

    def test_thumbnail_update_preserves_reservation(self):
        job = fixture("thumb")
        self.store(job)
        def during_render(*args, **kwargs):
            backend._update_clip("thumb", "1", publish={"youtube": {"status": "publishing"}})
            return "thumb.jpg"
        with patch.object(backend, "_make_thumbnail", side_effect=during_render):
            backend._generate_thumbnails("thumb")
        clip = backend._get_job("thumb")["clips"][0]
        self.assertEqual(clip["thumbnail_file"], "thumb.jpg")
        self.assertEqual(clip["publish"]["youtube"]["status"], "publishing")

    def test_monitor_pending_claim(self):
        vid = "abcdefghijk"
        monitor = {"id": "mon", "channel_input": "@channel",
                   "pending_videos": [{"video_id": vid, "url": "https://youtu.be/" + vid}]}
        backend._save_monitors({"mon": monitor})
        try:
            with patch.object(backend._job_queue, "put") as put:
                with ThreadPoolExecutor(4) as pool:
                    responses = list(pool.map(lambda _: self.client.post(
                        f"/api/monitors/mon/clip-pending/{vid}").status_code, range(4)))
                self.assertEqual(sorted(responses), [202, 404, 404, 404])
                self.assertEqual(len(backend._load_jobs()), 1)
                self.assertEqual(backend._get_monitor("mon")["seen_video_ids"], [vid])
                put.assert_called_once()
        finally:
            backend._save_monitors({})

    def test_dispatcher_recovers_from_store_error(self):
        import threading
        ran = threading.Event()
        self.store(fixture("retry"))
        original = backend._get_job
        failed = False
        def lookup(jid):
            nonlocal failed
            if jid == "retry" and not failed:
                failed = True
                raise sqlite3.OperationalError("database locked")
            return original(jid)
        with patch.object(backend, "_get_job", side_effect=lookup), patch.object(backend.traceback, "print_exc"):
            backend._schedule_render("retry", lambda jid: ran.set())
            self.assertTrue(ran.wait(4))
        self.assertTrue(failed and backend._dispatcher.is_alive())

    def test_cleanup_preserves_shared_and_renamed_files(self):
        path = backend.UPLOADS_DIR / "aaaabbbbcccc_shared.mp4"
        path.write_bytes(b"fixture")
        os.utime(path, (1, 1))
        for jid in ("aaaabbbbcccc", "other"):
            job = fixture(jid)
            job["source_path"] = str(path)
            self.store(job)
        self.assertEqual(self.client.delete("/api/jobs/aaaabbbbcccc?delete_source=true").status_code, 204)
        self.assertTrue(path.exists())
        self.assertEqual(self.client.post("/api/storage/prune").json()["deleted"], 0)
        self.assertTrue(path.exists())
        path.unlink()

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
