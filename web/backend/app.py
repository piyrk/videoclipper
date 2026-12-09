#!/usr/bin/env python3
"""
app.py — FastAPI backend for the Universal Clipper web product (MVP).

Wraps the existing CLI pipeline (pipeline/run_pipeline.py) without importing
its internals: every job is a subprocess call, so the CLI contract stays the
single source of truth.

Why a single worker thread: the pipeline shares temp_work/ and
pipeline_state.json at the repo root, so two concurrent runs would corrupt
each other's state. Jobs are queued and executed one at a time; per-job
output directories (data/outputs/<job_id>/) keep the rendered clips apart.

Job records live in data/jobs.json (single JSON file, guarded by a lock) so
they are easy to inspect and survive API restarts.

Run:
    uvicorn app:app --host 127.0.0.1 --port 8000   (from web/backend/)
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from queue import Queue
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import llm  # Series 2: Gemini-backed AI text (stdlib-only provider layer)

# ── Paths ────────────────────────────────────────────────────────────────────
BACKEND_DIR = Path(__file__).resolve().parent
REPO_ROOT = BACKEND_DIR.parent.parent
PIPELINE_SCRIPT = REPO_ROOT / "pipeline" / "run_pipeline.py"
PIPELINE_STATE_FILE = REPO_ROOT / "pipeline_state.json"
TEMP_WORK_DIR = REPO_ROOT / "temp_work"

DATA_DIR = BACKEND_DIR / "data"
UPLOADS_DIR = DATA_DIR / "uploads"
OUTPUTS_DIR = DATA_DIR / "outputs"
JOBS_FILE = DATA_DIR / "jobs.json"
LOG_DIR = DATA_DIR / "logs"
for _d in (UPLOADS_DIR, OUTPUTS_DIR, LOG_DIR):
    _d.mkdir(parents=True, exist_ok=True)

MAX_UPLOAD_BYTES = 4 * 1024 * 1024 * 1024  # 4 GiB sanity cap for MVP

# ── Schemas ──────────────────────────────────────────────────────────────────
class JobOptions(BaseModel):
    num_clips: int = Field(default=7, ge=1, le=25)
    language: Optional[str] = Field(default=None, description="en, hi, or null for auto-detect")
    model: str = Field(default="base", pattern="^(tiny|base|small|medium|large-v3)$")
    # Series 2 caption look — the defaults reproduce pre-Series-2 renders.
    caption_template: str = Field(default="classic", pattern="^(classic|bold|minimal)$")
    brand_color: Optional[str] = Field(
        default=None, pattern="^#?[0-9a-fA-F]{6}$",
        description="Caption highlight (brand) colour, hex #RRGGBB")


class JobCreate(BaseModel):
    source_type: str = Field(pattern="^(youtube|upload)$")
    url: Optional[str] = None
    options: JobOptions = JobOptions()


class PublishRequest(BaseModel):
    platform: str = Field(pattern="^(youtube|instagram)$")


class AiTextState(BaseModel):
    # not_generated | generating | ready | edited | failed | not_configured
    status: str = "not_generated"
    title: Optional[str] = None
    description: Optional[str] = None
    hashtags: list[str] = []  # bare words, no leading '#'
    error: Optional[str] = None
    message: Optional[str] = None  # setup hint when status == "not_configured"


class ClipTextUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    hashtags: list[str] = Field(default_factory=list, max_length=12)


class TrimState(BaseModel):
    # idle | rendering | failed
    status: str = "idle"
    error: Optional[str] = None


class TrimRequest(BaseModel):
    start_delta: float = Field(ge=-300, le=300)
    end_delta: float = Field(ge=-300, le=300)


class PublishState(BaseModel):
    # not_started | not_configured | publishing | published | failed
    status: str = "not_started"
    url: Optional[str] = None
    error: Optional[str] = None
    message: Optional[str] = None  # setup hint when status == "not_configured"
    published_at: Optional[float] = None


class ClipOut(BaseModel):
    clip_id: str
    title: str
    score: float
    duration: float
    filename: str
    size_mb: Optional[float] = None
    # How the clip was framed, from render_summary.json: "MediaPipe Face
    # Tracked", "Blurred Background Fill (1080x1920)" or "Existing Render".
    # Shown as a badge in the UI so a fallback is visible, not silent.
    tracking_mode: Optional[str] = None
    # Per-platform publish state, keyed "youtube" / "instagram".
    publish: dict[str, PublishState] = {}
    # Series 2: the clip's range in the source video (seconds), when the
    # scored-clips data recorded it. Powers the trim editor.
    start: Optional[float] = None
    end: Optional[float] = None
    # AI-generated (or user-edited) publish text for this clip.
    ai_text: AiTextState = AiTextState()
    # Auto-generated thumbnail (frame + hook title), when one exists.
    # Path-only URL — the frontend prefixes the API base.
    thumbnail_url: Optional[str] = None
    # Trim editor state.
    trim: TrimState = TrimState()


class JobOut(BaseModel):
    id: str
    source_type: str
    source: str
    status: str  # queued | running | done | failed
    step: Optional[str] = None
    error: Optional[str] = None
    created_at: float
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    options: JobOptions
    clips: list[ClipOut] = []
    # YouTube presentation (null for uploads / unparseable URLs)
    video_id: Optional[str] = None
    thumbnail_url: Optional[str] = None
    embed_url: Optional[str] = None
    # Step-based progress (the pipeline exposes no percentages)
    steps: list[str] = []
    step_index: int = -1  # -1 queued · 0..len-1 current step · len(steps) done
    step_label: Optional[str] = None  # raw label from pipeline_state.json
    elapsed_seconds: float = 0.0
    # Real % inside the current step, parsed from the job's pipeline log.
    # Only Transcribing and Rendering expose a trustworthy signal; null
    # everywhere else (the UI then uses the plain step-based bar).
    step_progress: Optional[float] = None


# ── YouTube helpers ──────────────────────────────────────────────────────────
_YT_PATTERNS = (
    re.compile(r"youtube\.com/watch\?[^#]*\bv=([A-Za-z0-9_-]{11})"),
    re.compile(r"youtube\.com/(?:shorts|embed|live)/([A-Za-z0-9_-]{11})"),
    re.compile(r"youtu\.be/([A-Za-z0-9_-]{11})"),
)


def parse_youtube_id(url: str) -> Optional[str]:
    """Extract the 11-char video id from watch / youtu.be / shorts URLs.
    Extra params (e.g. &list=…) are ignored."""
    for pattern in _YT_PATTERNS:
        m = pattern.search(url or "")
        if m:
            return m.group(1)
    return None


def _youtube_fields(url: str) -> dict:
    vid = parse_youtube_id(url)
    if not vid:
        return {"video_id": None, "thumbnail_url": None, "embed_url": None}
    return {
        "video_id": vid,
        "thumbnail_url": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
        "embed_url": f"https://www.youtube-nocookie.com/embed/{vid}",
    }


# ── Progress model ───────────────────────────────────────────────────────────
# Canonical step labels shown in the UI. Aligned with what the pipeline
# actually writes to pipeline_state.json (run_pipeline.py, current_step 1..5):
#   1 "Ingesting" · 2 "Transcribing (faster-whisper)" ·
#   3 "Scoring clip candidates" · 4 "Rendering 9:16 Shorts" ·
#   5 "Cleaning up" (→ surfaced here as "Finalizing") ·
#   complete: "Complete". Failure labels ("Download failed",
#   "Transcription failed", "Scoring failed", "Rendering failed",
#   "Input file not found") map back to the step they belong to.
PIPELINE_STEPS = ["Ingesting", "Transcribing", "Scoring", "Rendering", "Finalizing"]


def _step_index_for(raw_label: Optional[str], status: str) -> int:
    if status == "done":
        return len(PIPELINE_STEPS)
    if status == "queued":
        return -1
    if not raw_label:
        return 0 if status == "running" else -1
    label = raw_label.lower()
    if "complete" in label:
        return len(PIPELINE_STEPS)
    if "cleaning" in label or "finaliz" in label:
        return 4
    if "render" in label:
        return 3
    if "scor" in label:
        return 2
    if "transcri" in label:
        return 1
    # "Ingesting", "Starting", "Download failed", "Input file not found", …
    return 0


def _elapsed_seconds(job: dict) -> float:
    start = job.get("started_at") or job.get("created_at")
    if not start:
        return 0.0
    end = job.get("finished_at") or time.time()
    return round(max(0.0, end - start), 1)


# ── In-step progress (parsed from the per-job pipeline log) ──────────────────
_LOG_TAIL_BYTES = 512 * 1024
_TRANSCRIBE_PCT_RE = re.compile(r"\[Transcribe\] Progress: ([\d.]+)%")
_RENDER_CLIP_RE = re.compile(r"Clip (\d+)/(\d+) \|")


def _read_log_tail(job_id: str) -> str:
    path = LOG_DIR / f"{job_id}.log"
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            if size > _LOG_TAIL_BYTES:
                f.seek(size - _LOG_TAIL_BYTES)
            return f.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def _step_progress(job: dict, step_index: int) -> Optional[float]:
    """Real % inside the current step, from the job's own pipeline log.

    Only two steps expose a trustworthy signal:
      · Transcribing — transcribe.py prints "[Transcribe] Progress: N%".
      · Rendering — render_clips.py prints a "Clip k/N" header as each clip
        starts and a "✓ Saved" line as each finishes, so finished/N is exact.
    Every other step (and every non-running job) returns None — no invented
    numbers; the UI falls back to the plain step-based bar.
    """
    if job.get("status") != "running":
        return None
    tail = _read_log_tail(job["id"])
    if not tail:
        return None
    if step_index == 1:  # Transcribing
        matches = _TRANSCRIBE_PCT_RE.findall(tail)
        if matches:
            return max(0.0, min(100.0, float(matches[-1])))
    elif step_index == 3:  # Rendering
        headers = _RENDER_CLIP_RE.findall(tail)
        if headers:
            last_idx, total = int(headers[-1][0]), int(headers[-1][1])
            if total > 0:
                finished = tail.count("✓ Saved") + tail.count("already rendered")
                completed = max(finished, last_idx - 1)
                return max(0.0, min(100.0, completed / total * 100))
    return None


# ── Telegram notification (optional, env-configured) ─────────────────────────
def _telegram_notify(text: str) -> None:
    """Best-effort Telegram ping via the Bot API (stdlib only).

    No-op unless BOTH env vars are set; every failure is swallowed — a
    notification must never affect a job's result.
    """
    token = os.environ.get("CLIPPER_TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("CLIPPER_TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return
    try:
        import urllib.parse
        import urllib.request

        body = urllib.parse.urlencode({"chat_id": chat_id, "text": text}).encode()
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage", data=body)
        urllib.request.urlopen(req, timeout=10).read()
    except Exception:
        pass


def _notify_job_finished(job: dict) -> None:
    source = (job.get("source") or "")[:60]
    if job.get("status") == "done":
        n = len(job.get("clips") or [])
        _telegram_notify(f"✅ Clipper job done — {source} · {n} clips ready")
    elif job.get("status") == "failed":
        step = job.get("step") or "Starting"
        error = (job.get("error") or "")[:120]
        _telegram_notify(f"❌ Clipper job failed at {step} — {error}")


# ── Job store (JSON file + lock) ─────────────────────────────────────────────
_store_lock = threading.Lock()


def _load_jobs() -> dict[str, dict]:
    if not JOBS_FILE.exists():
        return {}
    try:
        return json.loads(JOBS_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def _save_jobs(jobs: dict[str, dict]) -> None:
    tmp = JOBS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(jobs, indent=2), encoding="utf-8")
    tmp.replace(JOBS_FILE)


def _update_job(job_id: str, **updates) -> Optional[dict]:
    with _store_lock:
        jobs = _load_jobs()
        job = jobs.get(job_id)
        if job is None:
            return None
        job.update(updates)
        _save_jobs(jobs)
        return job


def _get_job(job_id: str) -> Optional[dict]:
    with _store_lock:
        return _load_jobs().get(job_id)


PUBLISH_PLATFORMS = ("youtube", "instagram")


def _job_out(job: dict) -> JobOut:
    data = {k: job[k] for k in JobOut.model_fields if k in job}
    if job.get("source_type") == "youtube":
        # Derive presentation fields if an older record doesn't store them.
        stored = {k: job.get(k) for k in ("video_id", "thumbnail_url", "embed_url")}
        data.update(stored if stored["video_id"] else _youtube_fields(job.get("source", "")))
    data["steps"] = PIPELINE_STEPS
    data["step_index"] = _step_index_for(job.get("step"), job.get("status", "queued"))
    data["step_label"] = job.get("step")
    data["elapsed_seconds"] = _elapsed_seconds(job)
    data["step_progress"] = _step_progress(job, data["step_index"])
    # Normalise per-clip publish state so older records (and clips that
    # were never published) always expose both platforms.
    for clip in data.get("clips", []):
        stored_publish = clip.get("publish") or {}
        clip["publish"] = {
            platform: stored_publish.get(platform) or PublishState().model_dump()
            for platform in PUBLISH_PLATFORMS
        }
        # Series 2 states get the same treatment: always present, always
        # fully shaped, whatever the stored record happens to hold.
        clip["ai_text"] = clip.get("ai_text") or AiTextState().model_dump()
        clip["trim"] = clip.get("trim") or TrimState().model_dump()
        thumb = clip.get("thumbnail_file")
        clip["thumbnail_url"] = (
            f"/api/jobs/{job['id']}/clips/{clip['clip_id']}/thumbnail"
            if thumb else None)
    return JobOut(**data)


# ── Pipeline execution (single worker, sequential) ───────────────────────────
_job_queue: "Queue[str]" = Queue()

# Anything that runs render_clips.py (the pipeline itself, or a Series 2
# trim re-render) must hold this lock: the renderer writes its temp ASS
# file to a fixed path under temp_work/, so two concurrent renders would
# corrupt each other's captions.
_RENDER_LOCK = threading.Lock()


def _read_pipeline_step() -> Optional[str]:
    """Live step name from the pipeline's own state file (best effort)."""
    try:
        state = json.loads(PIPELINE_STATE_FILE.read_text(encoding="utf-8"))
        if state.get("status") == "running":
            return state.get("step_name")
    except (OSError, json.JSONDecodeError):
        pass
    return None


