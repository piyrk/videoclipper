"""Transactional, local SQLite state; import legacy JSON once, never silently reset."""
import atexit
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path


def claim_instance(data_dir: Path):
    """Only one API process may own the local scheduler/state directory."""
    handle = (data_dir / ".instance.lock").open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise RuntimeError("Another Clipper process owns this data directory. Run one API worker.") from exc
    atexit.register(handle.close)
    return handle


def _connect(legacy: Path):
    db = sqlite3.connect(legacy.parent / "state.sqlite3", timeout=15)
    try:
        db.execute("PRAGMA busy_timeout=15000")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE IF NOT EXISTS namespaces (name TEXT PRIMARY KEY)")
        db.execute("CREATE TABLE IF NOT EXISTS records (namespace TEXT NOT NULL, id TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(namespace, id))")
    except BaseException:
        db.close()
        raise
    return db


def load(legacy: Path) -> dict:
    with closing(_connect(legacy)) as db, db:
        name = legacy.stem
        if db.execute("SELECT name FROM namespaces WHERE name=?", (name,)).fetchone() is None:
            # Keep legacy input unchanged as a backup. Corrupt data is a hard
            # error, never an empty store that a subsequent write overwrites.
            raw = json.loads(legacy.read_text(encoding="utf-8")) if legacy.exists() else {}
            if not isinstance(raw, dict) or not all(isinstance(v, dict) for v in raw.values()):
                raise ValueError(f"Invalid state in {legacy.name}: expected record objects")
            db.execute("INSERT INTO namespaces VALUES (?)", (name,))
            db.executemany("INSERT INTO records VALUES (?, ?, ?)",
                           [(name, k, json.dumps(v)) for k, v in raw.items()])
        return {key: json.loads(value) for key, value in db.execute(
            "SELECT id, payload FROM records WHERE namespace=?", (name,))}


def save(legacy: Path, records: dict):
    if not isinstance(records, dict) or not all(isinstance(v, dict) for v in records.values()):
        raise ValueError("State must contain record objects")
    name = legacy.stem
    with closing(_connect(legacy)) as db, db:
        db.execute("INSERT OR IGNORE INTO namespaces VALUES (?)", (name,))
        old_ids = {r[0] for r in db.execute("SELECT id FROM records WHERE namespace=?", (name,))}
        db.executemany("DELETE FROM records WHERE namespace=? AND id=?",
                       [(name, key) for key in old_ids - records.keys()])
        db.executemany("""INSERT INTO records VALUES (?, ?, ?)
            ON CONFLICT(namespace, id) DO UPDATE SET payload=excluded.payload
            WHERE records.payload != excluded.payload""",
            [(name, k, json.dumps(v)) for k, v in records.items()])
