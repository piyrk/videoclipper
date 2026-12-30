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


def _read(db, name):
    return {key: json.loads(value) for key, value in db.execute(
        "SELECT id, payload FROM records WHERE namespace=?", (name,))}


def _unique_object(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("duplicate key")
    return record


def _legacy(path):
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"),
                         object_pairs_hook=_unique_object)
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        raise ValueError(f"Invalid JSON in {path.name}: {exc}") from exc
    if not isinstance(raw, dict) or not all(isinstance(v, dict) for v in raw.values()):
        raise ValueError(f"Invalid state in {path.name}: expected record objects")
    return raw


def migrate(paths, validate):
    """Existing SQLite collections win. Commit all missing collections together."""
    with closing(_connect(paths[0])) as db, db:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > 1:
            raise RuntimeError("State is newer than this application")
        existing = {row[0] for row in db.execute("SELECT name FROM namespaces")}
        data = {}
        for path in paths:
            name = path.stem
            rows = _read(db, name)
            if name not in existing:
                if version or rows:
                    raise ValueError(f"Missing SQLite marker for {name}. Restore a verified backup.")
                rows = _legacy(path)
            data[name] = rows
        validate(data)
        for path in paths:
            rows = data[path.stem]
            _write(db, path, rows)
            if _read(db, path.stem).keys() != rows.keys():
                raise ValueError(f"Incomplete migration of {path.name}")
        db.execute("PRAGMA user_version=1")


def load(legacy: Path) -> dict:
    with closing(_connect(legacy)) as db, db:
        name = legacy.stem
        if not db.execute("SELECT 1 FROM namespaces WHERE name=?", (name,)).fetchone():
            if db.execute("PRAGMA user_version").fetchone()[0]:
                raise RuntimeError(f"Missing SQLite collection {name}")
            _write(db, legacy, _legacy(legacy))
        return _read(db, name)


def _write(db, legacy: Path, records: dict):
    if not isinstance(records, dict) or not all(isinstance(v, dict) for v in records.values()):
        raise ValueError("State must contain record objects")
    name = legacy.stem
    db.execute("INSERT OR IGNORE INTO namespaces VALUES (?)", (name,))
    old_ids = {r[0] for r in db.execute("SELECT id FROM records WHERE namespace=?", (name,))}
    db.executemany("DELETE FROM records WHERE namespace=? AND id=?",
                   [(name, key) for key in old_ids - records.keys()])
    db.executemany("""INSERT INTO records VALUES (?, ?, ?)
        ON CONFLICT(namespace, id) DO UPDATE SET payload=excluded.payload
        WHERE records.payload != excluded.payload""",
        [(name, k, json.dumps(v)) for k, v in records.items()])


def save_many(collections, events=()):
    """Call with each affected collection's lock held."""
    with closing(_connect(next(iter(collections)))) as db, db:
        for path, rows in collections.items():
            _write(db, path, rows)
        if events:
            db.execute("""CREATE TABLE IF NOT EXISTS publish_events (
                seq INTEGER PRIMARY KEY, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                job_id TEXT, clip_id TEXT, platform TEXT, payload TEXT)""")
            db.executemany("""INSERT INTO publish_events(job_id, clip_id, platform, payload)
                VALUES (?, ?, ?, ?)""",
                [(jid, cid, platform, json.dumps(state)) for jid, cid, platform, state in events])


def save(legacy: Path, records: dict):
    save_many({legacy: records})