def _collect_clips(job_id: str) -> list[dict]:
    """Build the clip list for a finished job from render_summary.json.

    Hook titles come from the scored-clips JSON the pipeline keeps in
    temp_work/ ({stem}_clips.json); if it is gone, fall back to 'Clip N'.
    """
    out_dir = OUTPUTS_DIR / job_id
    summary_path = out_dir / "render_summary.json"
    if not summary_path.exists():
        return []
    try:
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []

    hooks: dict[int, str] = {}
    ranges: dict[int, tuple] = {}
    rendered = summary.get("clips", [])
    if rendered:
        stem = rendered[0]["filename"].split("_clip")[0]
        scored_path = TEMP_WORK_DIR / f"{stem}_clips.json"
        try:
            scored = json.loads(scored_path.read_text(encoding="utf-8"))
            for i, c in enumerate(scored, start=1):
                if c.get("hook_text"):
                    hooks[i] = c["hook_text"]
                # The scored list is in render order, so entry i is the
                # source range of clip_idx i. Series 2 stores it on the
                # clip record (AI-text excerpts + the trim editor need it).
                if c.get("start") is not None and c.get("end") is not None:
                    ranges[i] = (float(c["start"]), float(c["end"]))
        except (OSError, json.JSONDecodeError, TypeError):
            pass

    clips = []
    for c in rendered:
        idx = c.get("clip_idx", 0)
        start, end = ranges.get(idx, (None, None))
        clips.append({
            "clip_id": str(idx),
            "title": hooks.get(idx) or f"Clip {idx}",
            "score": float(c.get("score", 0)),
            "duration": float(c.get("duration", 0)),
            "filename": c["filename"],
            "size_mb": c.get("size_mb"),
            "tracking_mode": c.get("tracking_mode"),
            "start": start,
            "end": end,
        })
    return clips


