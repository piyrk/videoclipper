#!/usr/bin/env python3
"""
feedback.py — Series 6 feedback dataset: the training data a future
learned ranker will learn from.

One append-only JSONL store (data/feedback.jsonl), one JSON object per
line. Five event types:

  review_decision  one row PER CANDIDATE when a review-mode user picks
                   (selected true/false) — the human labels.
  auto_outcome     one row per clip an auto-mode run rendered
                   (selected=true, label_source="auto") — what the
                   machine chose when nobody reviewed.
  publish          a clip reached "published" on a platform.
  performance      a stats refresh stored views/likes/comments for a
                   clip — the outcome labels.
  agent_decision   Series 7: one row PER CANDIDATE that carried a
                   reviewer-agent verdict, written when the human
                   makes their final selection — the agent's verdict
                   ("agent") next to what the human actually did
                   ("selected"), so agreement can be measured.

Every candidate/clip row carries the same feature snapshot shape and
the same join key: clip_key = sha1(f"{job_id}|{start:.2f}|{end:.2f}")
[:12]. Publish/performance rows include the clip_key whenever the
clip's range is known, so outcomes join back to the features that
produced them. (Documented in web/README.md.)

Robustness rules: appends happen under a lock with flush + fsync, so a
crash can tear at most the final line; reads skip unparseable lines, so
a torn tail never breaks the store. Every public function is safe to
call from any thread and NEVER raises into a job flow — callers also
wrap, belt and braces.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

FEEDBACK_FILE = Path(__file__).resolve().parent / "data" / "feedback.jsonl"

_lock = threading.Lock()

EVENT_TYPES = ("review_decision", "auto_outcome", "publish",
               "performance", "agent_decision")


def clip_key(job_id: str, start, end) -> str | None:
    """The one stable join key for a candidate/clip range of a job.
    None when the range is unknown (older records without start/end)."""
    if start is None or end is None:
        return None
    try:
        raw = f"{job_id}|{float(start):.2f}|{float(end):.2f}"
    except (TypeError, ValueError):
        return None
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def append_rows(rows: list[dict]) -> int:
    """Append rows (dicts) to the store; returns how many were written.

    Each row gets a "ts" if it doesn't carry one. Never raises.
    """
    if not rows:
        return 0
    lines = []
    for row in rows:
        try:
            row = dict(row)
            row.setdefault("ts", time.time())
            lines.append(json.dumps(row, ensure_ascii=False))
        except (TypeError, ValueError):
            continue
    if not lines:
        return 0
    try:
        with _lock:
            FEEDBACK_FILE.parent.mkdir(parents=True, exist_ok=True)
            with open(FEEDBACK_FILE, "a", encoding="utf-8") as fh:
                for line in lines:
                    fh.write(line + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        return len(lines)
    except OSError:
        return 0


def append_row(row: dict) -> bool:
    return append_rows([row]) == 1


def read_rows() -> list[dict]:
    """All parseable rows, oldest first. A torn last line (crash
    mid-append) is skipped, never fatal."""
    try:
        text = FEEDBACK_FILE.read_text(encoding="utf-8")
    except OSError:
        return []
    rows = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue  # torn tail — skip it, keep everything before it
        if isinstance(row, dict):
            rows.append(row)
    return rows


def summary() -> dict:
    """Counts for the UI + API: total rows, per-type counts, the
    review split, and how many distinct clips have any performance
    (outcome) row — the labelled end of the dataset."""
    rows = read_rows()
    by_type = {t: 0 for t in EVENT_TYPES}
    selected = rejected = 0
    labelled: set[str] = set()
    for row in rows:
        rtype = row.get("type")
        if rtype in by_type:
            by_type[rtype] += 1
        if rtype == "review_decision":
            if row.get("selected"):
                selected += 1
            else:
                rejected += 1
        elif rtype == "performance" and row.get("clip_key"):
            labelled.add(row["clip_key"])
    return {
        "total_rows": len(rows),
        "by_type": by_type,
        "review_decisions": {"selected": selected, "rejected": rejected},
        "labelled_clips": len(labelled),
    }
