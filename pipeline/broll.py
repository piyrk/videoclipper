#!/usr/bin/env python3
"""
broll.py — Series 8 Step 5 b-roll planning + stock fetching.

This module is the ONLY place that talks to the stock providers
(Pexels, then Pixabay, then Coverr) or the local b-roll folder. It
runs BEFORE a
render (from run_pipeline.py for end-to-end jobs, from the web backend
for review-selection / trim single-clip renders) and produces a plan:
local file paths + clip-relative timings. render_clips.py consumes the
plan and never touches the network.

Concept detection is deterministic and documented: a curated
word → (concept, stock search query) table extending the caption
emoji concepts (money, fire, time, growth, learn, speak, brain,
target, rocket, …) with visual staples (city, gym, code, food,
travel, nature, …). A moment triggers at the spoken word's start
time. Caps keep it seasoning: at most 4 moments per clip, at least
6 s between triggers, each shown ~2.5 s.

Resolution order per query: (1) the user's LOCAL folder
(web/backend/data/broll_local/<concept>/, e.g. broll_local/money/
*.mp4 — no key, no network, and it wins over every API provider so
hand-picked footage is always used), (2) the download cache, (3) an
API provider: PEXELS_API_KEY first, then PIXABAY_API_KEY, then
COVERR_API_KEY (Pexels paused new API-key issuance in Dec 2026 and
Pixabay can rate-limit by IP, hence the fallbacks); keys come ONLY
from those environment variables. Downloads are cached under the cache dir
(web/backend/data/broll_cache/ for web jobs) keyed by query +
provider + video id, with a credits.json provenance manifest
(provider, query, provider id, photographer, page URL, licence note).
A cache hit needs no network and no key, whichever provider fetched
it originally. No key / API failure never fails a job: the plan
simply carries fewer (or no) moments and the status says why
("not_configured" / "failed" / "ready").

Providers' stock is free for commercial use (check Coverr's current
API terms for any attribution requirement) — the manifest records
provenance anyway. Local files are the user's own responsibility.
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
PIXABAY_SEARCH_URL = "https://pixabay.com/api/videos/"
COVERR_SEARCH_URL = "https://api.coverr.co/videos"
LICENCE_NOTE = ("Pexels licence: free for commercial use, "
                "no attribution required (provenance recorded anyway)")
PIXABAY_LICENCE_NOTE = ("Pixabay Content Licence: free for commercial "
                        "use, no attribution required (provenance "
                        "recorded anyway)")
COVERR_LICENCE_NOTE = ("Coverr licence: free for commercial use "
                       "(provenance recorded; check current Coverr "
                       "API terms for attribution)")
LOCAL_LICENCE_NOTE = ("User-supplied local file (rights are the "
                      "user's responsibility)")
# Shown when no route (local files / any key) covers a query.
# Pexels paused key issuance (hit 2026-12-11); Pixabay rate-limits
# by IP — hence Coverr + the zero-API local folder.
NOT_CONFIGURED_MESSAGE = (
    "B-roll is on but no stock route is configured, so some footage "
    "was not fetched. Easiest: drop mp4 files into "
    "web/backend/data/broll_local/<concept>/ (e.g. broll_local/money/) "
    "— no key needed. Or set a free PIXABAY_API_KEY "
    "(pixabay.com/api/docs) or COVERR_API_KEY (coverr.co/developers) "
    "on the backend; an existing PEXELS_API_KEY also works (Pexels "
    "has paused new key issuance). Never paste keys in chat.")

BROLL_MAX_MOMENTS = 4
BROLL_MIN_SPACING = 6.0
BROLL_SECONDS = 2.5

# word → (concept, stock search query). Extends the Series 8 emoji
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


# Every concept slug, for the local-folder layout docs/UI.
BROLL_CONCEPT_SLUGS = sorted({c for c, _q in BROLL_CONCEPTS.values()})
LOCAL_VIDEO_SUFFIXES = (".mp4", ".mov", ".webm")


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


def choose_pixabay_video_file(hit: dict):
    """Best downloadable file of one Pixabay hit, or None.

    Pixabay nests renditions as videos {large/medium/small/tiny:
    {url, width, height, size}}; normalise to the Pexels shape
    ({"link", "width", "height"}) and reuse choose_video_file so the
    rule is identical across providers: smallest >=720p (short side),
    portrait preferred, else largest available."""
    renditions = []
    for f in ((hit or {}).get("videos") or {}).values():
        if isinstance(f, dict) and f.get("url"):
            renditions.append({"link": f["url"],
                               "width": f.get("width"),
                               "height": f.get("height")})
    return choose_video_file({"video_files": renditions})


def _coverr_items(payload) -> list:
    """Result list out of a Coverr search payload, tolerating the
    wrapper shapes ({hits|videos|data|results: [...]}, or a bare
    list) — Coverr's docs are not publicly indexed with a schema,
    so the parser is defensive and stub-verified."""
    if isinstance(payload, list):
        return [i for i in payload if isinstance(i, dict)]
    if isinstance(payload, dict):
        for key in ("hits", "videos", "data", "results", "items"):
            val = payload.get(key)
            if isinstance(val, list):
                return [i for i in val if isinstance(i, dict)]
            if isinstance(val, dict):  # e.g. data: {videos: [...]}
                inner = _coverr_items(val)
                if inner:
                    return inner
    return []


def choose_coverr_video_file(item: dict):
    """Best downloadable file of one Coverr item, or None.

    Candidate URLs hide in urls {mp4, mp4_download, preview, …} or
    direct fields (download_url / video_url / url / src). Only
    video-file URLs qualify (mp4/mov/webm, or an mp4/download key);
    with width/height present the shared choose_video_file rule
    applies, otherwise an mp4_download/mp4 URL wins."""
    item = item or {}
    width = item.get("width")
    height = item.get("height")
    candidates = []  # (preference, url)
    urls = item.get("urls")
    if isinstance(urls, dict):
        for key, val in urls.items():
            if isinstance(val, str) and val.startswith("https://"):
                k = str(key).lower()
                if "mp4_download" in k or k == "download":
                    candidates.append((0, val))
                elif "mp4" in k:
                    candidates.append((1, val))
                elif Path(urllib.parse.urlparse(val).path).suffix.lower() \
                        in LOCAL_VIDEO_SUFFIXES:
                    candidates.append((2, val))
    for field in ("download_url", "video_url", "mp4_url", "src", "url"):
        val = item.get(field)
        if isinstance(val, str) and val.startswith("https://") and \
                Path(urllib.parse.urlparse(val).path).suffix.lower() \
                in LOCAL_VIDEO_SUFFIXES:
            candidates.append((1, val))
    if not candidates:
        return None
    if width and height:
        chosen = choose_video_file({"video_files": [
            {"link": url, "width": width, "height": height}
            for _pref, url in candidates]})
        if chosen:
            return chosen
    candidates.sort()
    return {"link": candidates[0][1], "width": width, "height": height}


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
        def _same(e):
            # Legacy entries predate the provider field: they are
            # Pexels, keyed by pexels_id.
            return (e.get("query") == entry["query"]
                    and (e.get("provider") or "pexels")
                    == entry.get("provider", "pexels")
                    and (e.get("provider_id", e.get("pexels_id"))
                         == entry.get("provider_id",
                                      entry.get("pexels_id"))))
        entries = [e for e in entries if not _same(e)]
        entries.append(entry)
        tmp = _manifest_path(cache_dir).with_suffix(".json.tmp")
        tmp.write_text(json.dumps(entries, indent=2), encoding="utf-8")
        tmp.replace(_manifest_path(cache_dir))


def _cached_for_query(cache_dir: Path, query: str):
    """(path, entry) for a previously fetched query, or None. A cache
    hit needs no network and no API key."""
    available = []
    for entry in _load_manifest(cache_dir):
        if entry.get("query") != query:
            continue
        path = Path(cache_dir) / str(entry.get("file") or "")
        if entry.get("file") and path.exists() and path.stat().st_size > 0:
            available.append((path, entry))
    if len(available) < 2:
        return available[0] if available else None
    # Persist the cursor across separate pipeline subprocesses.
    cursor = Path(cache_dir) / (".rotation-" + _slug(query))
    with _ManifestLock(cache_dir):
        try:
            index = int(cursor.read_text()) % len(available) if cursor.exists() else 0
            cursor.write_text(str(index + 1))
        except (ValueError, OSError):
            index = time.time_ns() % len(available)
    return available[index]


# ── Provider fetch (injectable for tests; no real key/network in smoke) ──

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


def select_provider(pexels_key: str = None, pixabay_key: str = None,
                    coverr_key: str = None):
    """(provider, key): Pexels > Pixabay > Coverr, else (None, None).
    Pure function of the keys so precedence is unit-testable without
    touching the environment. (Local files outrank all of these and
    are resolved before provider selection is even consulted.)"""
    if pexels_key:
        return "pexels", pexels_key
    if pixabay_key:
        return "pixabay", pixabay_key
    if coverr_key:
        return "coverr", coverr_key
    return None, None


def _fetch_query(query: str, cache_dir: Path, api_key: str,
                 fetch_json, download, provider: str = "pexels") -> Path:
    """Search the selected provider for one query, download the
    chosen file into the cache, record provenance, return the local
    path. Raises on any failure — the caller turns that into
    status="failed". Provider differences stop here: everything
    above this function sees only local paths."""
    if provider == "pixabay":
        return _fetch_query_pixabay(query, cache_dir, api_key,
                                    fetch_json, download)
    if provider == "coverr":
        return _fetch_query_coverr(query, cache_dir, api_key,
                                   fetch_json, download)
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
            "provider": "pexels",
            "query": query,
            "provider_id": pexels_id,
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


def _fetch_query_pixabay(query: str, cache_dir: Path, api_key: str,
                         fetch_json, download) -> Path:
    """Pixabay twin of the Pexels fetch above: GET
    pixabay.com/api/videos/?key=…&q=…&per_page=5, hits[] each with
    videos {large/medium/small/tiny}, user, pageURL, id. Same
    file-choice rule, same cache + manifest shape (provider recorded,
    filename carries the provider so ids can never collide with
    Pexels cache entries)."""
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    url = (PIXABAY_SEARCH_URL + "?" + urllib.parse.urlencode(
        {"key": api_key, "q": query, "per_page": 5}))
    payload = fetch_json(url, {"User-Agent": "UniversalClipper/1.0"})
    for hit in (payload or {}).get("hits") or []:
        chosen = choose_pixabay_video_file(hit)
        if not chosen:
            continue
        pixabay_id = hit.get("id")
        ext = Path(urllib.parse.urlparse(chosen["link"]).path).suffix
        if ext.lower() not in (".mp4", ".mov", ".webm"):
            ext = ".mp4"
        filename = f"{_slug(query)}_pixabay{pixabay_id}{ext.lower()}"
        dest = cache_dir / filename
        if not (dest.exists() and dest.stat().st_size > 0):
            download(chosen["link"], dest)
        _record_credit(cache_dir, {
            "provider": "pixabay",
            "query": query,
            "provider_id": pixabay_id,
            "pixabay_id": pixabay_id,
            "photographer": hit.get("user"),
            "photographer_url": None,
            "page_url": hit.get("pageURL"),
            "file": filename,
            "width": chosen.get("width"),
            "height": chosen.get("height"),
            "licence": PIXABAY_LICENCE_NOTE,
            "fetched_at": time.time(),
        })
        return dest
    raise ValueError(f"Pixabay returned no usable video for {query!r}")


def _fetch_query_coverr(query: str, cache_dir: Path, api_key: str,
                        fetch_json, download) -> Path:
    """Coverr twin of the other fetches: GET api.coverr.co/videos
    ?query=… with Authorization: Bearer <key>. Same cache + manifest
    shape (provider recorded, filename carries the provider)."""
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    url = (COVERR_SEARCH_URL + "?" + urllib.parse.urlencode(
        {"query": query}))
    payload = fetch_json(url, {
        "Authorization": f"Bearer {api_key}",
        "User-Agent": "UniversalClipper/1.0",
    })
    # Warm up to two variants on the first opt-in Coverr search.
    first = None
    for item in _coverr_items(payload):
        chosen = choose_coverr_video_file(item)
        if not chosen:
            continue
        coverr_id = item.get("id") or item.get("_id") or item.get("slug")
        ext = Path(urllib.parse.urlparse(chosen["link"]).path).suffix
        if ext.lower() not in LOCAL_VIDEO_SUFFIXES:
            ext = ".mp4"
        filename = (f"{_slug(query)}_coverr"
                    f"{_slug(str(coverr_id)) if coverr_id else 'x'}"
                    f"{ext.lower()}")
        dest = cache_dir / filename
        if not (dest.exists() and dest.stat().st_size > 0):
            try:
                download(chosen["link"], dest)
            except Exception:
                if first:
                    return first
                raise
        author = item.get("user") or item.get("author") \
            or item.get("creator")
        if isinstance(author, dict):
            author_name = author.get("name") or author.get("username")
            author_url = author.get("url")
        else:
            author_name, author_url = author, None
        page_url = item.get("page_url") or item.get("pageURL")
        if not page_url and isinstance(item.get("url"), str) and \
                Path(urllib.parse.urlparse(item["url"]).path) \
                .suffix.lower() not in LOCAL_VIDEO_SUFFIXES:
            page_url = item["url"]
        _record_credit(cache_dir, {
            "provider": "coverr",
            "query": query,
            "provider_id": coverr_id,
            "coverr_id": coverr_id,
            "photographer": author_name,
            "photographer_url": author_url,
            "page_url": page_url,
            "file": filename,
            "width": chosen.get("width"),
            "height": chosen.get("height"),
            "licence": COVERR_LICENCE_NOTE,
            "fetched_at": time.time(),
        })
        if first is not None and first != dest:
            return _cached_for_query(cache_dir, query)[0]
        first = dest
    if first:
        return first
    raise ValueError(f"Coverr returned no usable video for {query!r}")


def default_local_dir(cache_dir: Path) -> Path:
    """Local b-roll folder: sibling of the cache dir, i.e.
    web/backend/data/broll_local/ for web jobs."""
    return Path(cache_dir).parent / "broll_local"


def _local_file_for(local_dir: Path, concept: str, query: str):
    """First (sorted, deterministic) non-empty video file in
    broll_local/<concept>/ — falling back to the query-slug folder
    (broll_local/money-cash/) — or None. No key, no network."""
    for folder in (Path(local_dir) / _slug(concept),
                   Path(local_dir) / _slug(query)):
        try:
            files = sorted(
                f for f in folder.iterdir()
                if f.is_file()
                and f.suffix.lower() in LOCAL_VIDEO_SUFFIXES
                and f.stat().st_size > 0)
        except OSError:
            continue
        if files:
            return files[0]
    return None


def _resolve_local(query: str, concept: str, cache_dir: Path,
                   local_dir: Path):
    """Local footage for one query, recorded in the manifest as
    provider="local", or None when the user has dropped nothing for
    this concept. Outranks cache and every API provider."""
    path = _local_file_for(local_dir, concept, query)
    if not path:
        return None
    try:
        rel = str(path.resolve().relative_to(
            Path(cache_dir).resolve().parent))
        manifest_file = "../" + rel
    except (ValueError, OSError):
        manifest_file = str(path)
    try:
        _record_credit(cache_dir, {
            "provider": "local",
            "query": query,
            "concept": concept,
            "provider_id": path.name,
            "photographer": None,
            "photographer_url": None,
            "page_url": None,
            "file": manifest_file,
            "width": None,
            "height": None,
            "licence": LOCAL_LICENCE_NOTE,
            "fetched_at": time.time(),
        })
    except OSError:
        pass  # provenance is best-effort; local footage still used
    return path


def prepare_broll_plan(clips: list, words: list, cache_dir,
                       api_key: str = None,
                       pixabay_api_key: str = None,
                       coverr_api_key: str = None,
                       local_dir=None,
                       fetch_json=None, download=None):
    """Build the render plan for a list of scored clips.

    Returns (plan, status, message):
      plan    {"version": 1, "clips": [{"moments": [...with "path"...],
               "split_files": [unique paths in moment order]}, ...]}
              aligned with `clips` by position.
      status  "ready" | "not_configured" | "failed"
      message human-readable note for the UI/log (None when ready
              with footage).

    Resolution per query: local folder first
    (`local_dir`, default sibling `broll_local/` of the cache dir —
    hand-dropped files win over every API), then the download cache,
    then an API provider. `api_key` is the Pexels key (kept for
    compatibility); Pixabay/Coverr keys likewise default to their
    env vars (PEXELS_API_KEY / PIXABAY_API_KEY / COVERR_API_KEY).
    Provider precedence: Pexels > Pixabay > Coverr.

    Never raises for provider problems: a missing key or a failed
    fetch leaves those moments out of the plan and the job renders
    without them."""
    cache_dir = Path(cache_dir)
    fetch_json = fetch_json or _fetch_json
    download = download or _download
    if api_key is None:
        api_key = os.environ.get("PEXELS_API_KEY") or None
    if pixabay_api_key is None:
        pixabay_api_key = os.environ.get("PIXABAY_API_KEY") or None
    if coverr_api_key is None:
        coverr_api_key = os.environ.get("COVERR_API_KEY") or None
    provider, provider_key = select_provider(
        api_key, pixabay_api_key, coverr_api_key)
    local_dir = (Path(local_dir) if local_dir
                 else default_local_dir(cache_dir))

    per_clip = []
    queries = []
    concept_by_query = {}
    for clip in clips:
        moments = detect_broll_moments(
            words, float(clip["start"]), float(clip["end"]))
        per_clip.append(moments)
        for m in moments:
            if m["query"] not in queries:
                queries.append(m["query"])
                concept_by_query[m["query"]] = m["concept"]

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
        local = _resolve_local(query, concept_by_query[query],
                               cache_dir, local_dir)
        if local:
            resolved[query] = str(local)
            print(f"[B-roll] Local {query!r} → {local}")
            continue
        cached = _cached_for_query(cache_dir, query)
        if cached:
            resolved[query] = str(cached[0])
            continue
        if not provider_key:
            missing_key = True
            continue
        try:
            resolved[query] = str(_fetch_query(
                query, cache_dir, provider_key, fetch_json, download,
                provider=provider))
            print(f"[B-roll] Fetched {query!r} from {provider} "
                  f"→ {resolved[query]}")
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
            "Some b-roll could not be fetched from "
            + (provider.title() if provider else "the stock provider")
            + " ("
            + "; ".join(failures)[:300]
            + "). Clips rendered with whatever footage was available.")
    if missing_key:
        return plan, "not_configured", NOT_CONFIGURED_MESSAGE
    return plan, "ready", None