def _persist_job_data(job_id: str) -> None:
    """Series 2: copy the pipeline's per-run JSONs into the job's output
    dir and record where the source video lives.

    temp_work/ is shared by every later job, so anything a finished job
    will need again — the scored clips (ranges), the word transcript
    (AI-text excerpts, trim caption rebuilds) — must be snapshotted into
    the job's own directory at completion time. Best effort throughout:
    a missing file simply disables the feature that needed it, and that
    feature says so cleanly when used.
    """
    job = _get_job(job_id)
    if job is None or not job.get("clips"):
        return
    out_dir = OUTPUTS_DIR / job_id
    stem = job["clips"][0]["filename"].split("_clip")[0]
    for name, dest_name in ((f"{stem}_clips.json", "scored_clips.json"),
                            (f"{stem}_transcript.json", "transcript.json")):
        src = TEMP_WORK_DIR / name
        if src.exists():
            try:
                shutil.copyfile(src, out_dir / dest_name)
            except OSError:
                pass
    updates: dict = {}
    if not job.get("source_path"):
        # Non-two-pass YouTube jobs: the default cleanup keeps the
        # downloaded mp4 in temp_work/ under the video stem. Two-pass
        # jobs have no single source file (only per-clip sections), so
        # their source_path stays unset and trim reports unavailable.
        candidate = TEMP_WORK_DIR / f"{stem}.mp4"
        if candidate.exists():
            updates["source_path"] = str(candidate)
    if not job.get("source_title"):
        try:
            state = json.loads(PIPELINE_STATE_FILE.read_text(encoding="utf-8"))
            if state.get("video_title"):
                updates["source_title"] = state["video_title"]
        except (OSError, json.JSONDecodeError):
            pass
    if updates:
        _update_job(job_id, **updates)


# ── Auto thumbnails (Series 2) ───────────────────────────────────────────────
_THUMB_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",  # Linux
    "C:/Windows/Fonts/arialbd.ttf",                          # Windows
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",     # macOS
)


def _thumb_font(size: int):
    from PIL import ImageFont

    for path in _THUMB_FONT_CANDIDATES:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
    try:
        return ImageFont.load_default(size=size)  # Pillow ≥ 10
    except TypeError:
        return ImageFont.load_default()


