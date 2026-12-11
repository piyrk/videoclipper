#!/usr/bin/env python3
"""
broll.py — Series 8 Step 5 b-roll planning + Pexels fetching.

This module is the ONLY place that talks to Pexels. It runs BEFORE a
render (from run_pipeline.py for end-to-end jobs, from the web backend
for review-selection / trim single-clip renders) and produces a plan:
local file paths + clip-relative timings. render_clips.py consumes the
plan and never touches the network.

Concept detection is deterministic and documented: a curated
word → (concept, Pexels search query) table extending the caption
emoji concepts (money, fire, time, growth, learn, speak, brain,
target, rocket, …) with visual staples (city, gym, code, food,
travel, nature, …). A moment triggers at the spoken word's start
time. Caps keep it seasoning: at most 4 moments per clip, at least
6 s between triggers, each shown ~2.5 s.

Fetching: Pexels Videos API search, key ONLY from the PEXELS_API_KEY
environment variable. Downloads are cached under the cache dir
(web/backend/data/broll_cache/ for web jobs) keyed by query + Pexels
video id, with a credits.json provenance manifest (query, Pexels id,
photographer, page URL, licence note). A cache hit needs no network
and no key. No key / API failure never fails a job: the plan simply
carries fewer (or no) moments and the status says why
("not_configured" / "failed" / "ready").

Pexels licence: stock is free for commercial use, no attribution
required — the manifest records provenance anyway.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

PEXELS_SEARCH_URL = "https://api.pexels.com/videos/search"
LICENCE_NOTE = ("Pexels licence: free for commercial use, "
                "no attribution required (provenance recorded anyway)")

BROLL_MAX_MOMENTS = 4
BROLL_MIN_SPACING = 6.0
BROLL_SECONDS = 2.5

# word → (concept, Pexels search query). Extends the Series 8 emoji
# concepts (render_clips.EMPHASIS_EMOJI) into visual ones, plus the
# research staples. Hinglish variants included where natural.
BROLL_CONCEPTS = {
    # money / business
    "money": ("money", "money cash"), "paisa": ("money", "money cash"),
    "paise": ("money", "money cash"), "rupaye": ("money", "money cash"),
    "cash": ("money", "money cash"), "salary": ("money", "money cash"),
    "business": ("success", "success business"),
    "success": ("success", "success business"),
    "growth": ("success", "business growth"),
    "grow": ("success", "business growth"),
    "chart": ("success", "business growth"),
    # places / movement
    "city": ("city", "city street"), "sheher": ("city", "city street"),
    "travel": ("travel", "travel airplane"),
    "trip": ("travel", "travel airplane"),
    "flight": ("travel", "travel airplane"),
    "airplane": ("travel", "travel airplane"),
    "safar": ("travel", "travel airplane"),
    "nature": ("nature", "nature forest"),
    "forest": ("nature", "nature forest"),
    "tree": ("nature", "nature forest"),
    "trees": ("nature", "nature forest"),
    "car": ("car", "driving car"), "driving": ("car", "driving car"),
    # body / food / health
    "gym": ("gym", "gym workout"), "fitness": ("gym", "gym workout"),
    "workout": ("gym", "gym workout"),
    "exercise": ("gym", "gym workout"),
    "food": ("food", "food cooking"), "khana": ("food", "food cooking"),
    "cooking": ("food", "food cooking"),
    "recipe": ("food", "food cooking"),
    "health": ("health", "healthy lifestyle"),
    "doctor": ("health", "doctor hospital"),
    # tech
    "code": ("code", "programming code"),
    "coding": ("code", "programming code"),
    "computer": ("code", "programming code"),
    "programming": ("code", "programming code"),
    "software": ("code", "programming code"),
    "phone": ("phone", "smartphone"),
    "mobile": ("phone", "smartphone"),
    "game": ("gaming", "video gaming"),
    "gaming": ("gaming", "video gaming"),
    # emoji concepts, visualised
    "fire": ("fire", "fire flames"), "aag": ("fire", "fire flames"),
    "time": ("time", "clock time"), "waqt": ("time", "clock time"),
    "hour": ("time", "clock time"), "hours": ("time", "clock time"),
    "minute": ("time", "clock time"), "minutes": ("time", "clock time"),
    "warning": ("warning", "warning sign"),
    "khatra": ("warning", "warning sign"),
    "love": ("love", "love couple"), "pyaar": ("love", "love couple"),
    "idea": ("idea", "light bulb idea"),
    "learn": ("learn", "reading book"),
    "study": ("learn", "reading book"),
    "book": ("learn", "reading book"),
    "padhai": ("learn", "reading book"),
    "reading": ("learn", "reading book"),
    "school": ("learn", "students classroom"),
    "college": ("learn", "students classroom"),
    "student": ("learn", "students classroom"),
    "students": ("learn", "students classroom"),
    "speak": ("speak", "microphone stage"),
    "voice": ("speak", "microphone stage"),
    "talk": ("speak", "microphone stage"),
    "bolo": ("speak", "microphone stage"),
    "microphone": ("speak", "microphone stage"),
    "stage": ("speak", "microphone stage"),
    "brain": ("brain", "human brain"),
    "mind": ("brain", "human brain"),
    "dimaag": ("brain", "human brain"),
    "target": ("target", "target goal"),
    "goal": ("target", "target goal"),
    "rocket": ("rocket", "rocket launch"),
    "launch": ("rocket", "rocket launch"),
    "music": ("music", "music concert"),
    "song": ("music", "music concert"),
}


def _lookup(word: str) -> str:
    return str(word or "").lower().strip(".,!?;:'\"()")


def detect_broll_moments(words: list, clip_start: float, clip_end: float,
                         max_moments: int = BROLL_MAX_MOMENTS,
                         min_spacing: float = BROLL_MIN_SPACING,
                         seconds: float = BROLL_SECONDS) -> list:
    """Deterministic concept moments for one clip, clip-relative times.

    A moment triggers at the spoken concept word's start. Caps: at
    most `max_moments`, triggers at least `min_spacing` apart, each
    shown `seconds` (clamped to the clip end; a trigger with < 0.8 s
    of clip left is skipped rather than flashed)."""
    duration = clip_end - clip_start
    moments = []
    clip_words = sorted(
        (w for w in words
         if w["start"] >= clip_start - 0.1 and w["end"] <= clip_end + 0.1),
        key=lambda w: w["start"])
    for w in clip_words:
        hit = BROLL_CONCEPTS.get(_lookup(w["word"]))
        if not hit:
            continue
        concept, query = hit
        t = round(max(0.0, w["start"] - clip_start), 3)
        if duration - t < 0.8:
            continue
        if moments and t - moments[-1]["start"] < min_spacing:
            continue
        moments.append({
            "concept": concept,
            "query": query,
            "word": _lookup(w["word"]),
            "start": t,
            "duration": round(min(seconds, duration - t), 3),
        })
        if len(moments) >= max_moments:
            break
    return moments


def choose_video_file(video: dict):
    """Best downloadable file of one Pexels video dict, or None.

    Preference: files at least 720p (short side >= 720, so 1280x720
    and 720x1280 both qualify), portrait before landscape (the
    overlay/split crops are vertical-friendly), then the SMALLEST
    such file (bandwidth + render decode). When nothing reaches
    720p, the largest available file is used rather than nothing."""
    files = []
    for f in (video or {}).get("video_files") or []:
        try:
            w, h = int(f["width"]), int(f["height"])
        except (KeyError, TypeError, ValueError):
            continue
        if w > 0 and h > 0 and f.get("link"):
            files.append(f)
    if not files:
        return None

    def key(f):
        w, h = int(f["width"]), int(f["height"])
        qualifies = min(w, h) >= 720
        portrait = h > w
        pixels = w * h
        return (0 if qualifies else 1,
                0 if portrait else 1,
                pixels if qualifies else -pixels)

    return sorted(files, key=key)[0]


# ── Cache + provenance manifest ─────────────────────────────────────────────

def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-") or "broll"


def _manifest_path(cache_dir: Path) -> Path:
    return Path(cache_dir) / "credits.json"


def _load_manifest(cache_dir: Path) -> list:
    try:
        data = json.loads(_manifest_path(cache_dir).read_text(
            encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


class _ManifestLock:
    """Cross-process lock (parallel jobs share one cache): a lock
    directory created atomically, retried briefly. Best-effort — if
    it can't be taken, manifest writes still proceed unlocked rather
    than blocking a job."""

    def __init__(self, cache_dir: Path):
        self.lock_dir = Path(cache_dir) / ".credits.lock"
        self.held = False

    def __enter__(self):
        for _ in range(50):
            try:
                self.lock_dir.mkdir(parents=True)
                self.held = True
                return self
            except FileExistsError:
                time.sleep(0.1)
            except OSError:
                return self
        return self

    def __exit__(self, *exc):
        if self.held:
            try:
                self.lock_dir.rmdir()
            except OSError:
                pass


def _record_credit(cache_dir: Path, entry: dict) -> None:
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    with _ManifestLock(cache_dir):
        entries = _load_manifest(cache_dir)
        entries = [e for e in entries
                   if not (e.get("query") == entry["query"]
                           and e.get("pexels_id") == entry["pexels_id"])]
        entries.append(entry)
        tmp = _manifest_path(cache_dir).with_suffix(".json.tmp")
        tmp.write_text(json.dumps(entries, indent=2), encoding="utf-8")
        tmp.replace(_manifest_path(cache_dir))


def _cached_for_query(cache_dir: Path, query: str):
    """(path, entry) for a previously fetched query, or None. A cache
    hit needs no network and no API key."""
    for entry in _load_manifest(cache_dir):
        if entry.get("query") != query:
            continue
        path = Path(cache_dir) / str(entry.get("file") or "")
        if entry.get("file") and path.exists() and path.stat().st_size > 0:
            return path, entry
    return None


# ── Pexels fetch (injectable for tests; no real key/network in smoke) ──────

def _fetch_json(url: str, headers: dict) -> dict:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _download(url: str, dest: Path) -> None:
    if not str(url).startswith("https://"):
        raise ValueError(f"refusing non-https b-roll download: {url!r}")
    req = urllib.request.Request(
        url, headers={"User-Agent": "UniversalClipper/1.0"})
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(req, timeout=60) as resp, \
            open(tmp, "wb") as f:
        while chunk := resp.read(1024 * 256):
            f.write(chunk)
    if tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        raise ValueError("empty b-roll download")
    tmp.replace(dest)


def _fetch_query(query: str, cache_dir: Path, api_key: str,
                 fetch_json, download) -> Path:
    """Search Pexels for one query, download the chosen file into the
    cache, record provenance, return the local path. Raises on any
    failure — the caller turns that into status="failed"."""
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    url = (PEXELS_SEARCH_URL + "?" + urllib.parse.urlencode(
        {"query": query, "per_page": 5}))
    payload = fetch_json(url, {
        "Authorization": api_key,
        "User-Agent": "UniversalClipper/1.0",
    })
    for video in (payload or {}).get("videos") or []:
        chosen = choose_video_file(video)
        if not chosen:
            continue
        pexels_id = video.get("id")
        ext = Path(urllib.parse.urlparse(chosen["link"]).path).suffix
        if ext.lower() not in (".mp4", ".mov", ".webm"):
            ext = ".mp4"
        filename = f"{_slug(query)}_pexels{pexels_id}{ext.lower()}"
        dest = cache_dir / filename
        if not (dest.exists() and dest.stat().st_size > 0):
            download(chosen["link"], dest)
        user = video.get("user") or {}
        _record_credit(cache_dir, {
            "query": query,
            "pexels_id": pexels_id,
            "photographer": user.get("name"),
            "photographer_url": user.get("url"),
            "page_url": video.get("url"),
            "file": filename,
            "width": chosen.get("width"),
            "height": chosen.get("height"),
            "licence": LICENCE_NOTE,
            "fetched_at": time.time(),
        })
        return dest
    raise ValueError(f"Pexels returned no usable video for {query!r}")


def prepare_broll_plan(clips: list, words: list, cache_dir,
                       api_key: str = None,
                       fetch_json=None, download=None):
    """Build the render plan for a list of scored clips.

    Returns (plan, status, message):
      plan    {"version": 1, "clips": [{"moments": [...with "path"...],
               "split_files": [unique paths in moment order]}, ...]}
              aligned with `clips` by position.
      status  "ready" | "not_configured" | "failed"
      message human-readable note for the UI/log (None when ready
              with footage).

    Never raises for Pexels problems: a missing key or a failed
    fetch leaves those moments out of the plan and the job renders
    without them."""
    cache_dir = Path(cache_dir)
    fetch_json = fetch_json or _fetch_json
    download = download or _download
    if api_key is None:
        api_key = os.environ.get("PEXELS_API_KEY") or None

    per_clip = []
    queries = []
    for clip in clips:
        moments = detect_broll_moments(
            words, float(clip["start"]), float(clip["end"]))
        per_clip.append(moments)
        for m in moments:
            if m["query"] not in queries:
                queries.append(m["query"])

    if not queries:
        plan = {"version": 1,
                "clips": [{"moments": [], "split_files": []}
                          for _ in clips]}
        return plan, "ready", (
            "No visual concept words were found in these clips, so no "
            "b-roll moments were placed.")

    resolved = {}
    failures = []
    missing_key = False
    for query in queries:
        cached = _cached_for_query(cache_dir, query)
        if cached:
            resolved[query] = str(cached[0])
            continue
        if not api_key:
            missing_key = True
            continue
        try:
            resolved[query] = str(_fetch_query(
                query, cache_dir, api_key, fetch_json, download))
            print(f"[B-roll] Fetched {query!r} → {resolved[query]}")
        except Exception as exc:  # API down, bad key, no results, …
            failures.append(f"{query}: {exc}")
            print(f"[B-roll][WARN] Fetch failed for {query!r}: {exc}")

    plan_clips = []
    for moments in per_clip:
        kept = []
        split_files = []
        for m in moments:
            path = resolved.get(m["query"])
            if not path:
                continue
            kept.append({**m, "path": path})
            if path not in split_files:
                split_files.append(path)
        plan_clips.append({"moments": kept, "split_files": split_files})
    plan = {"version": 1, "clips": plan_clips}

    if failures:
        return plan, "failed", (
            "Some b-roll could not be fetched from Pexels ("
            + "; ".join(failures)[:300]
            + "). Clips rendered with whatever footage was available.")
    if missing_key:
        return plan, "not_configured", (
            "B-roll is on but PEXELS_API_KEY is not set on the backend, "
            "so no stock footage was fetched. Get a free key at "
            "pexels.com/api and set it as an environment variable "
            "(never paste it in chat).")
    return plan, "ready", None