def _make_thumbnail(job_id: str, clip: dict) -> Optional[str]:
    """Frame at ~40% of the clip + its hook title as bold overlay text →
    <clip stem>_thumb.jpg beside the clip. Returns the thumbnail filename,
    or None on ANY failure — a missing thumbnail must never affect the
    job or the clip (the UI simply shows none)."""
    clip_path = OUTPUTS_DIR / job_id / clip["filename"]
    if not clip_path.exists():
        return None
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    out_dir = OUTPUTS_DIR / job_id
    stem = Path(clip["filename"]).stem
    frame_path = out_dir / f"{stem}_frame.jpg"
    thumb_name = f"{stem}_thumb.jpg"
    thumb_path = out_dir / thumb_name
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    at = max(0.1, float(clip.get("duration") or 0) * 0.4)
    try:
        proc = subprocess.run(
            [ffmpeg, "-y", "-ss", f"{at:.2f}", "-i", str(clip_path),
             "-frames:v", "1", "-q:v", "2", str(frame_path)],
            capture_output=True, timeout=120)
        if proc.returncode != 0 or not frame_path.exists():
            return None
        img = Image.open(frame_path).convert("RGB")
        title = (clip.get("title") or "").strip()
        if title:
            w, h = img.size
            overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
            draw = ImageDraw.Draw(overlay)
            font_size = max(36, w // 15)
            font = _thumb_font(font_size)
            # Word-wrap to ~92% of the width, at most 3 lines.
            lines, current = [], ""
            for word in title.split():
                trial = f"{current} {word}".strip()
                if draw.textlength(trial, font=font) <= w * 0.92 or not current:
                    current = trial
                else:
                    lines.append(current)
                    current = word
                if len(lines) == 3:
                    current = ""
                    break
            if current and len(lines) < 3:
                lines.append(current)
            if lines:
                # Bottom-third band: translucent black strip, bold white
                # text with a dark stroke so it reads on any frame.
                line_h = font_size * 1.25
                band_top = h * 0.66
                band_h = line_h * len(lines) + font_size * 0.9
                draw.rectangle([0, band_top, w, band_top + band_h],
                               fill=(0, 0, 0, 150))
                y = band_top + font_size * 0.45
                for line in lines:
                    tw = draw.textlength(line, font=font)
                    draw.text(((w - tw) / 2, y), line, font=font,
                              fill=(255, 255, 255, 255),
                              stroke_width=max(2, font_size // 18),
                              stroke_fill=(0, 0, 0, 255))
                    y += line_h
                img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
        img.save(thumb_path, "JPEG", quality=88)
        return thumb_name
    except Exception:
        return None
    finally:
        frame_path.unlink(missing_ok=True)


def _generate_thumbnails(job_id: str) -> None:
    """Best-effort thumbnails for every clip of a job; records the
    thumbnail filename on each clip that got one."""
    job = _get_job(job_id)
    if job is None:
        return
    clips = job.get("clips") or []
    changed = False
    for clip in clips:
        name = _make_thumbnail(job_id, clip)
        if name and clip.get("thumbnail_file") != name:
            clip["thumbnail_file"] = name
            changed = True
    if changed:
        _update_job(job_id, clips=clips)


def _run_job(job_id: str) -> None:
    job = _get_job(job_id)
    if job is None:
        return
    opts = job["options"]
    out_dir = OUTPUTS_DIR / job_id
    out_dir.mkdir(parents=True, exist_ok=True)

    cmd = [sys.executable, str(PIPELINE_SCRIPT)]
    if job["source_type"] == "youtube":
        cmd += ["--url", job["source"]]
    else:
        cmd += ["--file", job["source_path"]]
    cmd += ["--top-n", str(opts["num_clips"]), "--model", opts["model"]]
    if opts.get("language"):
        cmd += ["--lang", opts["language"]]
    # Series 2 caption look — passed only when non-default, so an
    # invocation with default options is byte-identical to before.
    if opts.get("caption_template") and opts["caption_template"] != "classic":
        cmd += ["--caption-template", opts["caption_template"]]
    if opts.get("brand_color"):
        cmd += ["--brand-color", opts["brand_color"]]
    cmd += ["--output-dir", str(out_dir)]

    _update_job(job_id, status="running", started_at=time.time(), step="Starting")
    log_path = LOG_DIR / f"{job_id}.log"
    # Force UTF-8 in the child: on Windows the default console encoding
    # (cp1252/charmap) crashes the pipeline the moment it — or yt-dlp /
    # faster-whisper — prints a non-ASCII character (✓, emoji, …), killing
    # the job instantly with exit code 1. PYTHONUTF8/PYTHONIOENCODING make
    # the manual `set PYTHONUTF8=1` workaround unnecessary, and decoding the
    # pipe as UTF-8 with errors="replace" protects this parent too.
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    # The render lock serialises us against Series 2 trim re-renders,
    # which drive the same render_clips.py temp files.
    with _RENDER_LOCK:
        try:
            with open(log_path, "w", encoding="utf-8") as log:
                proc = subprocess.Popen(
                    cmd, cwd=str(REPO_ROOT), env=env,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace",
                )
                assert proc.stdout is not None
                for line in proc.stdout:  # stream to log; poll state file for step
                    log.write(line)
                    log.flush()  # keep the tail readable for in-step % parsing
                    step = _read_pipeline_step()
                    if step:
                        _update_job(job_id, step=step)
                return_code = proc.wait()
        except Exception as exc:  # subprocess failed to even start
            # Keep the last step ("Starting") so the UI can show where it died.
            _update_job(job_id, status="failed", finished_at=time.time(),
                        error=f"Could not start pipeline: {exc}")
            _notify_job_finished(_get_job(job_id) or {})
            return

    if return_code == 0:
        clips = _collect_clips(job_id)
        _update_job(job_id, clips=clips)
        # Series 2: snapshot the run's JSONs + source location for the
        # AI-text / trim features, then build the clips' thumbnails —
        # all before the job flips to done, so a done job is complete.
        _persist_job_data(job_id)
        _generate_thumbnails(job_id)
        _update_job(job_id, status="done", finished_at=time.time(),
                    step="Complete", error=None)
        _notify_job_finished(_get_job(job_id) or {})
    else:
        tail = ""
        try:
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            tail = " | ".join(lines[-3:])[:500]
        except OSError:
            pass
        # Keep the last live step so the stepper can mark where it failed.
        _update_job(job_id, status="failed", finished_at=time.time(),
                    error=f"Pipeline exited with code {return_code}. {tail}")
        _notify_job_finished(_get_job(job_id) or {})


def _worker_loop() -> None:
    while True:
        job_id = _job_queue.get()
        try:
            _run_job(job_id)
        finally:
            _job_queue.task_done()


_worker = threading.Thread(target=_worker_loop, daemon=True, name="pipeline-worker")
_worker.start()

# On API restart, jobs left mid-flight can never finish (their subprocess is
# gone) — mark them failed so the UI doesn't spin forever. Queued jobs are
# re-queued.
with _store_lock:
    _jobs = _load_jobs()
    _changed = False
    for _job in _jobs.values():
        if _job["status"] == "running":
            _job.update(status="failed", step=None,
                        error="Backend restarted while the job was running.")
            _changed = True
        elif _job["status"] == "queued":
            _job_queue.put(_job["id"])
        # A publish left mid-flight by the restart can never finish either.
        for _clip in _job.get("clips", []):
            for _state in (_clip.get("publish") or {}).values():
                if _state.get("status") == "publishing":
                    _state.update(status="failed",
                                  error="Backend restarted during publish.")
                    _changed = True
            # Same for the Series 2 background operations.
            _ai = _clip.get("ai_text") or {}
            if _ai.get("status") == "generating":
                _ai.update(status="failed",
                           error="Backend restarted during generation.")
                _changed = True
            _trim = _clip.get("trim") or {}
            if _trim.get("status") == "rendering":
                _trim.update(status="failed",
                             error="Backend restarted during the re-render.")
                _changed = True
    if _changed:
        _save_jobs(_jobs)

# ── App ──────────────────────────────────────────────────────────────────────
app = FastAPI(title="Universal Clipper Web API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "pipeline_script": str(PIPELINE_SCRIPT),
            "pipeline_present": PIPELINE_SCRIPT.exists()}


@app.post("/api/jobs", response_model=JobOut, status_code=202)
async def create_job(request: Request) -> JobOut:
    """Create a job. Accepts JSON (youtube) or multipart form (upload)."""
    content_type = request.headers.get("content-type", "")
    source_path: Optional[str] = None
    yt_fields = {"video_id": None, "thumbnail_url": None, "embed_url": None}

    if content_type.startswith("multipart/form-data"):
        form = await request.form()
        file = form.get("file")
        if file is None or not hasattr(file, "read"):
            raise HTTPException(422, "multipart body must include a 'file' field")
        options = JobOptions(
            num_clips=int(form.get("num_clips", 7)),
            language=form.get("language") or None,
            model=str(form.get("model", "base")),
            caption_template=str(form.get("caption_template", "classic")),
            brand_color=(str(form["brand_color"]) if form.get("brand_color") else None),
        )
        job_id = uuid.uuid4().hex[:12]
        dest = UPLOADS_DIR / f"{job_id}_{Path(file.filename or 'upload.mp4').name}"
        size = 0
        with open(dest, "wb") as f:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    f.close()
                    dest.unlink(missing_ok=True)
                    raise HTTPException(413, "Uploaded file exceeds the 4 GiB MVP limit")
                f.write(chunk)
        source = file.filename or dest.name
        source_path = str(dest)
        source_type = "upload"
    else:
        try:
            payload = JobCreate(**(await request.json()))
        except Exception as exc:
            raise HTTPException(422, f"Invalid job body: {exc}")
        if payload.source_type != "youtube" or not payload.url:
            raise HTTPException(422, "JSON jobs require source_type='youtube' and a url")
        job_id = uuid.uuid4().hex[:12]
        source = payload.url
        source_type = "youtube"
        options = payload.options
        yt_fields = _youtube_fields(source)

    job = {
        "id": job_id,
        "source_type": source_type,
        "source": source,
        "source_path": source_path,
        **yt_fields,
        "status": "queued",
        "step": None,
        "error": None,
        "created_at": time.time(),
        "started_at": None,
        "finished_at": None,
        "options": options.model_dump(),
        "clips": [],
    }
    with _store_lock:
        jobs = _load_jobs()
        jobs[job_id] = job
        _save_jobs(jobs)
    _job_queue.put(job_id)
    return _job_out(job)


@app.get("/api/jobs", response_model=list[JobOut])
def list_jobs() -> list[JobOut]:
    with _store_lock:
        jobs = list(_load_jobs().values())
    jobs.sort(key=lambda j: j["created_at"], reverse=True)
    return [_job_out(j) for j in jobs]


@app.get("/api/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: str) -> JobOut:
    job = _get_job(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    if job["status"] == "running":  # refresh live step for the detail view
        step = _read_pipeline_step()
        if step and step != job.get("step"):
            job = _update_job(job_id, step=step) or job
    return _job_out(job)


# ── Publishing (Series 1: one-click publish via the existing CLI uploaders) ──
YOUTUBE_UPLOADER = REPO_ROOT / "pipeline" / "uploader.py"
INSTAGRAM_UPLOADER = REPO_ROOT / "pipeline" / "instagram_uploader.py"
DEFAULT_HASHTAGS = "#Shorts #Viral #Trending"
PUBLISH_TIMEOUT_SECONDS = 900


def _publish_setup(platform: str) -> tuple[bool, str]:
    """Is the platform's uploader configured? Returns (ok, hint-if-not).

    YouTube needs BOTH files in the repo root: without youtube_token.json
    the uploader would launch an interactive browser OAuth flow inside a
    subprocess, which can never complete — so a missing token counts as
    not set up. Instagram counts as set up when any of its three config /
    session files exists (session cache, username/password config, or the
    Graph API config — the uploader itself decides which path applies).
    """
    if platform == "youtube":
        if not (REPO_ROOT / "client_secrets.json").exists():
            return False, ("Add client_secrets.json (Google Cloud OAuth client) to the "
                           "repo root, then run pipeline/youtube_auth.py once to sign in.")
        if not (REPO_ROOT / "youtube_token.json").exists():
            return False, ("Run pipeline/youtube_auth.py once to sign in — "
                           "it saves youtube_token.json to the repo root.")
        return True, ""
    if any((REPO_ROOT / name).exists() for name in
           ("instagram_session.json", "instagram_config.json", "instagram_graph.json")):
        return True, ""
    return False, ("Add instagram_config.json (username + password) to the repo root — "
                   "see instagram_config.template.json — or sign in once so "
                   "instagram_session.json is created.")


def _update_clip_publish(job_id: str, clip_id: str, platform: str,
                         state: dict) -> Optional[dict]:
    with _store_lock:
        jobs = _load_jobs()
        job = jobs.get(job_id)
        if job is None:
            return None
        clip = next((c for c in job.get("clips", []) if c["clip_id"] == clip_id), None)
        if clip is None:
            return None
        publish = clip.get("publish") or {}
        publish[platform] = state
        clip["publish"] = publish
        _save_jobs(jobs)
        return job


def _update_clip(job_id: str, clip_id: str, **fields) -> Optional[dict]:
    """Merge arbitrary fields into one clip's record (Series 2 helper)."""
    with _store_lock:
        jobs = _load_jobs()
        job = jobs.get(job_id)
        if job is None:
            return None
        clip = next((c for c in job.get("clips", []) if c["clip_id"] == clip_id), None)
        if clip is None:
            return None
        clip.update(fields)
        _save_jobs(jobs)
        return job


def _update_clip_ai_text(job_id: str, clip_id: str, state: dict) -> Optional[dict]:
    return _update_clip(job_id, clip_id, ai_text=state)


# ── AI text generation (Series 2) ────────────────────────────────────────────
def _clip_transcript_excerpt(job_id: str, clip: dict) -> str:
    """The words actually spoken inside the clip's range, from the
    transcript snapshotted at job completion. Empty when unavailable —
    the generator then works from the hook title alone."""
    start, end = clip.get("start"), clip.get("end")
    path = OUTPUTS_DIR / job_id / "transcript.json"
    if start is None or end is None or not path.exists():
        return ""
    try:
        transcript = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    words = [str(w.get("word", "")) for w in transcript.get("words", [])
             if float(w.get("start", 0)) >= start - 0.1
             and float(w.get("end", 0)) <= end + 0.1]
    return " ".join(words)[:1500]


def _run_generate_text(job_id: str) -> None:
    """Background thread: fill ai_text for every clip of a job.

    Per-clip outcomes are independent — one clip's failure never blocks
    the others. Never raises.
    """
    job = _get_job(job_id)
    if job is None:
        return
    clips = job.get("clips") or []

    if not llm.configured():
        for clip in clips:
            _update_clip_ai_text(job_id, clip["clip_id"], {
                "status": "not_configured", "title": None, "description": None,
                "hashtags": [], "error": None, "message": llm.NOT_CONFIGURED_HINT})
        return

    for clip in clips:
        _update_clip_ai_text(job_id, clip["clip_id"], {
            "status": "generating", "title": None, "description": None,
            "hashtags": [], "error": None, "message": None})

    source_title = job.get("source_title") or job.get("source") or ""
    for clip in clips:
        try:
            result = llm.generate_clip_text(
                hook_title=clip.get("title") or "",
                transcript_excerpt=_clip_transcript_excerpt(job_id, clip),
                source_title=source_title)
            state = {"status": "ready", "title": result["title"],
                     "description": result["description"],
                     "hashtags": result["hashtags"],
                     "error": None, "message": None}
        except llm.LLMError as exc:
            state = {"status": "failed", "title": None, "description": None,
                     "hashtags": [], "error": str(exc)[:300], "message": None}
        except Exception as exc:  # a background thread must not die silently
            state = {"status": "failed", "title": None, "description": None,
                     "hashtags": [],
                     "error": f"{type(exc).__name__}: {exc}"[:300],
                     "message": None}
        _update_clip_ai_text(job_id, clip["clip_id"], state)


def _publish_text(clip: dict) -> tuple[str, str, str]:
    """(title, youtube_description, instagram_caption) for a clip.

    Prefers the Series 2 AI text when it is ready or user-edited; falls
    back to the hook title + default hashtags — exactly the Series 1
    behaviour.
    """
    ai = clip.get("ai_text") or {}
    hook = clip.get("title") or ""
    if ai.get("status") in ("ready", "edited") and ai.get("title"):
        title = ai["title"]
        tags = " ".join("#" + str(t).lstrip("#") for t in (ai.get("hashtags") or []))
        body = (ai.get("description") or title).strip()
        yt_description = f"{body}\n\n{tags}".strip()
        ig_caption = f"{body} {tags} #Reels".strip()
        return title, yt_description, ig_caption
    return (hook,
            f"{hook}\n\n{DEFAULT_HASHTAGS}",
            f"{hook} {DEFAULT_HASHTAGS} #Reels")


def _publish_error_tail(output: str) -> str:
    """Short human reason from uploader output: prefer an ERROR line,
    else the last non-empty line (a traceback's final line is the
    exception message, which is the useful part)."""
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    for ln in reversed(lines):
        if "ERROR" in ln or "Error" in ln:
            return ln[:300]
    return (lines[-1] if lines else "Uploader produced no output")[:300]


def _run_publish(job_id: str, clip_id: str, platform: str) -> None:
    """Background thread: run the platform's existing uploader CLI as a
    subprocess and record the outcome on the clip. Never raises."""

    def finish(**state) -> None:
        full = {"status": "failed", "url": None, "error": None,
                "message": None, "published_at": None}
        full.update(state)
        _update_clip_publish(job_id, clip_id, platform, full)

    job = _get_job(job_id)
    clip = next((c for c in (job or {}).get("clips", []) if c["clip_id"] == clip_id), None)
    if job is None or clip is None:
        return
    clip_path = OUTPUTS_DIR / job_id / clip["filename"]
    if not clip_path.exists():
        finish(error="Clip file is missing on disk")
        return

    # Series 2: AI text wins when present; Series 1 fallback otherwise.
    title, yt_description, ig_caption = _publish_text(clip)
    if not title:  # no hook title at all — the old stem fallback, verbatim
        title = Path(clip["filename"]).stem
        yt_description = f"{title}\n\n{DEFAULT_HASHTAGS}"
        ig_caption = f"{title} {DEFAULT_HASHTAGS} #Reels"
    if platform == "youtube":
        cmd = [sys.executable, str(YOUTUBE_UPLOADER),
               "--video", str(clip_path),
               "--title", title,
               "--description", yt_description,
               "--privacy", "private"]
        url_re = re.compile(r"https://youtube\.com/shorts/[A-Za-z0-9_-]+")
    else:
        cmd = [sys.executable, str(INSTAGRAM_UPLOADER),
               "--video", str(clip_path),
               "--caption", ig_caption]
        url_re = re.compile(r"https://www\.instagram\.com/reel/[A-Za-z0-9_-]+/?")

    # Same UTF-8 treatment as the pipeline runner (Windows console crash).
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        proc = subprocess.run(
            cmd, cwd=str(REPO_ROOT), env=env, capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=PUBLISH_TIMEOUT_SECONDS)
        output = (proc.stdout or "") + (proc.stderr or "")
    except subprocess.TimeoutExpired:
        finish(error=f"Upload timed out after {PUBLISH_TIMEOUT_SECONDS}s")
        return
    except Exception as exc:  # uploader failed to even start
        finish(error=f"Could not start uploader: {exc}")
        return

    match = url_re.search(output)
    if match:
        finish(status="published", url=match.group(0), published_at=time.time())
    elif "Staging" in output or "credentials configured" in output:
        # Config disappeared between the pre-check and the run — the
        # uploader staged the clip in its local queue instead of publishing.
        _, hint = _publish_setup(platform)
        finish(status="not_configured",
               message=hint or "Uploader is not configured.")
    else:
        finish(error=_publish_error_tail(output))


@app.post("/api/jobs/{job_id}/clips/{clip_id}/publish",
          response_model=JobOut, status_code=202)
def publish_clip(job_id: str, clip_id: str, payload: PublishRequest) -> JobOut:
    """Start (or report) a one-click publish of one clip to one platform.

    Publishing runs in a background thread; poll GET /api/jobs/{id} for the
    per-clip publish state. An unconfigured platform returns the
    not_configured state immediately instead of crashing.
    """
    job = _get_job(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    clip = next((c for c in job.get("clips", []) if c["clip_id"] == clip_id), None)
    if clip is None:
        raise HTTPException(404, "Clip not found")
    platform = payload.platform

    current = (clip.get("publish") or {}).get(platform) or {}
    if current.get("status") == "publishing":
        return _job_out(job)  # already in flight — polling shows progress

    configured, hint = _publish_setup(platform)
    if not configured:
        _update_clip_publish(job_id, clip_id, platform, {
            "status": "not_configured", "url": None, "error": None,
            "message": hint, "published_at": None})
        return _job_out(_get_job(job_id) or job)

    _update_clip_publish(job_id, clip_id, platform, {
        "status": "publishing", "url": None, "error": None,
        "message": None, "published_at": None})
    threading.Thread(target=_run_publish, args=(job_id, clip_id, platform),
                     daemon=True, name=f"publish-{platform}-{clip_id}").start()
    return _job_out(_get_job(job_id) or job)


# ── AI text endpoints (Series 2) ─────────────────────────────────────────────
@app.post("/api/jobs/{job_id}/generate-text", response_model=JobOut, status_code=202)
def generate_text(job_id: str) -> JobOut:
    """Kick off AI title/description/hashtag generation for every clip.

    Runs in a background thread; poll GET /api/jobs/{id} for each clip's
    ai_text state. Without GEMINI_API_KEY every clip lands in
    not_configured with the setup hint — still a 202, never an error.
    """
    job = _get_job(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    if not job.get("clips"):
        raise HTTPException(422, "Job has no clips yet")
    threading.Thread(target=_run_generate_text, args=(job_id,),
                     daemon=True, name=f"aitext-{job_id}").start()
    return _job_out(job)


@app.patch("/api/jobs/{job_id}/clips/{clip_id}/text", response_model=JobOut)
def update_clip_text(job_id: str, clip_id: str, payload: ClipTextUpdate) -> JobOut:
    """Save user-edited publish text for a clip (stored as ai_text with
    status 'edited', so the publish flow prefers it like generated text)."""
    job = _get_job(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    clip = next((c for c in job.get("clips", []) if c["clip_id"] == clip_id), None)
    if clip is None:
        raise HTTPException(404, "Clip not found")
    hashtags, seen = [], set()
    for tag in payload.hashtags:
        cleaned = re.sub(r"[^A-Za-z0-9_]", "", str(tag).lstrip("#"))
        if cleaned and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            hashtags.append(cleaned)
    _update_clip_ai_text(job_id, clip_id, {
        "status": "edited", "title": payload.title.strip(),
        "description": payload.description.strip(), "hashtags": hashtags,
        "error": None, "message": None})
    return _job_out(_get_job(job_id) or job)


# ── Trim editor (Series 2) ───────────────────────────────────────────────────
RENDER_SCRIPT = REPO_ROOT / "pipeline" / "render_clips.py"
TRIM_TIMEOUT_SECONDS = 1800


def _run_trim(job_id: str, clip_id: str, new_start: float, new_end: float) -> None:
    """Background thread: re-render ONE clip over a shifted range.

    Reuses render_clips.py's own CLI with a single-clip JSON and the
    job's snapshotted transcript, so captions are rebuilt from the word
    timestamps exactly as in a full run. The rendered file replaces the
    clip in place; duration/size/range/tracking are refreshed and a new
    thumbnail is generated. Never raises.
    """
    work = OUTPUTS_DIR / job_id / f"_trim_{clip_id}"

    def fail(message: str) -> None:
        _update_clip(job_id, clip_id, trim={"status": "failed", "error": message})

    if not _RENDER_LOCK.acquire(blocking=False):
        fail("The pipeline is busy with another job — try again when it finishes.")
        return
    try:
        job = _get_job(job_id)
        clip = next((c for c in (job or {}).get("clips", [])
                     if c["clip_id"] == clip_id), None)
        if job is None or clip is None:
            return
        out_dir = OUTPUTS_DIR / job_id
        source_path = job.get("source_path")
        if not source_path or not Path(source_path).exists():
            fail("The source video is no longer available, so this clip "
                 "can't be re-rendered.")
            return
        transcript_path = out_dir / "transcript.json"
        if not transcript_path.exists():
            fail("The job's transcript wasn't kept, so captions can't be "
                 "rebuilt for a trim.")
            return

        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True, exist_ok=True)
        clips_file = work / "clips.json"
        clips_file.write_text(json.dumps([{
            "start": new_start, "end": new_end,
            "score": clip.get("score", 0)}]), encoding="utf-8")
        cmd = [sys.executable, str(RENDER_SCRIPT),
               "--video", str(source_path),
               "--clips", str(clips_file),
               "--transcript", str(transcript_path),
               "--output-dir", str(work)]
        opts = job.get("options") or {}
        if opts.get("caption_template") and opts["caption_template"] != "classic":
            cmd += ["--caption-template", opts["caption_template"]]
        if opts.get("brand_color"):
            cmd += ["--brand-color", opts["brand_color"]]
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            proc = subprocess.run(
                cmd, cwd=str(REPO_ROOT), env=env, capture_output=True,
                text=True, encoding="utf-8", errors="replace",
                timeout=TRIM_TIMEOUT_SECONDS)
            output = (proc.stdout or "") + (proc.stderr or "")
        except subprocess.TimeoutExpired:
            fail(f"Re-render timed out after {TRIM_TIMEOUT_SECONDS}s")
            return
        except Exception as exc:  # renderer failed to even start
            fail(f"Could not start the renderer: {exc}")
            return

        entry = None
        summary_path = work / "render_summary.json"
        if summary_path.exists():
            try:
                entries = json.loads(
                    summary_path.read_text(encoding="utf-8")).get("clips", [])
                entry = entries[0] if entries else None
            except (OSError, json.JSONDecodeError):
                entry = None
        produced = work / entry["filename"] if entry else None
        if (proc.returncode != 0 or produced is None
                or not produced.exists() or produced.stat().st_size == 0):
            fail(_publish_error_tail(output) if output
                 else "The renderer produced no file")
            return

        target = out_dir / clip["filename"]
        os.replace(produced, target)
        _update_clip(job_id, clip_id,
                     start=new_start, end=new_end,
                     duration=round(new_end - new_start, 1),
                     size_mb=round(target.stat().st_size / (1024 * 1024), 2),
                     tracking_mode=entry.get("tracking_mode"),
                     trim={"status": "idle", "error": None})

        # Keep the snapshotted scored-clips file in step, so later
        # excerpts and trims build on the current range.
        scored_path = out_dir / "scored_clips.json"
        try:
            scored = json.loads(scored_path.read_text(encoding="utf-8"))
            idx = int(clip_id) - 1
            if 0 <= idx < len(scored):
                scored[idx]["start"], scored[idx]["end"] = new_start, new_end
                scored_path.write_text(json.dumps(scored, indent=2),
                                       encoding="utf-8")
        except (OSError, json.JSONDecodeError, ValueError):
            pass

        # Fresh thumbnail for the new range (best effort, like the rest).
        fresh = _get_job(job_id)
        fclip = next((c for c in (fresh or {}).get("clips", [])
                      if c["clip_id"] == clip_id), None)
        if fclip is not None:
            name = _make_thumbnail(job_id, fclip)
            if name:
                _update_clip(job_id, clip_id, thumbnail_file=name)
    finally:
        shutil.rmtree(work, ignore_errors=True)
        _RENDER_LOCK.release()


@app.post("/api/jobs/{job_id}/clips/{clip_id}/trim",
          response_model=JobOut, status_code=202)
def trim_clip(job_id: str, clip_id: str, payload: TrimRequest) -> JobOut:
    """Shift one clip's start/end by the given deltas (seconds) and
    re-render just that clip in the background. Poll the job for the
    clip's trim state."""
    job = _get_job(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    clip = next((c for c in job.get("clips", []) if c["clip_id"] == clip_id), None)
    if clip is None:
        raise HTTPException(404, "Clip not found")
    if (clip.get("trim") or {}).get("status") == "rendering":
        return _job_out(job)  # already in flight — polling shows progress
    if clip.get("start") is None or clip.get("end") is None:
        raise HTTPException(
            422, "This clip's range in the source video wasn't recorded, "
                 "so it can't be trimmed.")
    if not job.get("source_path") or not Path(job["source_path"]).exists():
        raise HTTPException(
            422, "The source video is no longer available, so this clip "
                 "can't be re-rendered.")
    if not (OUTPUTS_DIR / job_id / "transcript.json").exists():
        raise HTTPException(
            422, "The job's transcript wasn't kept, so captions can't be "
                 "rebuilt for a trim.")
    new_start = max(0.0, round(float(clip["start"]) + payload.start_delta, 2))
    new_end = round(float(clip["end"]) + payload.end_delta, 2)
    if new_end - new_start < 1.0:
        raise HTTPException(422, "The trimmed clip would be shorter than 1 second.")
    _update_clip(job_id, clip_id, trim={"status": "rendering", "error": None})
    threading.Thread(target=_run_trim, args=(job_id, clip_id, new_start, new_end),
                     daemon=True, name=f"trim-{job_id}-{clip_id}").start()
    return _job_out(_get_job(job_id) or job)


@app.get("/api/jobs/{job_id}/clips/{clip_id}/file")
def clip_file(job_id: str, clip_id: str) -> FileResponse:
    job = _get_job(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    clip = next((c for c in job.get("clips", []) if c["clip_id"] == clip_id), None)
    if clip is None:
        raise HTTPException(404, "Clip not found")
    path = OUTPUTS_DIR / job_id / clip["filename"]
    if not path.exists():
        raise HTTPException(404, "Clip file is missing on disk")
    # Starlette's FileResponse honours Range requests, so the browser's
    # <video> element can seek/stream the preview.
    return FileResponse(path, media_type="video/mp4", filename=clip["filename"])


@app.get("/api/jobs/{job_id}/clips/{clip_id}/thumbnail")
def clip_thumbnail(job_id: str, clip_id: str) -> FileResponse:
    """The clip's auto-generated thumbnail (Series 2), when one exists."""
    job = _get_job(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    clip = next((c for c in job.get("clips", []) if c["clip_id"] == clip_id), None)
    if clip is None:
        raise HTTPException(404, "Clip not found")
    name = clip.get("thumbnail_file")
    if not name:
        raise HTTPException(404, "This clip has no thumbnail")
    path = OUTPUTS_DIR / job_id / name
    if not path.exists():
        raise HTTPException(404, "Thumbnail file is missing on disk")
    return FileResponse(path, media_type="image/jpeg", filename=name)


@app.delete("/api/jobs/{job_id}", status_code=204)
def delete_job(job_id: str) -> None:
    with _store_lock:
        jobs = _load_jobs()
        job = jobs.pop(job_id, None)
        if job is None:
            raise HTTPException(404, "Job not found")
        _save_jobs(jobs)
    # Remove rendered outputs + log. The source is KEPT (uploaded file and,
    # for YouTube jobs, the pipeline's own cached download in temp_work/)
    # following Pack A's cleanup rule: never delete the source video.
    shutil.rmtree(OUTPUTS_DIR / job_id, ignore_errors=True)
    (LOG_DIR / f"{job_id}.log").unlink(missing_ok=True)
