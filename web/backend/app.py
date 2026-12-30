#!/usr/bin/env python3
"""
app.py — FastAPI backend for the Universal Clipper web product (MVP).

Wraps the existing CLI pipeline (pipeline/run_pipeline.py) without importing
its internals: every job is a subprocess call, so the CLI contract stays the
single source of truth.

Why jobs used to run one at a time: the pipeline keeps temp_work/ and
pipeline_state.json next to itself, so two runs of the SAME copy would
corrupt each other's state. Series 4 removes that limit with per-job
isolation: run_pipeline.py resolves every working path from its own
location (WORKSPACE_DIR = the script's parent's parent), so each job
runs a private copy of pipeline/ under data/work/<job_id>/ — its own
temp_work/, its own pipeline_state.json — and a small worker pool
(CLIPPER_MAX_PARALLEL, default 1) runs jobs concurrently without
cross-talk. Per-job output directories (data/outputs/<job_id>/) keep
the rendered clips apart, as before.

Job records live in data/state.sqlite3 (legacy JSON is imported once).

Run:
    uvicorn app:app --host 127.0.0.1 --port 8000   (from web/backend/)
"""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path
from queue import Queue, Empty
from urllib.parse import urlsplit, parse_qs
from typing import Optional

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

import feedback  # Series 6: append-only feedback dataset (ranker training data)
import llm  # Series 2: Gemini-backed AI text (stdlib-only provider layer)
import state_store
import reviewer  # Series 7: reviewer agent (recommends; never renders/publishes)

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
# Series 4: per-job pipeline workspaces (a private copy of pipeline/ plus
# its own temp_work/ + pipeline_state.json per job) and the clients store.
WORK_DIR = DATA_DIR / "work"
CLIENTS_FILE = DATA_DIR / "clients.json"
# Series 8 Step 5: downloaded stock b-roll (Pexels/Pixabay/Coverr) +
# credits.json provenance manifest, shared across jobs (cache hits
# need no network/key). BROLL_LOCAL_DIR is the zero-API route: the
# user drops mp4s into broll_local/<concept>/ and they win over APIs.
BROLL_CACHE_DIR = DATA_DIR / "broll_cache"
BROLL_LOCAL_DIR = DATA_DIR / "broll_local"
for _d in (UPLOADS_DIR, OUTPUTS_DIR, LOG_DIR, WORK_DIR, BROLL_CACHE_DIR,
           BROLL_LOCAL_DIR):
    _d.mkdir(parents=True, exist_ok=True)

MAX_UPLOAD_BYTES = 8 * 1024 ** 3
_instance_lock = state_store.claim_instance(DATA_DIR)

def _flag(name: str) -> bool:
    return os.getenv(name, "").lower() in ("1", "true", "yes", "on")

def _browser_origins():
    public = os.getenv("CLIPPER_PUBLIC_ORIGIN", "").strip().rstrip("/")
    password = os.getenv("CLIPPER_ADMIN_PASSWORD", "")
    if (_flag("CLIPPER_REQUIRE_AUTH") or public or password) and not password.strip():
        raise RuntimeError("Set CLIPPER_ADMIN_PASSWORD for protected or remote deployments")
    if len(password) > 500:
        raise RuntimeError("CLIPPER_ADMIN_PASSWORD exceeds the login limit of 500 characters")
    if public:
        parsed = urlsplit(public)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.path or parsed.query or parsed.fragment
                or "*" in public or any(c.isspace() for c in public)):
            raise RuntimeError("CLIPPER_PUBLIC_ORIGIN must be one exact browser origin")
        # Accessing port also validates its range.
        port = parsed.port
        host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
        default = 443 if parsed.scheme == "https" else 80
        return [f"{parsed.scheme}://{host}" + (f":{port}" if port and port != default else "")]
    if _flag("CLIPPER_REQUIRE_AUTH"):
        return []
    return ["http://localhost:5173", "http://127.0.0.1:5173",
            "http://localhost:8000", "http://127.0.0.1:8000"]


_BROWSER_ORIGINS = _browser_origins()


def _validated_youtube_url(value: str, *, channel: bool = False) -> str:
    """Only explicit HTTPS YouTube URLs; no userinfo, ports or other hosts."""
    value = value.strip()
    try:
        parsed = urlsplit(value)
        allowed = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}
        if (parsed.scheme != "https" or parsed.hostname not in allowed
                or parsed.username is not None or parsed.password is not None
                or parsed.port is not None or any(ord(c) < 33 for c in value)):
            raise ValueError
        path = parsed.path.rstrip("/")
        if channel:
            if parsed.hostname == "youtu.be" or not re.fullmatch(
                    r"/(?:@[\w.-]+|(?:channel|c|user)/[\w.-]+)(?:/videos|/streams)?", path):
                raise ValueError
            return f"https://www.youtube.com{path}"
        if parsed.hostname == "youtu.be":
            vid = path.lstrip("/")
        elif path == "/watch":
            vid = parse_qs(parsed.query).get("v", [""])[0]
        else:
            match = re.fullmatch(r"/(?:shorts|live|embed)/([A-Za-z0-9_-]{11})", path)
            vid = match.group(1) if match else ""
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
            raise ValueError
        return f"https://www.youtube.com/watch?v={vid}"
    except ValueError:
        raise HTTPException(422, "Provide a valid HTTPS YouTube URL")

def _check_disk_space(extra_bytes: int = 0) -> None:
    try:
        reserve = max(0, int(os.getenv("CLIPPER_MIN_FREE_BYTES", str(5 * 1024**3))))
    except ValueError:
        reserve = 5 * 1024**3
    if shutil.disk_usage(DATA_DIR).free < reserve + extra_bytes:
        raise HTTPException(507, "Insufficient disk space; free storage before starting a job.")


# ── Schemas ──────────────────────────────────────────────────────────────────
class JobOptions(BaseModel):
    num_clips: int = Field(default=7, ge=1, le=25)
    language: Optional[str] = Field(default=None, description="en, hi, or null for auto-detect")
    # Factory default: medium is the quality model that fits the
    # 4 GB RTX 3050; small is the fallback; large-v3 is never the
    # default on this GPU (VRAM guard warns when it is picked).
    model: str = Field(default="medium", pattern="^(tiny|base|small|medium|large-v3)$")
    # Series 2 caption look — the defaults reproduce pre-Series-2 renders.
    caption_template: str = Field(default="classic", pattern="^(classic|bold|minimal)$")
    brand_color: Optional[str] = Field(
        default=None, pattern="^#?[0-9a-fA-F]{6}$",
        description="Caption highlight (brand) colour, hex #RRGGBB")
    # Series 3 performance-insight bias — strictly opt-in. When True (and
    # the insights qualify), the run passes --insight-boost <pattern> to
    # the pipeline. Automation never happens by default.
    use_insights: bool = False
    # Series 5 smart scene detection. `focus` steers candidate ranking
    # (mixed = the pipeline's own scores, untouched). `selection_mode`:
    # "review" (the default for hand-created jobs) pauses the job after
    # scoring so the user picks which candidates get rendered; "auto" is
    # today's end-to-end behaviour. Records created before Series 5 have
    # no selection_mode key and are treated as "auto" (see _run_job).
    focus: str = Field(default="mixed", pattern="^(mixed|comedy|educational)$")
    selection_mode: str = Field(default="review", pattern="^(review|auto)$")
    # Series 7 reviewer agent — review-mode jobs only. "assist"
    # (default): verdicts shown, high-confidence approves pre-ticked,
    # human confirms. "auto": deliberate opt-in — same pause, agent
    # picks pre-selected, but rendering STILL needs the human's
    # Render click. "off": no agent call. The agent NEVER renders
    # or publishes by itself in any mode. Monitor/live jobs store
    # "off" explicitly and never pause for review anyway.
    review_agent: str = Field(default="assist",
                              pattern="^(off|assist|auto)$")
    # Series 8 interactive clips — strictly opt-in per job, default off
    # (automation never enables them). caption_emoji only takes effect
    # together with caption_emphasis.
    punch_in: bool = False
    caption_emphasis: bool = False
    caption_emoji: bool = False
    # Series 8 Steps 2+3 — same opt-in rule. cta_text only takes
    # effect together with cta_card (renderer caps it at 40 chars).
    sfx: bool = False
    hook_overlay: bool = False
    progress_bar: bool = False
    cta_card: bool = False
    cta_text: str = Field(default="Follow for more", max_length=40)
    # Series 8 Step 4 thumbnail design. "classic" is the Series 2
    # frame+title thumbnail, unchanged; "bold" is the face-forward
    # design with scrim, brand pill and border.
    thumbnail_style: str = Field(default="classic",
                                 pattern="^(classic|bold)$")
    # Series 8 Step 5 — b-roll stock overlays (local folder first,
    # then Pexels > Pixabay > Coverr; keys only from their env vars)
    # and split-screen layout. Same
    # opt-in rule: default off / standard, automation never enables.
    broll: bool = False
    layout: str = Field(default="standard", pattern="^(standard|full|face|split)$")


class JobCreate(BaseModel):
    source_type: str = Field(pattern="^(youtube|upload)$")
    url: Optional[str] = None
    options: JobOptions = JobOptions()
    # Series 4: the client (workspace) this job belongs to, if any.
    # Null = personal / unassigned.
    client_id: Optional[str] = None


class PublishRequest(BaseModel):
    platform: str = Field(pattern="^(youtube|instagram)$")
    confirm_retry_unknown: bool = False
    attempt_id: Optional[str] = None
    existing_provider_id: Optional[str] = Field(default=None, max_length=64)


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
    retry_confirmation_required: bool = False
    attempt_id: Optional[str] = None
    provider_id: Optional[str] = None


class ApprovalState(BaseModel):
    """Factory P0: mandatory human approval, enforced by the backend.

    status: pending (default, incl. clips from older records) |
    approved | rejected. Only an explicit human decision endpoint
    changes it — the reviewer agent, monitors and auto mode never
    touch it. Publishing requires status == "approved"; a trim
    re-render resets it to pending (the approved artefact changed).
    decided_at is the epoch time of the human decision."""
    status: str = "pending"
    decided_at: Optional[float] = None


class ApprovalRequest(BaseModel):
    decision: str = Field(pattern="^(approved|rejected|pending)$")


class BulkApprovalRequest(BaseModel):
    # Bulk approval exists only as this explicit user-triggered call.
    clip_ids: list[str] = Field(min_length=1)
    decision: str = Field(pattern="^(approved|rejected|pending)$")


class RejectDeleteAllOut(BaseModel):
    """Result of the explicit per-job 'reject & delete all clips' call.
    Published clips are never deleted (their history/URLs stay);
    clips mid-publish are skipped too. Both counts are reported."""
    job: "JobOut"
    deleted: int
    skipped_published: int
    skipped_publishing: int


class ClipStats(BaseModel):
    """Series 3: YouTube performance of a published clip, fetched via
    pipeline/fetch_stats.py's mechanism (stored OAuth token + Data API)."""
    views: int = 0
    likes: Optional[int] = None
    comments: Optional[int] = None
    fetched_at: float = 0.0


class RubricScores(BaseModel):
    """Series 6: the LLM's standalone-short rubric for one candidate —
    each axis 0-100 or null when the model didn't grade it.
    hook = first-3-seconds pull; standalone = makes sense without the
    full video; payoff = satisfying peak/ending; replay = would
    rewatch/share."""
    hook: Optional[int] = None
    standalone: Optional[int] = None
    payoff: Optional[int] = None
    replay: Optional[int] = None


class CandidateTags(BaseModel):
    """Series 5: the LLM's scene classification for one candidate/clip.
    Series 6: may also carry the rubric grades (same batched call)."""
    category: str  # comedy | emotional | shocking | insightful | general
    score: int     # 0-100 — how strongly it fits its category
    reason: str = ""
    rubric: Optional[RubricScores] = None


class CandidateSignals(BaseModel):
    """Series 5: non-LLM signals for one review candidate."""
    # Reaction-spike heuristic over the audio loudness envelope (a sharp
    # rise after a brief dip, late in the candidate). It is a loudness
    # pattern, NOT laughter detection. Null when no audio track was
    # available to judge.
    reaction: Optional[bool] = None
    # Max YouTube most-replayed heat overlapping the range (0-1); null
    # when the platform exposed no heatmap for this video.
    replay_heat: Optional[float] = None
    # Series 6 visual signals (pipeline --visual-signals): scene cuts
    # per minute inside the range, and a 0-100 face-expression-energy
    # heuristic (landmark geometry — NOT emotion recognition). Null
    # when the signal was unavailable for this candidate.
    scene_cuts_per_min: Optional[float] = None
    expression: Optional[float] = None


class AgentVerdict(BaseModel):
    """Series 7: the reviewer agent's verdict for one candidate.
    confidence is approval confidence (0-1: how sure the agent is
    the candidate IS worth rendering). gate: "approve" (>= 0.80,
    pre-ticked), "reject" (<= 0.30), or "needs_your_eye" (middle,
    unticked and flagged). The agent only recommends — rendering
    and publishing always stay on the human's click."""
    verdict: str  # approve | reject
    confidence: float
    reason: str = ""
    suggested_rank: Optional[int] = None
    gate: str  # approve | reject | needs_your_eye
    needs_your_eye: bool = False
    pre_selected: bool = False


class SubScores(BaseModel):
    """Factory P1: deterministic podcast sub-scores from the scorer
    (pipeline/score_clips.py), each 0-100. Explanatory only — the
    composite score and ranking are unchanged. Null on records scored
    before P1."""
    hook: int
    emotion: int
    clarity: int
    shareability: int


class CandidateOut(BaseModel):
    """Series 5: one scored candidate of a job paused in review mode."""
    candidate_id: str
    start: float
    end: float
    duration: float
    hook_title: str
    base_score: float  # pipeline hook score on the 0-100 scale
    excerpt: str = ""  # first ~200 chars actually spoken in the range
    tags: Optional[CandidateTags] = None
    signals: CandidateSignals = CandidateSignals()
    final_score: float = 0.0  # focus-reweighted — drives ordering
    # Series 7: reviewer verdict, or null when the agent is off,
    # unconfigured, errored, or skipped this candidate.
    agent: Optional[AgentVerdict] = None
    # Factory P1: scorer sub-scores + cached keyframe URLs (start/mid/
    # end frames; empty until the keyframes endpoint extracts them).
    sub_scores: Optional[SubScores] = None
    keyframes: list[str] = []


class SelectRequest(BaseModel):
    candidate_ids: list[str] = Field(min_length=1)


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
    # Series 3: YouTube stats for this clip once published + refreshed.
    stats: Optional[ClipStats] = None
    # Series 5: scene tags of this clip's source candidate (auto mode
    # tags the final clips after the run; null when untagged).
    tags: Optional[CandidateTags] = None
    # Factory P0: human approval state (pending until the user decides).
    approval: ApprovalState = ApprovalState()
    # Factory P1: scorer sub-scores of the source candidate (null on
    # pre-P1 records) + cached keyframe URLs (empty until extracted
    # via GET .../clips/{clip_id}/keyframes).
    sub_scores: Optional[SubScores] = None
    keyframes: list[str] = []


class JobOut(BaseModel):
    source_title: Optional[str] = None
    source_channel: Optional[str] = None
    source_duration: Optional[float] = None
    id: str
    source_type: str
    source: str
    status: str  # queued | running | awaiting_selection | done | failed
    # Pause/resume: pause_requested is the user's click; paused is True
    # only once work has actually stopped (queued jobs stop at once,
    # running jobs stop at the next stage boundary — a Whisper/FFmpeg
    # stage already running finishes first).
    pause_requested: bool = False
    paused: bool = False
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
    # Series 3: where this job came from — {"type": "monitor", ...} for
    # channel-monitor jobs, {"type": "live", ...} for live-session
    # windows, null for jobs the user created by hand.
    origin: Optional[dict] = None
    # Series 3: last stats-refresh outcome for this job —
    # idle | done | not_configured | no_published_clips | failed.
    stats_status: Optional[str] = None
    stats_message: Optional[str] = None
    # Series 4: the client (workspace) this job belongs to. client_id is
    # what's stored; client_name is resolved at read time (null when the
    # job is unassigned or the client was deleted).
    client_id: Optional[str] = None
    client_name: Optional[str] = None
    # Series 5: review-mode candidates — populated while the job is
    # awaiting_selection, empty otherwise. ai_status is the scene-tagging
    # outcome (generating | ready | not_configured | failed).
    # selection_mode_effective records the mode that actually ran:
    # "review" | "auto", or "auto (two-pass)" when a review request fell
    # back because the run took the two-pass path (which cannot split).
    candidates: list[CandidateOut] = []
    ai_status: Optional[str] = None
    # Series 8 Step 5: b-roll fetch outcome — ready | not_configured |
    # failed, or null when b-roll was off / not attempted yet.
    broll_status: Optional[str] = None
    broll_message: Optional[str] = None
    selection_mode_effective: Optional[str] = None
    # Series 7: reviewer-agent outcome for the review pause —
    # ok | not_configured | error | off, or null when it never ran
    # (auto/monitor/live jobs, pre-Series-7 records).
    agent_status: Optional[str] = None


RejectDeleteAllOut.model_rebuild()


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
    if status == "awaiting_selection":
        return 2  # Series 5: paused after Scoring, before Rendering
    if not raw_label:
        return 0 if status == "running" else -1
    label = raw_label.lower()
    # Before the "complete" check: the review pause label is "Scoring
    # complete — awaiting selection", which is step 2, not finished.
    if "awaiting selection" in label:
        return 2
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
_DOWNLOAD_PCT_RE = re.compile(r"\[download\]\s+([\d.]+)% of")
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

    Steps with a trustworthy signal:
      · Ingesting — yt-dlp prints "[download] N% of <size>" lines.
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
    if step_index == 0:  # Ingesting (yt-dlp download)
        matches = _DOWNLOAD_PCT_RE.findall(tail)
        if matches:
            return max(0.0, min(100.0, float(matches[-1])))
    elif step_index == 1:  # Transcribing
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
# One order for compound operations spanning clients, monitors and jobs.
_store_lock = threading.RLock()


def _load_jobs() -> dict[str, dict]:
    return state_store.load(JOBS_FILE)


def _save_jobs(jobs: dict[str, dict]) -> None:
    state_store.save(JOBS_FILE, jobs)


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


# ── Clients store (Series 4 workspaces) ──────────────────────────────────────
# A "client" is just an organising label — the brand/channel owner whose
# work this is — with per-client defaults for the caption look. It is NOT
# an account: no client logins, no registration. Jobs and monitors carry
# a nullable client_id; null means personal / unassigned.
_clients_lock = _store_lock


class ClientCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    default_caption_template: str = Field(
        default="classic", pattern="^(classic|bold|minimal)$")
    default_brand_color: Optional[str] = Field(
        default=None, pattern="^#?[0-9a-fA-F]{6}$")
    notes: str = Field(default="", max_length=2000)


class ClientUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    default_caption_template: Optional[str] = Field(
        default=None, pattern="^(classic|bold|minimal)$")
    default_brand_color: Optional[str] = Field(
        default=None, pattern="^#?[0-9a-fA-F]{6}$")
    notes: Optional[str] = Field(default=None, max_length=2000)


class ClientOut(BaseModel):
    id: str
    name: str
    default_caption_template: str = "classic"
    default_brand_color: Optional[str] = None
    notes: str = ""
    created_at: float
    job_count: int = 0


def _load_clients() -> dict[str, dict]:
    return state_store.load(CLIENTS_FILE)


def _save_clients(clients: dict[str, dict]) -> None:
    state_store.save(CLIENTS_FILE, clients)


def _get_client(client_id: Optional[str]) -> Optional[dict]:
    if not client_id:
        return None
    with _clients_lock:
        return _load_clients().get(client_id)


def _clients_map() -> dict[str, dict]:
    with _clients_lock:
        return _load_clients()


def _client_out(client: dict, clients_jobs: Optional[list] = None) -> ClientOut:
    data = {k: client[k] for k in ClientOut.model_fields if k in client}
    if clients_jobs is None:
        with _store_lock:
            clients_jobs = list(_load_jobs().values())
    data["job_count"] = sum(1 for j in clients_jobs
                            if j.get("client_id") == client["id"])
    return ClientOut(**data)


PUBLISH_PLATFORMS = ("youtube", "instagram")


def _safe_log(value: str) -> str:
    # Drop whole sensitive lines, including signed URLs and request headers.
    return chr(10).join(
        line for line in value.splitlines()
        if not re.search(r"(?i)authorization|cookie|bearer|password|secret|token|api[_ -]?key|https?://", line))


def _failure_message(value: str) -> str:
    clean = [line.strip() for line in _safe_log(value).splitlines()
             if line.strip() and not line.lstrip().startswith(('Traceback ', 'File "', '^'))]
    return (clean[-1][:700] if clean else "No safe diagnostic text was recorded. Check the backend console.")


def _clean_sub_scores(value) -> Optional[dict]:
    """Factory P1: sanitise a scorer sub_scores dict from disk/JSON —
    all four axes present, ints clamped 0-100 — or None when absent or
    malformed (pre-P1 records, hand-edited files). Never raises."""
    if not isinstance(value, dict):
        return None
    out = {}
    for axis in ("hook", "emotion", "clarity", "shareability"):
        try:
            out[axis] = int(round(max(0.0, min(100.0, float(value[axis])))))
        except (KeyError, TypeError, ValueError):
            return None
    return out


# ── Factory P1: reviewer keyframes ──────────────────────────────────────────
# Three frames (start/mid/end) per clip or review candidate, extracted
# lazily by the keyframes endpoints with the same ffmpeg frame grab the
# thumbnails use, cached on disk beside the clip (clips) or in the job
# output dir (candidates, whose source is the job's source video).
# Fail-soft: any failure yields an empty list, never a broken job.
KEYFRAME_FRACTIONS = (0.05, 0.5, 0.95)  # start / mid / end (end < EOF)


def _keyframe_paths(job_id: str, kind: str, ident: str,
                    clip: Optional[dict] = None) -> list:
    """Cache file paths for one clip's/candidate's 3 keyframes."""
    out_dir = OUTPUTS_DIR / job_id
    if kind == "clips":
        stem = Path((clip or {}).get("filename") or f"clip{ident}").stem
        return [out_dir / f"{stem}_kf{i}.jpg" for i in range(3)]
    return [out_dir / f"cand{ident}_kf{i}.jpg" for i in range(3)]


def _keyframe_urls(job_id: str, kind: str, ident: str,
                   clip: Optional[dict] = None) -> list:
    """URLs of the keyframes already cached on disk (no extraction —
    job reads stay side-effect free). Empty until the keyframes
    endpoint has run."""
    paths = _keyframe_paths(job_id, kind, ident, clip)
    return [f"/api/jobs/{job_id}/{kind}/{ident}/keyframes/{i}"
            for i, p in enumerate(paths)
            if p.is_file() and p.stat().st_size > 0]


def _extract_keyframes(job_id: str, kind: str, ident: str,
                       source: Optional[Path], start: float,
                       duration: float,
                       clip: Optional[dict] = None) -> list:
    """Extract (or reuse cached) start/mid/end frames from `source`
    at start + fraction*duration. Returns keyframe URLs; [] on ANY
    failure (missing source/ffmpeg, bad duration, decode error).
    A cache older than the source file is stale (trim re-render)
    and is re-extracted."""
    try:
        if source is None or not Path(source).is_file() or duration <= 0:
            return []
        paths = _keyframe_paths(job_id, kind, ident, clip)
        paths[0].parent.mkdir(parents=True, exist_ok=True)
        source_mtime = Path(source).stat().st_mtime
        ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
        for path, frac in zip(paths, KEYFRAME_FRACTIONS):
            if (path.is_file() and path.stat().st_size > 0
                    and path.stat().st_mtime >= source_mtime):
                continue  # fresh cache hit
            at = max(0.0, start + duration * frac)
            proc = subprocess.run(
                [ffmpeg, "-y", "-ss", f"{at:.2f}", "-i", str(source),
                 "-frames:v", "1", "-q:v", "3", str(path)],
                capture_output=True, timeout=60)
            if proc.returncode != 0 or not path.is_file() \
                    or path.stat().st_size == 0:
                path.unlink(missing_ok=True)
        return _keyframe_urls(job_id, kind, ident, clip)
    except Exception:
        return []


def _job_out(job: dict, clients: Optional[dict] = None) -> JobOut:
    data = {k: job[k] for k in JobOut.model_fields if k in job}
    # Series 4: resolve the workspace name (the id is what's stored).
    if job.get("client_id"):
        if clients is None:
            clients = _clients_map()
        client = clients.get(job["client_id"])
        data["client_name"] = client.get("name") if client else None
    else:
        data["client_name"] = None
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
        clip["approval"] = clip.get("approval") or ApprovalState().model_dump()
        clip["trim"] = clip.get("trim") or TrimState().model_dump()
        clip["stats"] = clip.get("stats") or None
        # Series 5: scene tags ride along when present.
        clip["tags"] = clip.get("tags") or None
        thumb = clip.get("thumbnail_file")
        clip["thumbnail_url"] = (
            f"/api/jobs/{job['id']}/clips/{clip['clip_id']}/thumbnail"
            if thumb else None)
        # Factory P1: sub-scores (sanitised; null pre-P1) + URLs of
        # any keyframes already cached on disk.
        clip["sub_scores"] = _clean_sub_scores(clip.get("sub_scores"))
        clip["keyframes"] = _keyframe_urls(
            job["id"], "clips", clip["clip_id"], clip)
    for cand in data.get("candidates", []):
        cand["sub_scores"] = _clean_sub_scores(cand.get("sub_scores"))
        cand["keyframes"] = _keyframe_urls(
            job["id"], "candidates", cand["candidate_id"])
    if data.get("error"):
        data["error"] = _failure_message(data["error"])
    for clip in data.get("clips", []):
        for state in [clip["trim"], clip["ai_text"], *clip["publish"].values()]:
            if state.get("error"):
                state["error"] = _failure_message(state["error"])
    return JobOut(**data)


# ── Pipeline execution (Series 4: worker pool + per-job workspaces) ─────────
_job_queue: Queue = Queue()


def _initial_max_parallel() -> int:
    # Factory P0: ONE GPU-heavy job at a time by default — two Whisper
    # medium loads collide on the 4 GB RTX 3050. Raising the pool is
    # an explicit opt-in via CLIPPER_MAX_PARALLEL.
    try:
        return max(1, int(os.environ.get("CLIPPER_MAX_PARALLEL", "1")))
    except ValueError:
        return 1


# The pool gate: a dispatcher thread hands queued jobs to per-job threads,
# and at most _pool_limit of them run the pipeline at once. The limit is a
# plain module global (initialised from CLIPPER_MAX_PARALLEL) so it can be
# adjusted at runtime — the smoke test uses that to prove both the
# parallel and the sequential behaviour in one process.
_pool_cond = threading.Condition()
_pool_active = 0
_pool_limit = _initial_max_parallel()


def _set_pool_limit(n: int) -> None:
    global _pool_limit
    with _pool_cond:
        _pool_limit = max(1, int(n))
        _pool_cond.notify_all()


def _run_scheduled(job_id: str, target, args: tuple) -> None:
    global _pool_active
    try:
        if _get_job(job_id) is not None:
            if target is not _run_job:
                _check_disk_space()
            target(job_id, *args)
    except Exception as exc:
        traceback.print_exc()
        if target is _run_trim:
            _update_clip(job_id, args[0], trim={"status": "failed", "error": str(exc)})
        else:
            _update_job(job_id, status="failed", error=f"Worker failed: {exc}",
                        finished_at=time.time(), selection_rendering=False)
    finally:
        with _pool_cond:
            _pool_active -= 1
            _pool_cond.notify_all()


def _schedule_render(job_id: str, target, *args) -> None:
    _job_queue.put((job_id, target, args))


_dispatch_failures = 0


def _dispatcher_loop() -> None:
    """Allocate a slot BEFORE creating a worker thread. Paused queued jobs
    are rotated rather than consuming a worker or spawning waiting threads."""
    global _pool_active, _dispatch_failures
    while True:
        with _pool_cond:
            while _pool_active >= _pool_limit:
                _pool_cond.wait()
        try:
            item = _job_queue.get(timeout=0.25)
        except Empty:
            continue
        try:
            job_id, target, args = (item, _run_job, ()) if isinstance(item, str) else item
            job = _get_job(job_id)
            if job is None:
                continue
            if job.get("pause_requested"):
                _job_queue.put(item)
                time.sleep(0.1)
                continue
            with _pool_cond:
                _pool_active += 1
            try:
                threading.Thread(target=_run_scheduled, args=(job_id, target, args),
                                 daemon=True, name=f"job-{job_id}").start()
            except BaseException:
                with _pool_cond:
                    _pool_active -= 1
                    _pool_cond.notify_all()
                raise
            _dispatch_failures = 0
        except Exception:
            # Lookup and thread creation occur before work starts. Preserve
            # the original item and give other queued work a chance to run.
            traceback.print_exc()
            _dispatch_failures += 1
            _job_queue.put(item)
            time.sleep(min(2.0, 0.05 * 2 ** min(_dispatch_failures, 6)))
        finally:
            _job_queue.task_done()


# ── Per-job workspaces ───────────────────────────────────────────────────────
# run_pipeline.py resolves ALL of its working paths from its own location
# (WORKSPACE_DIR = Path(__file__).parent.parent): temp_work/,
# pipeline_state.json and cookies.txt live next to the pipeline copy, and
# run_step() runs the child scripts with cwd=WORKSPACE_DIR. The one
# CWD-relative path in the children — render_clips.py's temp ASS file
# (./temp_work/_temp_clip{idx}.ass) — therefore also lands inside the
# workspace of whichever copy launched it. So a private copy of the
# (228 KB) pipeline/ tree per job is a complete isolation boundary: no
# shared state file, no shared temp_work, no shared ASS temp.
def _job_workdir(job_id: str) -> Path:
    return WORK_DIR / job_id


def _job_state_file(job_id: str) -> Path:
    return _job_workdir(job_id) / "pipeline_state.json"


def _job_temp_dir(job_id: str) -> Path:
    return _job_workdir(job_id) / "temp_work"


def _prepare_workdir(job_id: str) -> Path:
    workdir = _job_workdir(job_id)
    _job_temp_dir(job_id).mkdir(parents=True, exist_ok=True)
    return workdir


def _job_pipeline_script(job_id: str, workdir: Path) -> Path:
    """The pipeline entry point for one job: its private copy, or the
    CLIPPER_PIPELINE_SCRIPT override (a test hook — the smoke test
    substitutes a tiny fake pipeline; never set in real use)."""
    override = os.environ.get("CLIPPER_PIPELINE_SCRIPT")
    if override:
        return Path(override)
    dest = workdir / "pipeline"
    script = dest / "run_pipeline.py"
    # Refresh a stale private copy when the repo pipeline changed
    # (e.g. pause support): an old copy would silently ignore new
    # backend/pipeline contracts for this job forever.
    stale = script.exists() and (
        script.read_bytes()
        != (REPO_ROOT / "pipeline" / "run_pipeline.py").read_bytes())
    if not script.exists() or stale:
        shutil.copytree(REPO_ROOT / "pipeline", dest, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__"))
        # yt-dlp's optional cookies live at the workspace root.
        cookies = REPO_ROOT / "cookies.txt"
        if cookies.exists():
            shutil.copyfile(cookies, workdir / "cookies.txt")
    return script


# Renders of the SAME job still serialise: render_clips.py writes its
# temp ASS to a fixed name (./temp_work/_temp_clip{idx}.ass, idx always 1
# for a trim's single-clip JSON), so a pipeline run and a trim — or two
# trims — of one job must not overlap. Different jobs render in parallel
# freely: each has its own workdir, hence its own ASS temp path. (This
# replaces the old single global render lock.)
_render_locks: dict[str, threading.Lock] = {}
_render_locks_guard = threading.Lock()


def _render_lock_for(job_id: str) -> threading.Lock:
    with _render_locks_guard:
        return _render_locks.setdefault(job_id, threading.Lock())


# ── Pause / resume (user request 2026-12-21) ────────────────────────────────
# The user's Pause click sets pause_requested on the record AND drops a
# flag file in the job workspace. The pipeline honours the flag only
# between stages (before ingest / transcribe / score / render), so a
# Whisper or FFmpeg stage already running finishes first — freezing it
# mid-flight is not safe. While paused no stage subprocess exists, so
# GPU/VRAM is free; a running-but-paused job keeps its pool slot (the
# next job waits — two GPU jobs must never overlap), while a job paused
# in the queue holds before taking a slot at all.
def _pause_flag_path(job_id: str) -> Path:
    return _job_workdir(job_id) / "pause.flag"


def _set_pause_flag(job_id: str, on: bool) -> None:
    path = _pause_flag_path(job_id)
    try:
        if on:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("paused\n", encoding="utf-8")
        else:
            path.unlink(missing_ok=True)
    except OSError:
        pass  # the record flag still drives queued/selection waits


def _wait_while_paused(job_id: str) -> bool:
    """Block while the user has this job paused. False if it was
    deleted meanwhile. Used for queued jobs (before the pool slot) and
    between selection-render clips; the main pipeline waits itself via
    the flag file."""
    announced = False
    while True:
        job = _get_job(job_id)
        if job is None:
            return False
        if not job.get("pause_requested"):
            if announced:
                _update_job(job_id, paused=False)
            return True
        if not announced:
            _update_job(job_id, paused=True,
                        step="Paused — resume when ready")
            announced = True
        time.sleep(1)

# ── Running-process registry: Delete/Cancel must stop the work ─────────────
# Incident (2026-12-15): deleting a running job removed its record and
# files but left the pipeline process alive in the background, still
# eating GPU for over two hours — there was no registry of running
# processes at all. Every long-running subprocess tied to a job (the
# pipeline itself, review-selection renders, trim re-renders, publish
# uploads) now registers here, spawned in its OWN process group, so the
# user's explicit Delete click can kill the whole tree (pipeline +
# ffmpeg/yt-dlp/Whisper children). Nothing else ever kills from this
# registry: no auto-cancel, no watchdog — only the user's own click.
_job_processes: dict[str, set[subprocess.Popen]] = {}
_job_processes_lock = threading.Lock()


def _process_group_kwargs() -> dict:
    """Spawn kwargs putting a child in its own process group, so the
    whole tree can be signalled at once on cancel."""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _register_job_process(job_id: str, proc: subprocess.Popen) -> None:
    with _job_processes_lock:
        _job_processes.setdefault(job_id, set()).add(proc)


def _unregister_job_process(job_id: str, proc: subprocess.Popen) -> None:
    with _job_processes_lock:
        procs = _job_processes.get(job_id)
        if procs is not None:
            procs.discard(proc)
            if not procs:
                _job_processes.pop(job_id, None)


def _kill_process_tree(proc: subprocess.Popen) -> None:
    """Kill proc AND its children, waiting briefly for exit so file
    locks (Windows) release before the caller deletes the job's files.
    Best-effort: never raises."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        # taskkill /T walks the tree; /F because a busy Whisper/ffmpeg
        # child will not honour a polite close.
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True, timeout=15)
        except Exception:
            try:
                proc.kill()
            except OSError:
                pass
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.terminate()
            except OSError:
                pass
        try:
            proc.wait(timeout=5)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.kill()
            except OSError:
                pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception:
            pass


def _kill_job_processes(job_id: str) -> int:
    """Kill every live process registered for a job. Returns how many
    were actually running. Called ONLY from delete_job (the user's
    explicit Delete/Cancel click)."""
    with _job_processes_lock:
        procs = list(_job_processes.pop(job_id, ()))
    live = [proc for proc in procs if proc.poll() is None]
    for proc in live:
        _kill_process_tree(proc)
    return len(live)


def _run_registered(job_id: str, cmd: list, timeout=None,
                    **kwargs) -> subprocess.CompletedProcess:
    """subprocess.run equivalent for job-tied renders/uploads: the
    process is registered (own process group) so deleting the job
    kills it mid-flight, and a timeout kills the whole tree instead
    of only the direct child (which is all subprocess.run does)."""
    if kwargs.pop("capture_output", False):
        kwargs.setdefault("stdout", subprocess.PIPE)
        kwargs.setdefault("stderr", subprocess.PIPE)
    proc = subprocess.Popen(cmd, **_process_group_kwargs(), **kwargs)
    _register_job_process(job_id, proc)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_process_tree(proc)
        stdout, stderr = proc.communicate()
        raise subprocess.TimeoutExpired(
            cmd, timeout, output=stdout, stderr=stderr)
    finally:
        _unregister_job_process(job_id, proc)
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)



def _read_pipeline_step(job_id: str) -> Optional[str]:
    """Live step name from THIS job's own pipeline state file."""
    try:
        state = json.loads(_job_state_file(job_id).read_text(encoding="utf-8"))
        if state.get("status") == "running":
            return state.get("step_name")
    except (OSError, json.JSONDecodeError):
        pass
    return None


def _collect_clips(job_id: str) -> list[dict]:
    """Build the clip list for a finished job from render_summary.json.

    Hook titles come from the scored-clips JSON the pipeline keeps in
    the job's own temp_work/ ({stem}_clips.json); if it is gone, fall
    back to 'Clip N'.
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
    sub_scores: dict[int, dict] = {}
    rendered = summary.get("clips", [])
    if rendered:
        stem = rendered[0]["filename"].split("_clip")[0]
        scored_path = _job_temp_dir(job_id) / f"{stem}_clips.json"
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
                cleaned = _clean_sub_scores(c.get("sub_scores"))
                if cleaned is not None:
                    sub_scores[i] = cleaned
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
            "sub_scores": sub_scores.get(idx),
        })
    return clips


def _snapshot_run_data(job_id: str, stem: str) -> None:
    """Copy one pipeline run's JSONs into the job's output dir and record
    where the source video lives + its title.

    The job's temp_work/ is scratch space, so anything needed later —
    the scored clips (ranges), the word transcript (AI-text excerpts,
    trim caption rebuilds, Series 5 candidate excerpts + selection
    renders) — is snapshotted into the job's durable output directory.
    Best effort throughout: a missing file simply disables the feature
    that needed it, and that feature says so cleanly when used.
    """
    job = _get_job(job_id)
    if job is None:
        return
    out_dir = OUTPUTS_DIR / job_id
    temp_dir = _job_temp_dir(job_id)
    for name, dest_name in ((f"{stem}_clips.json", "scored_clips.json"),
                            (f"{stem}_transcript.json", "transcript.json")):
        src = temp_dir / name
        if src.exists():
            try:
                shutil.copyfile(src, out_dir / dest_name)
            except OSError:
                pass
    updates: dict = {}
    if not job.get("source_path"):
        # Non-two-pass YouTube jobs: the default cleanup keeps the
        # downloaded mp4 in the job's temp_work/ under the video stem.
        # Two-pass jobs have no single source file (only per-clip
        # sections), so their source_path stays unset and trim reports
        # unavailable.
        candidate = temp_dir / f"{stem}.mp4"
        if candidate.exists():
            updates["source_path"] = str(candidate)
    if not job.get("source_title"):
        try:
            state = json.loads(_job_state_file(job_id).read_text(encoding="utf-8"))
            if state.get("video_title"):
                updates["source_title"] = (job.get("source") if job.get("source_type") == "upload"
                                           else state["video_title"])
            updates["source_channel"] = state.get("source_channel")
            updates["source_duration"] = state.get("source_duration")
            if not updates["source_duration"] and job.get("source_path"):
                updates["source_duration"] = _probe_duration(Path(job["source_path"]))
        except (OSError, json.JSONDecodeError):
            pass
    if updates:
        _update_job(job_id, **updates)


def _persist_job_data(job_id: str) -> None:
    """Series 2: snapshot a FINISHED job's run data (see
    _snapshot_run_data). The stem comes from the first rendered clip's
    filename. Jobs that rendered nothing have nothing to snapshot."""
    job = _get_job(job_id)
    if job is None or not job.get("clips"):
        return
    stem = job["clips"][0]["filename"].split("_clip")[0]
    _snapshot_run_data(job_id, stem)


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


# ── Thumbnail v2 "bold" (Series 8 Step 4, opt-in) ──────────────────────────
# Face-forward frame (largest detected face across ~6 sampled frames,
# slight zoom toward it, face in the upper two-thirds), dark gradient
# scrim, hook shortened to <=5 words in very large type on a brand-colour
# pill in the bottom third (clear of the right-edge buttons zone and
# the bottom UI zone), thin brand border. No face / no detector → the
# classic 40% frame with the same bold treatment. Fonts are bundle-free:
# first bold font found wins (Arial Black on Windows is the design
# target; DejaVu/Liberation/Noto/Lato on Linux), else Pillow's default.
_THUMB_BOLD_FONT_CANDIDATES = (
    "C:/Windows/Fonts/ariblk.ttf",       # Arial Black (Windows)
    "C:/Windows/Fonts/arialbd.ttf",      # Arial Bold (Windows)
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Black.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/lato/Lato-Black.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
)
_EMOJI_FONT_CANDIDATES = (
    "C:/Windows/Fonts/seguiemj.ttf",     # Segoe UI Emoji (Windows)
    "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",
    "/System/Library/Fonts/Apple Color Emoji.ttc",
)


def _thumb_bold_font(size: int):
    from PIL import ImageFont

    for path in _THUMB_BOLD_FONT_CANDIDATES:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _brand_rgb(brand_color) -> tuple:
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", str(brand_color or "").strip())
    if not m:
        return (4, 120, 87)  # emerald #047857
    h = m.group(1)
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _pill_text_rgb(rgb) -> tuple:
    """Readable text colour on a brand pill: near-black ink (#1c2a21)
    or white, whichever has the higher WCAG contrast ratio. Mirrors
    render_clips.pill_text_rgb (Series 8 polish — a yellow brand
    colour made white pill text nearly invisible)."""
    def _lin(c):
        c = c / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    def _lum(colour):
        r, g, b = (_lin(c) for c in colour)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    lum = _lum(rgb)
    ink = (0x1C, 0x2A, 0x21)
    white_contrast = 1.05 / (lum + 0.05)
    ink_contrast = (lum + 0.05) / (_lum(ink) + 0.05)
    return ink if ink_contrast > white_contrast else (255, 255, 255)


def _shorten_thumb_title(title: str, max_words: int = 5) -> str:
    """Hook title → thumbnail text: first <=5 words, upper-cased."""
    words = (title or "").split()
    return " ".join(words[:max_words]).upper()


def _detect_largest_face(img) -> Optional[tuple]:
    """(cx, cy, area_fraction) of the largest face in a PIL image, as
    frame fractions, or None. MediaPipe when available (it ships with
    the pipeline requirements on the user's machine), else OpenCV Haar,
    else None — detection is best-effort, never a hard dependency."""
    try:
        import mediapipe as mp
        import numpy as np

        rgb = np.asarray(img.convert("RGB"))
        solutions = getattr(mp, "solutions", None)
        if solutions is None:
            from mediapipe.python import solutions
        with solutions.face_detection.FaceDetection(
                model_selection=1, min_detection_confidence=0.5) as det:
            results = det.process(rgb)
        best = None
        for d in (results.detections or []):
            bb = d.location_data.relative_bounding_box
            area = bb.width * bb.height
            if best is None or area > best[2]:
                best = (bb.xmin + bb.width / 2, bb.ymin + bb.height / 2,
                        area)
        return best
    except Exception:
        pass
    try:
        import cv2
        import numpy as np

        gray = cv2.cvtColor(np.asarray(img.convert("RGB")),
                            cv2.COLOR_RGB2GRAY)
        cascade = cv2.CascadeClassifier(
            cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        faces = cascade.detectMultiScale(gray, 1.1, 5)
        if len(faces) == 0:
            return None
        h, w = gray.shape
        x, y, fw, fh = max(faces, key=lambda f: f[2] * f[3])
        return ((x + fw / 2) / w, (y + fh / 2) / h, (fw * fh) / (w * h))
    except Exception:
        return None


def _thumb_emoji(title: str, enabled: bool):
    """(emoji_char, font_path) when emoji accents are on AND a colour
    emoji font actually exists AND the title carries a concept word
    (reusing the renderer's curated dict); otherwise (None, None) —
    skipped silently, never a tofu box."""
    if not enabled:
        return None, None
    font_path = next((p for p in _EMOJI_FONT_CANDIDATES
                      if Path(p).exists()), None)
    if not font_path:
        return None, None
    try:
        pipeline_dir = str(REPO_ROOT / "pipeline")
        if pipeline_dir not in sys.path:
            sys.path.insert(0, pipeline_dir)
        from render_clips import EMPHASIS_EMOJI
    except Exception:
        return None, None
    for word in (title or "").lower().split():
        lookup = word.strip(".,!?;:'\"()")
        if lookup in EMPHASIS_EMOJI:
            return EMPHASIS_EMOJI[lookup], font_path
    return None, None


def _make_thumbnail_bold(job_id: str, clip: dict, brand_color=None,
                         emoji: bool = False) -> Optional[str]:
    """Series 8 Step 4 bold thumbnail. Same contract as the classic:
    filename or None on any failure."""
    clip_path = OUTPUTS_DIR / job_id / clip["filename"]
    if not clip_path.exists():
        return None
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None
    out_dir = OUTPUTS_DIR / job_id
    stem = Path(clip["filename"]).stem
    thumb_name = f"{stem}_thumb.jpg"
    thumb_path = out_dir / thumb_name
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    duration = float(clip.get("duration") or 0)
    frame_paths = []
    try:
        # Sample ~6 frames; pick the largest face, else the 40% frame.
        fractions = (0.1, 0.25, 0.4, 0.55, 0.7, 0.85)
        best = None  # (area, img, face)
        fallback = None
        for i, frac in enumerate(fractions):
            frame_path = out_dir / f"{stem}_frame{i}.jpg"
            frame_paths.append(frame_path)
            at = max(0.1, duration * frac)
            proc = subprocess.run(
                [ffmpeg, "-y", "-ss", f"{at:.2f}", "-i", str(clip_path),
                 "-frames:v", "1", "-q:v", "2", str(frame_path)],
                capture_output=True, timeout=120)
            if proc.returncode != 0 or not frame_path.exists():
                continue
            img = Image.open(frame_path).convert("RGB")
            if frac == 0.4:
                fallback = img
            face = _detect_largest_face(img)
            if face and (best is None or face[2] > best[0]):
                best = (face[2], img, face)
        if best is not None:
            img, face = best[1], best[2]
        elif fallback is not None:
            img, face = fallback, None
        else:
            return None

        w, h = img.size
        if face:
            # Slight zoom toward the face: crop 88% of the frame,
            # face centre-x centred, face at ~38% of crop height
            # (upper two-thirds), clamped inside the frame.
            crop_w, crop_h = int(w * 0.88), int(h * 0.88)
            x0 = int(min(max(face[0] * w - crop_w / 2, 0), w - crop_w))
            y0 = int(min(max(face[1] * h - crop_h * 0.38, 0), h - crop_h))
            img = img.crop((x0, y0, x0 + crop_w, y0 + crop_h)).resize(
                (w, h), Image.LANCZOS)

        brand = _brand_rgb(brand_color)
        img = img.convert("RGBA")
        # Dark gradient scrim over the bottom ~45%.
        scrim = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        sdraw = ImageDraw.Draw(scrim)
        scrim_top = int(h * 0.55)
        for y in range(scrim_top, h):
            alpha = int(205 * (y - scrim_top) / max(1, h - scrim_top))
            sdraw.line([(0, y), (w, y)], fill=(0, 0, 0, alpha))
        img = Image.alpha_composite(img, scrim)
        draw = ImageDraw.Draw(img)

        title = (clip.get("title") or "").strip()
        text = _shorten_thumb_title(title)
        if text:
            # Safe zone: 48px left, 140px right (platform buttons),
            # pill bottom at 86.5% height (above bottom UI zone).
            safe_x0, safe_w = 48, w - 48 - 140
            emoji_char, emoji_font_path = _thumb_emoji(title, emoji)
            size = 118
            while size > 60:
                font = _thumb_bold_font(size)
                lines, current = [], ""
                for word in text.split():
                    trial = f"{current} {word}".strip()
                    if draw.textlength(trial, font=font) <= safe_w - 72 \
                            or not current:
                        current = trial
                    else:
                        lines.append(current)
                        current = word
                if current:
                    lines.append(current)
                if len(lines) <= 2 and all(
                        draw.textlength(l, font=font) <= safe_w - 72
                        for l in lines):
                    break
                size -= 6
            font = _thumb_bold_font(size)
            lines = lines[:2]
            line_h = size * 1.12
            text_w = max(draw.textlength(l, font=font) for l in lines)
            emoji_w = size * 1.15 if emoji_char else 0
            pill_w = min(safe_w, text_w + emoji_w + 72)
            pill_h = line_h * len(lines) + 52
            pill_x0 = safe_x0 + (safe_w - pill_w) / 2
            pill_y1 = h * 0.865
            pill_y0 = pill_y1 - pill_h
            draw.rounded_rectangle(
                [pill_x0, pill_y0, pill_x0 + pill_w, pill_y1],
                radius=28, fill=brand + (255,))
            y = pill_y0 + 26
            for i, line in enumerate(lines):
                tw = draw.textlength(line, font=font)
                x = pill_x0 + (pill_w - tw - (emoji_w if i == 0 else 0)) / 2
                if i == 0 and emoji_char:
                    try:
                        efont = ImageFont.truetype(emoji_font_path, size)
                        draw.text((x, y), emoji_char, font=efont,
                                  embedded_color=True)
                    except Exception:
                        pass  # emoji is decoration; never break the thumb
                    x += emoji_w
                pill_text = _pill_text_rgb(brand)
                draw.text((x, y), line, font=font,
                          fill=pill_text + (255,),
                          stroke_width=max(2, size // 22),
                          stroke_fill=((255, 255, 255, 255)
                                       if pill_text != (255, 255, 255)
                                       else (0, 0, 0, 255)))
                y += line_h
        # Thin brand frame border.
        draw.rectangle([5, 5, w - 6, h - 6], outline=brand + (255,),
                       width=10)
        img.convert("RGB").save(thumb_path, "JPEG", quality=90)
        return thumb_name
    except Exception:
        return None
    finally:
        for p in frame_paths:
            p.unlink(missing_ok=True)


def _make_thumbnail(job_id: str, clip: dict, style: str = "classic",
                    brand_color=None, emoji: bool = False) -> Optional[str]:
    """Frame at ~40% of the clip + its hook title as bold overlay text →
    <clip stem>_thumb.jpg beside the clip. Returns the thumbnail filename,
    or None on ANY failure — a missing thumbnail must never affect the
    job or the clip (the UI simply shows none).

    Series 8 Step 4: style="bold" routes to the face-forward design;
    "classic" (the default) is the original Series 2 code below,
    unchanged."""
    if style == "bold":
        return _make_thumbnail_bold(job_id, clip, brand_color, emoji)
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
    opts = job.get("options") or {}
    for clip in clips:
        name = _make_thumbnail(
            job_id, clip,
            style=opts.get("thumbnail_style", "classic"),
            brand_color=opts.get("brand_color"),
            emoji=bool(opts.get("caption_emphasis")
                       and opts.get("caption_emoji")))
        if name and clip.get("thumbnail_file") != name:
            # Never replace a whole clip list captured before FFmpeg ran.
            _update_clip(job_id, clip["clip_id"], thumbnail_file=name)


def _interactive_args(opts: dict) -> list:
    """Series 8 interactive flags for the pipeline / renderer, shared by
    the main run, review-selection renders and trim re-renders so every
    render of a job honours the options it was created with. All three
    are opt-in and default off — with none set this returns [] and the
    invocation is byte-identical to before. caption_emoji is only
    passed together with caption_emphasis."""
    extra = []
    if opts.get("punch_in"):
        extra += ["--punch-in"]
    if opts.get("caption_emphasis"):
        extra += ["--caption-emphasis"]
        if opts.get("caption_emoji"):
            extra += ["--caption-emoji"]
    # Series 8 Steps 2+3 — opt-in flags only. cta_text rides along
    # only with cta_card and only when non-default.
    if opts.get("sfx"):
        extra += ["--sfx"]
    if opts.get("hook_overlay"):
        extra += ["--hook-overlay"]
    if opts.get("progress_bar"):
        extra += ["--progress-bar"]
    if opts.get("cta_card"):
        extra += ["--cta-card"]
        cta_text = str(opts.get("cta_text") or "").strip()
        if cta_text and cta_text != "Follow for more":
            extra += ["--cta-text", cta_text[:40]]
    # Series 8 Step 5 — b-roll flag + split layout. The plan file is
    # appended separately by whoever prepared it (pipeline for the
    # main run, backend for review/trim single-clip renders).
    if opts.get("broll"):
        extra += ["--broll"]
    if opts.get("layout") in ("face", "full", "split"):
        extra += ["--layout", opts["layout"]]
    return extra


_broll_module = None


def _load_broll_module():
    """pipeline/broll.py, loaded by path (the backend wraps the
    pipeline as subprocesses and doesn't import its internals — this
    one pure planner/fetcher is the exception, so review/trim renders
    can prepare a plan before invoking the renderer CLI)."""
    global _broll_module
    if _broll_module is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "clipper_broll", REPO_ROOT / "pipeline" / "broll.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _broll_module = module
    return _broll_module


def _prepare_broll_plan(opts: dict, clips: list, words: list,
                        work_dir: Path):
    """Fetch/plan b-roll for single-clip renders (review selection,
    trim). Returns (plan_path | None, status | None, message | None).
    B-roll off → all None and no fetching. Never raises."""
    if not opts.get("broll"):
        return None, None, None
    try:
        plan, status, message = _load_broll_module().prepare_broll_plan(
            clips, words, BROLL_CACHE_DIR)
        work_dir.mkdir(parents=True, exist_ok=True)
        plan_path = work_dir / "broll_plan.json"
        plan_path.write_text(json.dumps(plan, indent=2), encoding="utf-8")
        return plan_path, status, message
    except Exception as exc:
        return None, "failed", f"B-roll planning failed: {exc}"


def _worst_broll(outcomes: list):
    """Worst (status, message) of several plan preparations:
    failed > not_configured > ready."""
    rank = {"ready": 0, "not_configured": 1, "failed": 2}
    outcomes = [o for o in outcomes if o[0]]
    if not outcomes:
        return None, None
    return max(outcomes, key=lambda o: rank.get(o[0], 2))


def _run_job(job_id: str) -> None:
    job = _get_job(job_id)
    if job is None:
        return
    try:
        _check_disk_space()
        if job["source_type"] == "youtube":
            job["source"] = _validated_youtube_url(job["source"])
    except HTTPException as exc:
        _update_job(job_id, status="failed", error=str(exc.detail), finished_at=time.time())
        return
    opts = job["options"]
    out_dir = OUTPUTS_DIR / job_id
    out_dir.mkdir(parents=True, exist_ok=True)
    # Series 4: the job's private pipeline workspace (own temp_work/ +
    # pipeline_state.json), so parallel jobs can't cross-talk.
    workdir = _prepare_workdir(job_id)
    pipeline_script = _job_pipeline_script(job_id, workdir)

    cmd = [sys.executable, str(pipeline_script)]
    if job["source_type"] == "youtube":
        cmd += ["--url", job["source"]]
    else:
        cmd += ["--file", job["source_path"]]
    # Series 5: review mode splits the run after scoring so the user can
    # pick which candidates get rendered. Two guards keep every other
    # path identical to before: records without the option key (created
    # before Series 5) behave as "auto", and automation-created jobs
    # (monitors, live windows) explicitly store "auto". Review asks the
    # scorer for MORE candidates than will be rendered, so there is a
    # real choice. A two-pass run could not split (no single source file
    # to render from later) — the backend never passes --two-pass today,
    # and the pipeline itself ignores --stop-after-scoring in two-pass
    # mode, so such a job would simply fall through to the normal
    # completion path below.
    selection_mode = opts.get("selection_mode", "auto")
    review_split = selection_mode == "review"
    top_n = (_candidate_count(int(opts["num_clips"])) if review_split
             else int(opts["num_clips"]))
    cmd += ["--top-n", str(top_n), "--model", opts["model"]]
    if opts.get("language"):
        cmd += ["--lang", opts["language"]]
    # Series 2 caption look — passed only when non-default, so an
    # invocation with default options is byte-identical to before.
    if opts.get("caption_template") and opts["caption_template"] != "classic":
        cmd += ["--caption-template", opts["caption_template"]]
    if opts.get("brand_color"):
        cmd += ["--brand-color", opts["brand_color"]]
    # Series 8 interactive options — opt-in flags only (see helper).
    cmd += _interactive_args(opts)
    if opts.get("broll"):
        # The pipeline fetches/plans b-roll after scoring; point its
        # cache at the shared backend cache (per-job workspaces would
        # otherwise each grow their own).
        cmd += ["--broll-cache-dir", str(BROLL_CACHE_DIR)]
    # Series 3 insight bias — strictly opt-in per job, and only when the
    # published-clip insights produced a qualifying best pattern. Either
    # condition missing → the flag is absent and scoring is unchanged.
    if opts.get("use_insights"):
        pattern = _insights_summary().get("boost_pattern")
        if pattern:
            cmd += ["--insight-boost", pattern]
    # Series 5 flags — appended only in the modes they belong to, so an
    # auto-mode invocation stays exactly the pre-Series-5 one. The
    # heatmap flag is YouTube-only (uploads have no heatmap to fetch)
    # and best-effort inside the pipeline.
    if review_split:
        cmd += ["--stop-after-scoring"]
    if job["source_type"] == "youtube":
        cmd += ["--fetch-heatmap"]
    # Series 6: visual signals for every web job (both source types —
    # the scorer works on the local media file either way). The flag
    # only ADDS keys to the scored output; scores are unchanged, and
    # every signal degrades to null when unavailable.
    cmd += ["--visual-signals"]
    cmd += ["--output-dir", str(out_dir)]

    _update_job(job_id, status="running", started_at=time.time(), step="Starting",
                selection_mode_effective="review" if review_split else "auto")
    log_path = LOG_DIR / f"{job_id}.log"
    # Force UTF-8 in the child: on Windows the default console encoding
    # (cp1252/charmap) crashes the pipeline the moment it — or yt-dlp /
    # faster-whisper — prints a non-ASCII character (✓, emoji, …), killing
    # the job instantly with exit code 1. PYTHONUTF8/PYTHONIOENCODING make
    # the manual `set PYTHONUTF8=1` workaround unnecessary, and decoding the
    # pipe as UTF-8 with errors="replace" protects this parent too.
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONUNBUFFERED"] = "1"  # live log/% streaming, no block buffering
    env["PYTHONIOENCODING"] = "utf-8"
    # The job's workspace coordinates. The real pipeline ignores these
    # (it derives the same paths from its own location inside the
    # workspace); they exist so a substituted pipeline — the smoke
    # test's fake — can find its state file and temp dir.
    env["CLIPPER_JOB_WORKDIR"] = str(workdir)
    env["CLIPPER_STATE_FILE"] = str(_job_state_file(job_id))
    # Pause flag: sync the file with the record (the click may have
    # landed while queued) and tell the pipeline where to look.
    _set_pause_flag(job_id, bool(job.get("pause_requested")))
    env["CLIPPER_PAUSE_FILE"] = str(_pause_flag_path(job_id))
    # This job's render lock serialises us against Series 2 trim
    # re-renders OF THIS JOB (same workdir → same ASS temp path).
    # Other jobs hold their own locks and run in parallel.
    proc = None
    with _render_lock_for(job_id):
        try:
            with open(log_path, "w", encoding="utf-8") as log:
                proc = subprocess.Popen(
                    cmd, cwd=str(workdir), env=env,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace",
                    **_process_group_kwargs(),
                )
                _register_job_process(job_id, proc)
                if _get_job(job_id) is None:
                    # Deleted between queue pickup and spawn — the
                    # delete found nothing registered, so stop the
                    # tree ourselves instead of running orphaned.
                    log.write("[Backend] Job was deleted before the "
                              "pipeline started — stopping it.\n")
                    log.flush()
                    _kill_process_tree(proc)
                assert proc.stdout is not None
                # Stream stdout on a side thread and wait on the PROCESS,
                # not the pipe. Iterating proc.stdout directly blocks
                # until every process that inherited the pipe closes it —
                # a lingering grandchild (ffmpeg/yt-dlp helper) can hold
                # it open long after the pipeline itself exited, which
                # left a finished review job stuck at "running" with its
                # candidates.json already written (2026-12-11 incident).
                _reader_stop = threading.Event()

                def _drain_stdout() -> None:
                    try:
                        for line in proc.stdout:
                            try:
                                log.write(line)
                                log.flush()  # keep tail readable for % parsing
                            except (OSError, ValueError):
                                pass  # log closed under us after a timeout
                            if _reader_stop.is_set():
                                continue  # never overwrite a later step
                            step = _read_pipeline_step(job_id)
                            if step:
                                _update_job(job_id, step=step)
                    except (OSError, ValueError):
                        pass

                _reader = threading.Thread(
                    target=_drain_stdout, daemon=True,
                    name=f"job-stdout-{job_id}")
                _reader.start()
                # Review-mode watchdog: candidates.json is the pipeline's
                # last act before returning, so if the process is STILL
                # alive a full grace period after a parseable candidates
                # file appears, it is hung in shutdown (e.g. waiting on a
                # non-daemon thread) — terminate it and proceed to the
                # review pause instead of spinning forever. Review mode
                # only; auto/long jobs are never touched by this.
                _candidates_seen_at = None
                while True:
                    try:
                        return_code = proc.wait(timeout=5)
                        break
                    except subprocess.TimeoutExpired:
                        # Reflect an actual stage-boundary pause (the
                        # pipeline sets paused in its state file) so
                        # the UI can tell "pausing after this stage"
                        # apart from "paused".
                        try:
                            _st = json.loads(_job_state_file(job_id)
                                             .read_text(encoding="utf-8"))
                        except (OSError, json.JSONDecodeError):
                            _st = {}
                        _cur = _get_job(job_id) or {}
                        if bool(_st.get("paused")) != bool(_cur.get("paused")):
                            _update_job(
                                job_id, paused=bool(_st.get("paused")),
                                step=_st.get("step_name") or _cur.get("step"))
                        if not review_split:
                            continue
                        _cand = out_dir / "candidates.json"
                        if not _cand.exists():
                            continue
                        if _candidates_seen_at is None:
                            try:
                                json.loads(_cand.read_text(encoding="utf-8"))
                            except (OSError, json.JSONDecodeError):
                                continue  # still being written
                            _candidates_seen_at = time.time()
                            continue
                        if time.time() - _candidates_seen_at < _REVIEW_EXIT_GRACE_SECONDS:
                            continue
                        try:
                            log.write(
                                "[Backend] Pipeline wrote candidates.json "
                                "but did not exit within "
                                f"{_REVIEW_EXIT_GRACE_SECONDS:.0f}s — "
                                "terminating it and entering review.\n")
                            log.flush()
                        except (OSError, ValueError):
                            pass
                        proc.terminate()
                        try:
                            proc.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
                        return_code = 0  # candidates are the contract
                        break
                _reader.join(timeout=5)
                _reader_stop.set()
        except Exception as exc:  # subprocess failed to even start
            # Keep the last step ("Starting") so the UI can show where it died.
            _update_job(job_id, status="failed", finished_at=time.time(),
                        error=f"Could not start pipeline: {exc}")
            _notify_job_finished(_get_job(job_id) or {})
            return
        finally:
            if proc is not None:
                _unregister_job_process(job_id, proc)

    if _get_job(job_id) is None:
        # Deleted (and its process tree killed) while running: the
        # record and files are already gone — do not recreate outputs
        # or flip a missing job to done/failed.
        return
    if return_code == 0:
        # Series 5 review mode: the pipeline stopped after scoring and
        # left candidates.json in the output dir — pause for the user's
        # pick instead of completing. The marker file is the contract:
        # without it (a pipeline that ignored the flag), fall through to
        # the normal completion path.
        if review_split and (out_dir / "candidates.json").exists():
            _enter_review_guarded(job_id)
            return
        if review_split:
            # Review was requested but the run rendered end-to-end
            # anyway. The one designed cause: two-pass mode, where the
            # pipeline ignores --stop-after-scoring and marks its state
            # file — record the effective mode so the UI can say why.
            try:
                _state = json.loads(
                    _job_state_file(job_id).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                _state = {}
            if _state.get("selection_fallback") == "two-pass":
                _update_job(job_id,
                            selection_mode_effective="auto (two-pass)")
        # Series 8 Step 5: surface the pipeline's b-roll outcome.
        if opts.get("broll"):
            try:
                broll_state = json.loads(
                    (out_dir / "broll_status.json").read_text(
                        encoding="utf-8"))
                _update_job(job_id,
                            broll_status=broll_state.get("status"),
                            broll_message=broll_state.get("message"))
            except (OSError, json.JSONDecodeError):
                _update_job(
                    job_id, broll_status="failed",
                    broll_message="B-roll was on but the pipeline "
                                  "reported no b-roll status; clips "
                                  "rendered without stock footage.")
        clips = _collect_clips(job_id)
        _update_job(job_id, clips=clips)
        # Series 2: snapshot the run's JSONs + source location for the
        # AI-text / trim features, then build the clips' thumbnails —
        # all before the job flips to done, so a done job is complete.
        _persist_job_data(job_id)
        _generate_thumbnails(job_id)
        # Series 6: this path only completes jobs nobody reviewed
        # (auto mode / monitor / live / two-pass fallback) — record the
        # machine's picks in the feedback dataset.
        _record_auto_outcomes(job_id)
        _update_job(job_id, status="done", finished_at=time.time(),
                    step="Complete", error=None,
                    pause_requested=False, paused=False)
        _set_pause_flag(job_id, False)
        _notify_job_finished(_get_job(job_id) or {})
        # Series 5: scene-tag the finished clips in the background
        # (auto mode's counterpart of the review-mode tagging).
        _start_clip_tagging(job_id)
    else:
        tail = ""
        try:
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            details = [line for line in _safe_log(chr(10).join(lines)).splitlines()
                       if re.search("error|invalid|denied|missing|unavailable|exception", line, re.I)]
            tail = _failure_message(chr(10).join(details or lines[-3:]))
        except OSError:
            pass
        # Keep the last live step so the stepper can mark where it failed.
        _update_job(job_id, status="failed", finished_at=time.time(),
                    pause_requested=False, paused=False,
                    error=f"Pipeline exited with code {return_code}. {tail}")
        _set_pause_flag(job_id, False)
        _notify_job_finished(_get_job(job_id) or {})


# ── Series 5: smart scene detection (review flow, tags, signals) ────────────
# The system observes WHAT KIND of moment each candidate is, ranks
# accordingly, and — in review mode (the default) — lets the user approve
# which candidates get rendered. The human is the judge, not the labour.

# Grace period between candidates.json appearing and the pipeline
# process exiting before the backend treats it as hung in shutdown.
# Module-level so the smoke test can shrink it.
_REVIEW_EXIT_GRACE_SECONDS = 60.0


def _candidate_count(num_clips: int) -> int:
    """How many candidates a review-mode run asks the scorer for: 3x the
    requested clips (with a +4 floor for small requests), capped at 15 —
    enough for a real choice without an endless list."""
    return min(max(num_clips * 3, num_clips + 4), 15)


def _final_score(focus: str, base: float, tags: Optional[dict],
                 signals: Optional[dict]) -> float:
    """Focus reweighting (documented in web/README.md). `base` and the
    tag score are on the 0-100 scale.

    v1 (Series 5): mixed → base, untouched. comedy/educational → blend
    base with the category score (strongly when the category matches
    the focus — comedy / insightful — weakly otherwise), then add
    signal bonuses: +6 for a reaction spike, +8 x replay heat when
    present. Bonuses apply with or without tags: the signals are real
    even when no LLM is configured.

    v2 (Series 6) layers on top of the CLAMPED v1 result, and only when
    the new data is actually present (so every Series 5 value is
    reproduced exactly when it is not): when the tags carry rubric
    grades, final = 0.7 * v1 + 0.3 * rubric_mean (mean of the graded
    axes); then +4 when the expression-energy signal is >= 60 and +3
    when scene cuts run at >= 8/minute. Clamped to 0-100.
    """
    base = float(base or 0)
    signals = signals or {}
    if focus not in ("comedy", "educational"):
        score = base
    else:
        target = "comedy" if focus == "comedy" else "insightful"
        score = base
        if tags:
            cat_score = float(tags.get("score") or 0)
            if tags.get("category") == target:
                score = 0.55 * base + 0.45 * cat_score
            else:
                score = 0.7 * base + 0.3 * cat_score * 0.5
        if signals.get("reaction"):
            score += 6
        heat = signals.get("replay_heat")
        if heat is not None:
            score += 8 * float(heat)
    score = max(0.0, min(100.0, score))  # the Series 5 (v1) result

    # ── v2 adjustments (inert unless the Series 6 data is present) ──
    rubric = (tags or {}).get("rubric") or {}
    axes = [float(rubric[a]) for a in ("hook", "standalone", "payoff", "replay")
            if rubric.get(a) is not None]
    if axes:
        score = 0.7 * score + 0.3 * (sum(axes) / len(axes))
    expression = signals.get("expression")
    if expression is not None and float(expression) >= 60:
        score += 4
    cuts = signals.get("scene_cuts_per_min")
    if cuts is not None and float(cuts) >= 8:
        score += 3
    return round(max(0.0, min(100.0, score)), 1)


def _load_heatmap(job_id: str) -> Optional[list]:
    """The most-replayed heatmap the pipeline captured for this job
    (output-dir heatmap.json), or None."""
    path = OUTPUTS_DIR / job_id / "heatmap.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else None
    except (OSError, json.JSONDecodeError):
        return None


def _heatmap_replay(heatmap: Optional[list], start: float, end: float) -> Optional[float]:
    """Max heat value (0-1) among segments overlapping [start, end];
    None when there is no heatmap or nothing overlaps."""
    if not heatmap:
        return None
    best: Optional[float] = None
    for seg in heatmap:
        try:
            s, e, v = (float(seg["start_time"]), float(seg["end_time"]),
                       float(seg["value"]))
        except (KeyError, TypeError, ValueError):
            continue
        if s < end and e > start:
            v = max(0.0, min(1.0, v))
            best = v if best is None else max(best, v)
    return best


def _tag_candidates_for(candidates: list, source_title: str) -> str:
    """One batched Gemini tagging call over candidate-shaped dicts
    (candidate_id / hook_title / excerpt, plus an optional longer
    _excerpt_full used as the model's input). Mutates each dict's "tags".
    Returns the job-level ai_status. Never raises — a tagging failure
    leaves tags null and the job untouched."""
    if not llm.configured():
        return "not_configured"
    if not candidates:
        return "ready"
    items = [{"id": c["candidate_id"], "hook": c.get("hook_title") or "",
              "excerpt": c.get("_excerpt_full") or c.get("excerpt") or ""}
             for c in candidates]
    try:
        tags = llm.tag_candidates(items, source_title=source_title)
    except llm.NotConfiguredError:
        return "not_configured"
    except llm.LLMError:
        return "failed"
    for c in candidates:
        c["tags"] = tags.get(c["candidate_id"])
    return "ready"


def _review_candidates_for(job: dict, candidates: list) -> str:
    """Series 7: run the reviewer agent over the built candidates
    (tags + final scores already in place, _excerpt_full still
    attached). Mutates each dict's "agent". Returns agent_status:
    ok | not_configured | error | off. NEVER raises — any failure
    leaves verdicts null and the job parks exactly as before.
    The agent only recommends; nothing here renders or publishes."""
    mode = (job.get("options") or {}).get("review_agent") or "assist"
    for cand in candidates:
        cand["agent"] = None
    if mode == "off":
        return "off"
    if not candidates:
        return "ok"
    if not llm.configured():
        return "not_configured"
    try:
        verdicts = reviewer.review_candidates(
            candidates,
            source_title=job.get("source_title") or job.get("source") or "",
            taste_rows=feedback.read_rows(),
            focus=(job.get("options") or {}).get("focus", "mixed"),
            wanted=(job.get("options") or {}).get("num_clips"))
    except llm.NotConfiguredError:
        return "not_configured"
    except Exception:
        return "error"
    for cand in candidates:
        cand["agent"] = verdicts.get(cand["candidate_id"])
    return "ok"


def _enter_review(job_id: str) -> None:
    """The pipeline stopped after scoring: build the candidate list
    (excerpts, scene tags, signals, focus-reweighted final scores) and
    park the job in awaiting_selection until the user picks. Runs on the
    job's worker thread; the job holds no render lock at this point."""
    job = _get_job(job_id)
    if job is None:
        return
    out_dir = OUTPUTS_DIR / job_id
    try:
        scored = json.loads((out_dir / "candidates.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        scored = []
    if not isinstance(scored, list) or not scored:
        # Nothing to choose from — complete as an (empty) done job.
        _update_job(job_id, clips=[], status="done", finished_at=time.time(),
                    step="Complete", error=None)
        _notify_job_finished(_get_job(job_id) or {})
        return

    # Snapshot the run's JSONs + source location: the selection render
    # needs the source video and the transcript, exactly like trim does.
    stem = None
    try:
        state = json.loads(_job_state_file(job_id).read_text(encoding="utf-8"))
        stem = state.get("video_id")
    except (OSError, json.JSONDecodeError):
        stem = None
    if not stem:
        matches = sorted(_job_temp_dir(job_id).glob("*_clips.json"))
        if matches:
            stem = matches[0].name[: -len("_clips.json")]
    if stem:
        _snapshot_run_data(job_id, stem)
    job = _get_job(job_id) or job

    heatmap = _load_heatmap(job_id)
    candidates = []
    for i, c in enumerate(scored):
        try:
            start, end = float(c["start"]), float(c["end"])
        except (KeyError, TypeError, ValueError):
            continue
        full_excerpt = _clip_transcript_excerpt(job_id, {"start": start, "end": end})
        reaction = c.get("reaction")

        def _num(value):
            try:
                return float(value) if value is not None else None
            except (TypeError, ValueError):
                return None

        candidates.append({
            "candidate_id": str(i + 1),
            "start": start,
            "end": end,
            "duration": round(float(c.get("duration") or (end - start)), 2),
            "hook_title": c.get("hook_text") or f"Candidate {i + 1}",
            "base_score": round(float(c.get("score") or 0) * 100, 1),
            "excerpt": full_excerpt[:200],
            "_excerpt_full": full_excerpt[:600],
            "tags": None,
            "signals": {
                "reaction": reaction if isinstance(reaction, bool) else None,
                "replay_heat": _heatmap_replay(heatmap, start, end),
                # Series 6 visual signals, present on the scored entry
                # only when the pipeline ran with --visual-signals.
                "scene_cuts_per_min": _num(c.get("scene_cuts_per_min")),
                "expression": _num(c.get("expression")),
            },
            "final_score": 0.0,
            "agent": None,
            # Factory P1: scorer sub-scores (null on pre-P1 candidates).
            "sub_scores": _clean_sub_scores(c.get("sub_scores")),
        })

    source_title = job.get("source_title") or job.get("source") or ""
    ai_status = _tag_candidates_for(candidates, source_title)

    focus = (job.get("options") or {}).get("focus", "mixed")
    for cand in candidates:
        cand["final_score"] = _final_score(
            focus, cand["base_score"], cand["tags"], cand["signals"])
    # Series 7: reviewer verdicts (fail-soft; needs _excerpt_full,
    # so it runs before the pop). Assist and auto both park here —
    # auto only pre-selects, the Render click stays human.
    agent_status = _review_candidates_for(job, candidates)
    for cand in candidates:
        cand.pop("_excerpt_full", None)
    candidates.sort(key=lambda c: c["final_score"], reverse=True)
    # The review pause supersedes a processing pause: clear it so the
    # user's Render click later is not held by a stale flag.
    _set_pause_flag(job_id, False)
    _update_job(job_id, status="awaiting_selection", step="Awaiting selection",
                candidates=candidates, ai_status=ai_status,
                agent_status=agent_status, error=None,
                pause_requested=False, paused=False,
                finished_at=None)


def _enter_review_guarded(job_id: str) -> bool:
    """_enter_review with a safety net: any unexpected exception marks
    the job failed with a clear error (and the traceback in the job log)
    instead of killing the worker thread and leaving the job stuck at
    "running" forever. Returns True when the review pause was entered
    (or the job was already gone)."""
    try:
        _enter_review(job_id)
        return True
    except Exception as exc:
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            with open(LOG_DIR / f"{job_id}.log", "a", encoding="utf-8") as log:
                log.write("\n[Backend] _enter_review failed:\n")
                log.write(traceback.format_exc())
        except OSError:
            pass
        _update_job(
            job_id, status="failed", finished_at=time.time(),
            step="Scoring",
            error=("Could not prepare the review candidates: "
                   f"{type(exc).__name__}: {exc}"))
        _notify_job_finished(_get_job(job_id) or {})
        return False


def _is_recoverable_review_job(job: dict) -> bool:
    """A review job that can be returned to awaiting_selection without
    re-running the pipeline:

    * "running" left behind by a backend restart/hang after scoring, or
    * "failed" during selection rendering (2026-12-11: every picked
      candidate failed in FFmpeg) — the user re-picks and re-renders
      instead of starting from zero (no re-download/re-transcribe).

    Requires review mode, a non-empty candidates.json, and zero rendered
    clips. A failed job additionally needs its source snapshot +
    transcript, or the re-pick could not render anyway. Jobs that failed
    before scoring have no candidates.json and are never touched;
    deleted jobs are gone from the store, so nothing resurrects them."""
    if job.get("status") not in ("running", "failed"):
        return False
    if (job.get("options") or {}).get("selection_mode") != "review":
        return False
    if job.get("clips"):
        return False
    out_dir = OUTPUTS_DIR / job["id"]
    try:
        scored = json.loads(
            (out_dir / "candidates.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(scored, list) or not scored:
        return False
    if job.get("status") == "failed":
        source_path = job.get("source_path")
        if not source_path or not Path(source_path).exists():
            return False
        if not (out_dir / "transcript.json").exists():
            return False
    return True


def _recover_stuck_review_jobs(job_ids: Optional[list] = None) -> list:
    """Flip recoverable review jobs (stuck running, or failed during
    selection rendering) back into awaiting_selection. With no
    argument, scans the whole job store (the startup path passes the
    ids it collected). Each job is guarded independently. Returns
    recovered ids."""
    if job_ids is None:
        job_ids = [job["id"] for job in _load_jobs().values()
                   if _is_recoverable_review_job(job)]
    recovered = []
    for job_id in job_ids:
        job = _get_job(job_id)
        if job is None or not _is_recoverable_review_job(job):
            continue
        if _enter_review_guarded(job_id):
            recovered.append(job_id)
    return recovered


def _start_clip_tagging(job_id: str) -> None:
    """Auto mode: kick off background scene-tagging of the finished
    clips (their tags ride on the clip records)."""
    job = _get_job(job_id)
    if job is None or not job.get("clips"):
        return
    _update_job(job_id, ai_status="generating")
    threading.Thread(target=_tag_final_clips, args=(job_id,),
                     daemon=True, name=f"scenetags-{job_id}").start()


def _tag_final_clips(job_id: str) -> None:
    """Background thread: tag a done job's clips via the same batched
    call the review flow uses. Never raises."""
    job = _get_job(job_id)
    if job is None:
        return
    pseudo = []
    for clip in job.get("clips") or []:
        excerpt = _clip_transcript_excerpt(job_id, clip)
        pseudo.append({
            "candidate_id": clip["clip_id"],
            "hook_title": clip.get("title") or "",
            "excerpt": excerpt[:200],
            "_excerpt_full": excerpt[:600],
            "tags": None,
        })
    status = _tag_candidates_for(
        pseudo, job.get("source_title") or job.get("source") or "")
    tags_by_id = {p["candidate_id"]: p["tags"] for p in pseudo}
    with _store_lock:
        jobs = _load_jobs()
        stored = jobs.get(job_id)
        if stored is None:
            return
        for clip in stored.get("clips", []):
            if tags_by_id.get(clip["clip_id"]) is not None:
                clip["tags"] = tags_by_id[clip["clip_id"]]
        stored["ai_status"] = status
        _save_jobs(jobs)


def _run_selection_render(job_id: str, selected: list) -> None:
    """Background thread: render the user-picked candidates of an
    awaiting_selection job, one by one, through the same single-clip
    render path the trim editor uses (render_clips.py + the job's
    snapshotted transcript, the job's caption template/brand colour,
    the job's own workspace + render lock). Clips land in the order the
    user picked them. On success the job completes as a normal done job
    whose clips are the selected ones. Never raises."""
    work_root = OUTPUTS_DIR / job_id / "_select"

    def fail(message: str) -> None:
        _update_job(job_id, status="failed", finished_at=time.time(),
                    step="Rendering", error=message,
                    selection_rendering=False)
        _notify_job_finished(_get_job(job_id) or {})

    # Blocking acquire is safe: this job's own pipeline run has already
    # exited (that is how it reached awaiting_selection).
    render_lock = _render_lock_for(job_id)
    render_lock.acquire()
    try:
        job = _get_job(job_id)
        if job is None:
            return
        out_dir = OUTPUTS_DIR / job_id
        source_path = job.get("source_path")
        if not source_path or not Path(source_path).exists():
            fail("The source video is no longer available, so the selected "
                 "clips can't be rendered.")
            return
        transcript_path = out_dir / "transcript.json"
        if not transcript_path.exists():
            fail("The job's transcript wasn't kept, so captions can't be "
                 "built for the selected clips.")
            return

        stem = Path(source_path).stem
        opts = job.get("options") or {}
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONUNBUFFERED"] = "1"  # live log/% streaming, no block buffering
        env["PYTHONIOENCODING"] = "utf-8"
        workdir = _prepare_workdir(job_id)
        shutil.rmtree(work_root, ignore_errors=True)
        # Series 8 Step 5: transcript words for b-roll concept
        # detection (plan prepared per candidate, before its render).
        try:
            transcript_words = json.loads(
                transcript_path.read_text(encoding="utf-8")).get("words", [])
        except (OSError, json.JSONDecodeError):
            transcript_words = []
        broll_outcomes: list = []

        clips: list[dict] = []
        summary_entries: list[dict] = []
        failures: list[str] = []
        for pos, cand in enumerate(selected, start=1):
            if _get_job(job_id) is None:
                return  # deleted mid-render; its processes were killed
            # Pause honoured between clips (a clip mid-render finishes).
            if not _wait_while_paused(job_id):
                return
            work = work_root / f"cand{cand['candidate_id']}"
            work.mkdir(parents=True, exist_ok=True)
            clips_file = work / "clips.json"
            clips_file.write_text(json.dumps([{
                "start": cand["start"], "end": cand["end"],
                # title feeds the Series 8 hook overlay in the renderer
                "title": cand.get("hook_title") or "",
                "score": cand["base_score"] / 100.0}]), encoding="utf-8")
            cmd = [sys.executable, str(RENDER_SCRIPT),
                   "--video", str(source_path),
                   "--clips", str(clips_file),
                   "--transcript", str(transcript_path),
                   "--output-dir", str(work)]
            if opts.get("caption_template") and opts["caption_template"] != "classic":
                cmd += ["--caption-template", opts["caption_template"]]
            if opts.get("brand_color"):
                cmd += ["--brand-color", opts["brand_color"]]
            cmd += _interactive_args(opts)
            plan_path, b_status, b_message = _prepare_broll_plan(
                opts, [{"start": cand["start"], "end": cand["end"]}],
                transcript_words, work)
            if b_status:
                broll_outcomes.append((b_status, b_message))
            if plan_path:
                cmd += ["--broll-plan", str(plan_path)]
            output = ""
            try:
                proc = _run_registered(
                    job_id, cmd, cwd=str(workdir), env=env,
                    capture_output=True,
                    text=True, encoding="utf-8", errors="replace",
                    timeout=TRIM_TIMEOUT_SECONDS)
                output = (proc.stdout or "") + (proc.stderr or "")
            except subprocess.TimeoutExpired as exc:
                output = _timeout_output(exc)
                _write_render_log(work, output)
                failures.append(f"candidate {cand['candidate_id']}: render timed out")
                continue
            except Exception as exc:  # renderer failed to even start
                _write_render_log(work, f"renderer failed to start: {exc}")
                failures.append(f"candidate {cand['candidate_id']}: {exc}")
                continue
            # Full renderer output survives in _select/cand<N>/render.log
            # so a failure on the user's machine can be sent to us
            # verbatim instead of reconstructed from an error tail.
            _write_render_log(work, output)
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
                failures.append(
                    f"candidate {cand['candidate_id']}: "
                    + (_render_error_tail(output) if output
                       else "the renderer produced no file"))
                continue
            final_name = (f"{stem}_clip{pos:02d}"
                          f"_score{int(cand['base_score']):03d}.mp4")
            target = out_dir / final_name
            os.replace(produced, target)
            size_mb = round(target.stat().st_size / (1024 * 1024), 2)
            duration = round(float(entry.get("duration")
                                   or (cand["end"] - cand["start"])), 2)
            clips.append({
                "clip_id": str(pos),
                "clip_key": feedback.clip_key(job_id, cand["start"], cand["end"]),
                "candidate_id": cand["candidate_id"],
                "title": cand["hook_title"],
                "score": cand["base_score"] / 100.0,
                "duration": duration,
                "filename": final_name,
                "size_mb": size_mb,
                "tracking_mode": entry.get("tracking_mode"),
                "start": cand["start"],
                "end": cand["end"],
                "tags": cand.get("tags"),
                "sub_scores": _clean_sub_scores(cand.get("sub_scores")),
            })
            summary_entries.append({
                "clip_idx": pos, "filename": final_name, "size_mb": size_mb,
                "duration": duration,
                "tracking_mode": entry.get("tracking_mode"),
                "score": cand["base_score"] / 100.0,
            })

        b_status, b_message = _worst_broll(broll_outcomes)
        if b_status:
            _update_job(job_id, broll_status=b_status,
                        broll_message=b_message)
        if not clips:
            # Keep the first failure's FFmpeg tail in full (the rest are
            # usually the same error repeated per candidate).
            detail = failures[0] if failures else ""
            if len(failures) > 1:
                detail += (f" (+{len(failures) - 1} more candidate(s) "
                           "failed the same way)")
            fail("None of the selected candidates could be rendered. "
                 + detail[:1200])
            return
        # A combined summary keeps the output dir self-describing, in the
        # same shape a full pipeline run leaves behind.
        (out_dir / "render_summary.json").write_text(
            json.dumps({"clips": summary_entries}, indent=2), encoding="utf-8")
        _update_job(job_id, clips=clips)
        _generate_thumbnails(job_id)
        _update_job(job_id, status="done", finished_at=time.time(),
                    step="Complete", error=" | ".join(failures)[:1200] or None, candidates=[],
                    selection_rendering=False)
        _notify_job_finished(_get_job(job_id) or {})
    finally:
        # Keep _select/cand<N>/render.log (+ clips.json/summary) for
        # diagnosis; drop only the bulky rendered/partial MP4s. The
        # next selection render wipes the whole tree at its start.
        for _mp4 in work_root.rglob("*.mp4"):
            _mp4.unlink(missing_ok=True)
        render_lock.release()


def _timeout_output(exc) -> str:
    """Partial subprocess output from a TimeoutExpired, as text."""
    parts = []
    for chunk in (exc.stdout, exc.stderr):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode("utf-8", "replace"))
        elif chunk:
            parts.append(chunk)
    return "".join(parts)


def _write_render_log(work: Path, output: str) -> None:
    """Persist one candidate's full renderer output next to its
    clips.json. Best-effort: logging must never break a render."""
    try:
        work.mkdir(parents=True, exist_ok=True)
        (work / "render.log").write_text(output or "", encoding="utf-8")
    except OSError:
        pass


# ── Series 6: feedback dataset ───────────────────────────────────────────────
# Every decision and outcome lands in feedback.py's append-only store so
# a future learned ranker has something to train on. All recorders are
# best-effort: the dataset must never break a job, a publish or a stats
# refresh, so each one swallows its own failures.

def _feature_snapshot(job: dict, *, start, end, duration, hook_title,
                      base_score, final_score, tags, signals) -> dict:
    """The one feature-snapshot shape shared by every feedback row
    (documented in web/README.md)."""
    tags = tags or None
    return {
        "start": start,
        "end": end,
        "duration": duration,
        "hook_title": hook_title,
        "base_score": base_score,
        "final_score": final_score,
        "tags": tags,
        "rubric": (tags or {}).get("rubric"),
        "signals": signals or {},
        "focus": (job.get("options") or {}).get("focus", "mixed"),
        "source_type": job.get("source_type"),
    }


def _scored_entry_for(job_id: str, start, end, index=None) -> Optional[dict]:
    """The snapshotted scored-clips entry for a range — reaction and
    the Series 6 visual signals live there, not on the clip record.
    Matched by range first, then by position (render order = scored
    order). None when unfindable."""
    if start is None or end is None:
        return None
    try:
        scored = json.loads(
            (OUTPUTS_DIR / job_id / "scored_clips.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(scored, list):
        return None
    for entry in scored:
        try:
            if (abs(float(entry["start"]) - float(start)) < 0.01
                    and abs(float(entry["end"]) - float(end)) < 0.01):
                return entry
        except (KeyError, TypeError, ValueError):
            continue
    if index is not None and 0 <= index < len(scored):
        return scored[index]
    return None


def _clip_snapshot(job: dict, clip: dict, index=None) -> dict:
    """Feature snapshot for a finished clip record, enriched from the
    snapshotted scored data (signals) + heatmap when findable. The
    clip's final_score is None — auto/published clips were never
    focus-reweighted; their base_score is the pipeline's own."""
    start, end = clip.get("start"), clip.get("end")
    entry = _scored_entry_for(job["id"], start, end, index)

    def _num(value):
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    reaction = entry.get("reaction") if entry else None
    signals = {
        "reaction": reaction if isinstance(reaction, bool) else None,
        "replay_heat": (_heatmap_replay(_load_heatmap(job["id"]), start, end)
                        if start is not None and end is not None else None),
        "scene_cuts_per_min": _num(entry.get("scene_cuts_per_min")) if entry else None,
        "expression": _num(entry.get("expression")) if entry else None,
    }
    base = clip.get("score")
    return _feature_snapshot(
        job, start=start, end=end, duration=clip.get("duration"),
        hook_title=clip.get("title"),
        base_score=round(float(base) * 100, 1) if base is not None else None,
        final_score=None, tags=clip.get("tags"), signals=signals)


def _record_review_decisions(job: dict, picked_ids) -> None:
    """One review_decision row PER CANDIDATE (picked and rejected
    alike) with the feature snapshot as it stood at decision time."""
    try:
        picked = set(picked_ids)
        rows = []
        for cand in job.get("candidates") or []:
            rows.append({
                "type": "review_decision",
                "clip_key": feedback.clip_key(
                    job["id"], cand.get("start"), cand.get("end")),
                "job_id": job["id"],
                "candidate_id": cand.get("candidate_id"),
                "selected": cand.get("candidate_id") in picked,
                "label_source": "review",
                "features": _feature_snapshot(
                    job, start=cand.get("start"), end=cand.get("end"),
                    duration=cand.get("duration"),
                    hook_title=cand.get("hook_title"),
                    base_score=cand.get("base_score"),
                    final_score=cand.get("final_score"),
                    tags=cand.get("tags"), signals=cand.get("signals")),
            })
        feedback.append_rows(rows)
    except Exception:
        pass


def _record_agent_decisions(job: dict, picked_ids) -> None:
    """Series 7: one agent_decision row PER CANDIDATE THAT CARRIED A
    VERDICT, written at the human's final selection — agent verdict
    next to what the human actually did, so the report card can
    measure agreement. Best-effort like every recorder."""
    try:
        picked = set(picked_ids)
        rows = []
        for cand in job.get("candidates") or []:
            agent = cand.get("agent")
            if not isinstance(agent, dict):
                continue
            rows.append({
                "type": "agent_decision",
                "clip_key": feedback.clip_key(
                    job["id"], cand.get("start"), cand.get("end")),
                "job_id": job["id"],
                "candidate_id": cand.get("candidate_id"),
                "selected": cand.get("candidate_id") in picked,
                "label_source": "review",
                "review_agent": (job.get("options") or {}).get(
                    "review_agent", "assist"),
                "agent": agent,
                "features": _feature_snapshot(
                    job, start=cand.get("start"), end=cand.get("end"),
                    duration=cand.get("duration"),
                    hook_title=cand.get("hook_title"),
                    base_score=cand.get("base_score"),
                    final_score=cand.get("final_score"),
                    tags=cand.get("tags"), signals=cand.get("signals")),
            })
        feedback.append_rows(rows)
    except Exception:
        pass


def _record_auto_outcomes(job_id: str) -> None:
    """One auto_outcome row per clip of a job that completed end-to-end
    (auto mode, monitor/live jobs, review fallbacks) — the machine's
    own picks, labelled as such."""
    try:
        job = _get_job(job_id)
        if job is None:
            return
        rows = []
        for i, clip in enumerate(job.get("clips") or []):
            rows.append({
                "type": "auto_outcome",
                "clip_key": feedback.clip_key(
                    job_id, clip.get("start"), clip.get("end")),
                "job_id": job_id,
                "clip_id": clip.get("clip_id"),
                "selected": True,
                "label_source": "auto",
                "features": _clip_snapshot(job, clip, index=i),
            })
        feedback.append_rows(rows)
    except Exception:
        pass


def _record_publish(job_id: str, clip_id: str, platform: str, url) -> None:
    """A publish row when a clip reaches 'published', with the clip's
    feature snapshot when findable."""
    try:
        job = _get_job(job_id)
        if job is None:
            return
        clips = job.get("clips") or []
        clip = next((c for c in clips if c["clip_id"] == clip_id), None)
        if clip is None:
            return
        feedback.append_row({
            "type": "publish",
            "clip_key": clip.get("clip_key") or feedback.clip_key(
                job_id, clip.get("start"), clip.get("end")),
            "job_id": job_id,
            "clip_id": clip_id,
            "platform": platform,
            "url": url,
            "features": _clip_snapshot(job, clip, index=clips.index(clip)),
        })
    except Exception:
        pass


def _record_performance(job_id: str, clip: dict, stats: dict) -> None:
    """A performance (outcome-label) row for one clip whose stats were
    just refreshed."""
    try:
        feedback.append_row({
            "type": "performance",
            "clip_key": clip.get("clip_key") or feedback.clip_key(
                job_id, clip.get("start"), clip.get("end")),
            "job_id": job_id,
            "clip_id": clip.get("clip_id"),
            "views": stats.get("views"),
            "likes": stats.get("likes"),
            "comments": stats.get("comments"),
            "fetched_at": stats.get("fetched_at"),
        })
    except Exception:
        pass


_dispatcher = threading.Thread(target=_dispatcher_loop, daemon=True,
                               name="pipeline-dispatcher")

def _restart_requeue_allowed(job: dict) -> bool:
    """Factory P0: a restart-interrupted job may be re-queued once."""
    return int(job.get("restart_count") or 0) < 1


# ── Optional admin login (Series 4) ──────────────────────────────────────────
# ONE gate for the whole app, active ONLY when CLIPPER_ADMIN_PASSWORD is
# set in the environment. Without it only local requests are accepted. Sessions are random tokens in an
# httpOnly cookie, kept server-side with a 7-day expiry. The password is
# read from the environment per request (never stored), so rotating it
# takes effect without a code change.
SESSION_COOKIE = "clipper_session"
SESSION_TTL_SECONDS = 7 * 24 * 3600
_sessions: dict[str, float] = {}  # token -> expiry (epoch seconds)
_sessions_lock = threading.Lock()
_login_state = {"failures": 0, "blocked_until": 0.0}
_login_state_lock = threading.Lock()


def _auth_required() -> bool:
    return bool(os.environ.get("CLIPPER_ADMIN_PASSWORD"))


def _session_valid(token: Optional[str]) -> bool:
    if not token:
        return False
    with _sessions_lock:
        expiry = _sessions.get(token)
        if expiry is None:
            return False
        if expiry < time.time():
            _sessions.pop(token, None)
            return False
        return True


def _login_lockout_seconds() -> float:
    try:
        return max(1.0, float(os.environ.get("CLIPPER_LOGIN_LOCKOUT_SECONDS", "60")))
    except ValueError:
        return 60.0


class LoginRequest(BaseModel):
    password: str = Field(max_length=500)


class AuthState(BaseModel):
    auth_required: bool
    authenticated: bool


# ── App ──────────────────────────────────────────────────────────────────────
app = FastAPI(title="Universal Clipper Web API", version="0.1.0")


@app.middleware("http")
async def _auth_gate(request: Request, call_next):
    """When the admin password is configured, every /api/* route except
    /api/health and /api/auth/* needs a valid session cookie. Static
    files (the Docker-served frontend) are NOT gated — the SPA must
    load so it can show the login screen; its API calls are what 401."""
    path = request.url.path
    local = _flag("CLIPPER_TEST_MODE") or (
        request.client and request.client.host in ("127.0.0.1", "::1")
        and request.url.hostname in ("localhost", "127.0.0.1", "::1"))
    if path == "/api/health" and not (
            _session_valid(request.cookies.get(SESSION_COOKIE)) if _auth_required() else local):
        return JSONResponse({"status": "ok"})
    if path.startswith("/api/") and path != "/api/health":
        if not _auth_required() and not local:
            return JSONResponse({"detail": "Configure CLIPPER_ADMIN_PASSWORD for remote access"}, status_code=403)
        # Block browser cross-site writes. Same-origin and the explicit dev
        # origins are permitted; non-browser API clients have no Origin.
        origin = request.headers.get("origin")
        if request.method not in ("GET", "HEAD", "OPTIONS") and origin:
            if origin != str(request.base_url).rstrip("/") and origin not in _BROWSER_ORIGINS:
                return JSONResponse({"detail": "Cross-origin write blocked"}, status_code=403)
    if (path.startswith("/api/") and path != "/api/health"
            and not path.startswith("/api/auth/")
            and _auth_required()
            and not _session_valid(request.cookies.get(SESSION_COOKIE))):
        return JSONResponse({"detail": "Authentication required"},
                            status_code=401)
    return await call_next(request)


# CORS is added AFTER the auth gate so it sits OUTSIDE it in the
# middleware stack: preflight requests (which carry no cookie) are
# answered by CORS before the gate runs, and the gate's 401 responses
# still carry the CORS headers the dev frontend needs to read them.
# allow_credentials + explicit origins (never a wildcard with
# credentials) so the session cookie works from the Vite dev server.
app.add_middleware(
    CORSMiddleware,
    allow_origins=_BROWSER_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── VRAM guard ──────────────────────────────────────────────────────────────
# A Whisper model that does not fit in GPU VRAM spills to shared system
# memory and transcription crawls (observed: large-v3 on a 4 GB RTX 3050
# took 132 minutes). We only DETECT and REPORT total VRAM here; the UI
# warns, and the user's model choice is never changed automatically.
_vram_cache: dict = {"checked": False, "gb": None}


def _gpu_vram_gb() -> float | None:
    """Total VRAM (GiB, 1 decimal) of the largest CUDA GPU, or None.

    Tries torch first (already a pipeline dependency when present), then
    nvidia-smi. Cached after the first call — VRAM does not change while
    the backend runs, and diagnostics is polled by the health panel.
    """
    if _vram_cache["checked"]:
        return _vram_cache["gb"]
    gb = None
    try:
        import torch
        if torch.cuda.is_available():
            total = max(
                torch.cuda.get_device_properties(i).total_memory
                for i in range(torch.cuda.device_count()))
            gb = round(total / 2**30, 1)
    except Exception:
        gb = None
    if gb is None:
        try:
            out = subprocess.run(
                ["nvidia-smi", "--query-gpu=memory.total",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=10)
            mib = [float(line.strip()) for line in out.stdout.splitlines()
                   if line.strip().replace(".", "", 1).isdigit()]
            if mib:
                gb = round(max(mib) / 1024, 1)
        except Exception:
            gb = None
    _vram_cache.update(checked=True, gb=gb)
    return gb


def _gpu_status() -> dict:
    """Live GPU name + VRAM used/total via nvidia-smi (Factory P0).
    All fields None when no NVIDIA GPU/tool is present — detection
    failure must never break health/diagnostics."""
    status = {"name": None, "vram_used_gb": None,
              "vram_total_gb": _gpu_vram_gb()}
    try:
        out = subprocess.run(
            ["nvidia-smi",
             "--query-gpu=name,memory.used,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10)
        line = out.stdout.strip().splitlines()[0]
        name, used, total = [part.strip() for part in line.split(",")]
        status["name"] = name or None
        status["vram_used_gb"] = round(float(used) / 1024, 2)
        status["vram_total_gb"] = round(float(total) / 1024, 1)
    except Exception:
        pass
    return status


@app.get("/api/health")
def health() -> dict:
    gpu = _gpu_status()
    return {"status": "ok", "pipeline_script": str(PIPELINE_SCRIPT),
            "pipeline_present": PIPELINE_SCRIPT.exists(),
            "gpu_vram_gb": gpu["vram_total_gb"],
            "gpu": gpu,
            # Factory P0: one GPU-heavy worker by default; expose the
            # pool/queue state so the UI can show what is running.
            "workers": {"active": _pool_active, "limit": _pool_limit,
                        "dispatcher_alive": _dispatcher.is_alive(),
                        "dispatch_failures": _dispatch_failures,
                        "queued": _job_queue.qsize()}}


def _referenced_uploads(jobs):
    return {Path(job["source_path"]).resolve() for job in jobs.values()
            if job.get("source_path")}


def _orphan_uploads(min_days: int) -> list[Path]:
    cutoff = time.time() - min_days * 86400
    jobs = _load_jobs()
    referenced = _referenced_uploads(jobs)
    candidates = []
    for path in UPLOADS_DIR.iterdir():
        job_id, separator, suffix = path.name.partition("_")
        if (re.fullmatch(r"[a-f0-9]{12}", job_id) and job_id not in jobs
                and separator and suffix and path.is_file() and not path.is_symlink()
                and path.resolve() not in referenced):
            try:
                if path.stat().st_mtime < cutoff:
                    candidates.append(path)
            except FileNotFoundError:
                pass
    return candidates


def _retention_days() -> int:
    try:
        return max(1, int(os.getenv("CLIPPER_UPLOAD_RETENTION_DAYS", "30")))
    except ValueError:
        return 30


@app.get("/api/storage")
def storage_status() -> dict:
    with _store_lock:
        paths = _orphan_uploads(_retention_days())
        sizes = [p.stat().st_size for p in paths if p.exists()]
    disk = shutil.disk_usage(DATA_DIR)
    return {"free_bytes": disk.free, "total_bytes": disk.total,
            "retention_days": _retention_days(), "eligible_files": len(sizes),
            "eligible_bytes": sum(sizes)}


@app.post("/api/storage/prune")
def prune_storage() -> dict:
    # No automatic deletion: explicit click, only old unreferenced uploads.
    deleted = freed = 0
    with _store_lock:
        for path in _orphan_uploads(_retention_days()):
            try:
                size = path.stat().st_size
                path.unlink()
                deleted += 1
                freed += size
            except OSError:
                continue
    return {"deleted": deleted, "freed_bytes": freed}


@app.get("/api/diagnostics")
def diagnostics() -> list[dict]:
    checks = []

    def check(name, ready, detail, fix):
        checks.append(dict(name=name, ready=bool(ready), detail=detail,
                           fix="" if ready else fix))

    face = False
    try:
        import cv2
        face = not cv2.CascadeClassifier(
            cv2.data.haarcascades + "haarcascade_frontalface_default.xml").empty()
    except Exception:
        pass
    check("Face tracking", face, "OpenCV Haar fallback" if face else "Unavailable",
          "Run python -m pip install opencv-python-headless and restart the backend.")
    try:
        import ctranslate2
        devices = ctranslate2.get_cuda_device_count()
    except Exception:
        devices = 0
    gpu = _gpu_status()
    vram_gb = gpu["vram_total_gb"]
    gpu_detail = f"{devices} CUDA devices"
    if gpu["name"]:
        gpu_detail = f"{gpu['name']} \u00b7 {gpu_detail}"
    if vram_gb is not None:
        gpu_detail += f" \u00b7 {vram_gb:.1f} GB VRAM"
        if gpu["vram_used_gb"] is not None:
            gpu_detail += f" ({gpu['vram_used_gb']:.1f} GB used)"
    gpu_detail += (f" \u00b7 workers {_pool_active}/{_pool_limit}"
                   f" \u00b7 queued {_job_queue.qsize()}")
    check("GPU / CUDA", devices, gpu_detail,
          "Use CPU or install the NVIDIA driver, CUDA runtime and faster-whisper. Check nvidia-smi and restart.")
    # Extra machine-readable field for the New Job VRAM guard; the health
    # panel renders name/detail as before.
    checks[-1]["vram_gb"] = vram_gb
    for name, var in [("Gemini", "GEMINI_API_KEY"), ("Coverr", "COVERR_API_KEY"),
                      ("Pexels", "PEXELS_API_KEY"), ("Pixabay", "PIXABAY_API_KEY")]:
        present = bool(os.getenv(var, "").strip())
        check(name, present, "Key set (untested)" if present else "Key not set (optional)",
              f"Set {var} in the backend environment and restart.")
    for name in ("YouTube", "Instagram"):
        configured, hint = _publish_setup(name.lower())
        check(name, configured, "Setup present (untested)" if configured else "Optional", hint)
    free = shutil.disk_usage(OUTPUTS_DIR).free / 2**30
    check("Storage", free >= 5 and os.access(OUTPUTS_DIR, os.W_OK), f"{free:.1f} GiB free",
          "Allow write access to the output directory and free at least 5 GiB.")
    count = feedback.summary()["total_rows"]
    check("Training data", count, f"{count} feedback rows",
          "Create a Review job and select candidates to record feedback.")
    return checks


@app.get("/api/auth/me", response_model=AuthState)
def auth_me(request: Request) -> AuthState:
    required = _auth_required()
    return AuthState(
        auth_required=required,
        authenticated=(not required)
        or _session_valid(request.cookies.get(SESSION_COOKIE)))


@app.post("/api/auth/login", response_model=AuthState)
def auth_login(payload: LoginRequest, response: Response) -> AuthState:
    if not _auth_required():
        # No gate configured — logging in is a harmless no-op.
        return AuthState(auth_required=False, authenticated=True)
    now = time.time()
    with _login_state_lock:
        blocked_until = _login_state["blocked_until"]
    if blocked_until > now:
        raise HTTPException(
            429, f"Too many failed attempts — try again in "
                 f"{int(blocked_until - now) + 1}s")
    expected = os.environ.get("CLIPPER_ADMIN_PASSWORD") or ""
    if not hmac.compare_digest(payload.password.encode("utf-8"), expected.encode("utf-8")):
        with _login_state_lock:
            _login_state["failures"] += 1
            if _login_state["failures"] >= 5:
                # 5 consecutive failures → lockout window. The counter
                # resets when the window starts, so a legitimate user
                # isn't locked out forever by an old burst.
                _login_state["blocked_until"] = now + _login_lockout_seconds()
                _login_state["failures"] = 0
        time.sleep(0.4)  # small artificial delay against brute force
        raise HTTPException(401, "Incorrect password")
    with _login_state_lock:
        _login_state["failures"] = 0
        _login_state["blocked_until"] = 0.0
    token = secrets.token_urlsafe(32)
    with _sessions_lock:
        _sessions[token] = now + SESSION_TTL_SECONDS
    response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_TTL_SECONDS,
                        httponly=True, samesite="lax", secure=_flag("CLIPPER_SECURE_COOKIE"), path="/")
    return AuthState(auth_required=True, authenticated=True)


@app.post("/api/auth/logout", response_model=AuthState)
def auth_logout(request: Request, response: Response) -> AuthState:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        with _sessions_lock:
            _sessions.pop(token, None)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return AuthState(auth_required=_auth_required(), authenticated=False)


# ── Clients (Series 4 workspaces) ────────────────────────────────────────────
@app.get("/api/clients", response_model=list[ClientOut])
def list_clients() -> list[ClientOut]:
    clients = _clients_map()
    with _store_lock:
        jobs = list(_load_jobs().values())
    ordered = sorted(clients.values(), key=lambda c: c["created_at"])
    return [_client_out(c, jobs) for c in ordered]


@app.post("/api/clients", response_model=ClientOut, status_code=201)
def create_client(payload: ClientCreate) -> ClientOut:
    client = {
        "id": uuid.uuid4().hex[:12],
        "name": payload.name.strip(),
        "default_caption_template": payload.default_caption_template,
        "default_brand_color": payload.default_brand_color,
        "notes": payload.notes,
        "created_at": time.time(),
    }
    with _clients_lock:
        clients = _load_clients()
        clients[client["id"]] = client
        _save_clients(clients)
    return _client_out(client)


@app.patch("/api/clients/{client_id}", response_model=ClientOut)
def update_client(client_id: str, payload: ClientUpdate) -> ClientOut:
    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    if "name" in updates:
        updates["name"] = updates["name"].strip()
    with _clients_lock:
        clients = _load_clients()
        client = clients.get(client_id)
        if client is None:
            raise HTTPException(404, "Client not found")
        client.update(updates)
        _save_clients(clients)
    return _client_out(client)


@app.delete("/api/clients/{client_id}", status_code=204)
def delete_client(client_id: str) -> None:
    """Delete a client WITHOUT touching its work: every job and monitor
    that referenced it simply becomes unassigned (client_id → null)."""
    with _clients_lock:
        clients = _load_clients()
        if clients.pop(client_id, None) is None:
            raise HTTPException(404, "Client not found")
        jobs = _load_jobs()
        monitors = _load_monitors()
        for records in (jobs, monitors):
            for record in records.values():
                if record.get("client_id") == client_id:
                    record["client_id"] = None
        state_store.save_many({CLIENTS_FILE: clients, JOBS_FILE: jobs, MONITORS_FILE: monitors})


@app.post("/api/jobs", response_model=JobOut, status_code=202)
async def create_job(request: Request) -> JobOut:
    """Create a job. Accepts JSON (youtube) or multipart form (upload)."""
    _check_disk_space()
    content_type = request.headers.get("content-type", "")
    source_path: Optional[str] = None
    yt_fields = {"video_id": None, "thumbnail_url": None, "embed_url": None}

    client_id: Optional[str] = None
    if content_type.startswith("multipart/form-data"):
        # Reject obvious oversized requests before multipart spooling.
        try:
            content_length = int(request.headers.get("content-length", "0"))
        except ValueError:
            raise HTTPException(400, "Invalid Content-Length")
        if content_length <= 0:
            raise HTTPException(411, "Uploads require a Content-Length header")
        if content_length > MAX_UPLOAD_BYTES + 1024**2:
            raise HTTPException(413, "Uploaded file exceeds the 8 GiB limit")
        if content_length:
            _check_disk_space(content_length)
        form = await request.form(max_files=1, max_fields=64)
        try:
            file = form.get("file")
            if not isinstance(file, UploadFile):
                raise HTTPException(422, "Choose a video to upload")
            client_id = str(form["client_id"]) if form.get("client_id") else None
            if client_id and _get_client(client_id) is None:
                raise HTTPException(422, "Unknown client_id — create the client first")
            if not file.size:
                raise HTTPException(422, "The uploaded file is empty")
            if file.size > MAX_UPLOAD_BYTES:
                raise HTTPException(413, "Uploaded file exceeds the 8 GiB limit")
            _check_disk_space(file.size)
            try:
                options = JobOptions(
                    num_clips=form.get("num_clips", 7),
                    language=form.get("language") or None,
                    model=str(form.get("model", "medium")),
                    caption_template=str(form.get("caption_template", "classic")),
                    brand_color=(str(form["brand_color"]) if form.get("brand_color") else None),
                    use_insights=str(form.get("use_insights", "")).lower()
                    in ("1", "true", "yes", "on"),
                    focus=str(form.get("focus", "mixed")),
                    selection_mode=str(form.get("selection_mode", "review")),
                    review_agent=str(form.get("review_agent", "assist")),
                    punch_in=str(form.get("punch_in", "")).lower()
                    in ("1", "true", "yes", "on"),
                    caption_emphasis=str(form.get("caption_emphasis", "")).lower()
                    in ("1", "true", "yes", "on"),
                    caption_emoji=str(form.get("caption_emoji", "")).lower()
                    in ("1", "true", "yes", "on"),
                    sfx=str(form.get("sfx", "")).lower()
                    in ("1", "true", "yes", "on"),
                    hook_overlay=str(form.get("hook_overlay", "")).lower()
                    in ("1", "true", "yes", "on"),
                    progress_bar=str(form.get("progress_bar", "")).lower()
                    in ("1", "true", "yes", "on"),
                    cta_card=str(form.get("cta_card", "")).lower()
                    in ("1", "true", "yes", "on"),
                    cta_text=(str(form["cta_text"])[:40]
                              if form.get("cta_text") else "Follow for more"),
                    thumbnail_style=str(form.get("thumbnail_style", "classic")),
                    broll=str(form.get("broll", "")).lower()
                    in ("1", "true", "yes", "on"),
                    layout=str(form.get("layout", "standard")),
                )
            except ValidationError as exc:
                issue = exc.errors()[0]
                raise HTTPException(422, f"{issue['loc'][0]}: {issue['msg']}") from exc
            job_id = uuid.uuid4().hex[:12]
            dest = UPLOADS_DIR / f"{job_id}_{Path(file.filename or 'upload.mp4').name}"
            try:
                with dest.open("wb") as output:
                    await run_in_threadpool(shutil.copyfileobj, file.file, output, 1024 * 1024)
            except BaseException:
                dest.unlink(missing_ok=True)
                raise
            source = file.filename or dest.name
            source_path = str(dest)
            source_type = "upload"
        finally:
            await form.close()
    else:
        try:
            payload = JobCreate(**(await request.json()))
        except Exception as exc:
            raise HTTPException(422, f"Invalid job body: {exc}")
        if payload.source_type != "youtube" or not payload.url:
            raise HTTPException(422, "JSON jobs require source_type='youtube' and a url")
        job_id = uuid.uuid4().hex[:12]
        source = _validated_youtube_url(payload.url)
        source_type = "youtube"
        options = payload.options
        yt_fields = _youtube_fields(source)
        client_id = payload.client_id

    if source_type == "youtube" and client_id and _get_client(client_id) is None:
        raise HTTPException(422, "Unknown client_id — create the client first")
    job = {
        "id": job_id,
        "source_type": source_type,
        "source": source,
        "source_path": source_path,
        "client_id": client_id,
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
        if client_id and not _get_client(client_id):
            if source_path:
                Path(source_path).unlink(missing_ok=True)
            raise HTTPException(422, "Client has been deleted")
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
    clients = _clients_map()
    return [_job_out(j, clients) for j in jobs]


@app.get("/api/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: str) -> JobOut:
    job = _get_job(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    # Refresh the live step for the detail view — except during a
    # selection render: the pipeline already exited at the review
    # pause, so its state file still says "Scoring complete —
    # awaiting selection" and would overwrite the "Rendering" step
    # select_candidates set, making a working render look stuck
    # (2026-12-11). Candidates stay on the record until the render
    # finishes, so they (or the explicit flag) mark that phase.
    if job["status"] == "running" and not (
            job.get("selection_rendering") or job.get("candidates")):
        step = _read_pipeline_step(job_id)
        if step and step != job.get("step"):
            job = _update_job(job_id, step=step) or job
    return _job_out(job)


# ── Publishing (Series 1: one-click publish via the existing CLI uploaders) ──
WEB_UPLOADER = REPO_ROOT / "pipeline" / "web_publish.py"
# Both uploader CLIs update the same history file and mutable credential caches.
_upload_lock = threading.Lock()
DEFAULT_HASHTAGS = "#Shorts #Viral #Trending"
PUBLISH_TIMEOUT_SECONDS = 900


def _publish_setup(platform: str) -> tuple[bool, str]:
    """Is the platform's uploader configured? Returns (ok, hint-if-not).

    YouTube needs BOTH files in the repo root: without youtube_token.json
    the uploader would launch an interactive browser OAuth flow inside a
    subprocess, which can never complete — so a missing token counts as
    not set up. The web uploader uses the Instagram session path only.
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
           ("instagram_session.json", "instagram_config.json")):
        return True, ""
    return False, ("Add instagram_config.json (username + password) to the repo root — "
                   "see instagram_config.template.json — or sign in once so "
                   "instagram_session.json is created.")


def _update_clip_publish(job_id: str, clip_id: str, platform: str,
                         state: dict, expected_attempt: str) -> Optional[dict]:
    with _store_lock:
        jobs = _load_jobs()
        job = jobs.get(job_id)
        if job is None:
            return None
        clip = next((c for c in job.get("clips", []) if c["clip_id"] == clip_id), None)
        if clip is None:
            return None
        publish = clip.get("publish") or {}
        current = publish.get(platform, {})
        if current.get("attempt_id") != expected_attempt or current.get("status") != "publishing":
            return None
        state["attempt_id"] = expected_attempt
        publish[platform] = state
        clip["publish"] = publish
        state_store.save_many({JOBS_FILE: jobs}, [(job_id, clip_id, platform, state)])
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


# ── Factory P0: mandatory human approval ─────────────────────────────────────
def _clip_approval_status(clip: dict) -> str:
    return (clip.get("approval") or {}).get("status") or "pending"


def _set_clip_approval(job_id: str, clip_ids: list, decision: str) -> Optional[dict]:
    """Record the human's decision for one or more clips, persistently,
    with a timestamp. Returns the job, or None when job/clip missing.
    Only the approval endpoints call this — never the agent, monitors
    or any automatic path."""
    with _store_lock:
        jobs = _load_jobs()
        job = jobs.get(job_id)
        if job is None:
            return None
        if job["status"] != "done":
            raise HTTPException(409, "Wait for rendering to finish before changing approval.")
        by_id = {c["clip_id"]: c for c in job.get("clips", [])}
        if any(cid not in by_id for cid in clip_ids):
            return None
        for cid in clip_ids:
            clip = by_id[cid]
            if decision == "approved" and (clip.get("trim") or {}).get("status") == "rendering":
                raise HTTPException(409, "Wait for trimming to finish before approving.")
            if "publishing" in _clip_publish_statuses(clip):
                raise HTTPException(409, "Cannot change approval during an upload.")
            if _unresolved(clip) and decision != "approved":
                raise HTTPException(409, "Resolve the outstanding upload before changing approval.")
        state = {"status": decision,
                 "decided_at": time.time() if decision != "pending" else None}
        for cid in clip_ids:
            by_id[cid]["approval"] = dict(state)
        _save_jobs(jobs)
        return job


def _invalidate_clip_approval(job_id: str, clip_id: str) -> None:
    """A trim re-render changes the artefact the human approved, so the
    approval no longer applies: back to pending until re-approved."""
    _update_clip(job_id, clip_id,
                 approval={"status": "pending", "decided_at": None})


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


def _render_error_tail(output: str) -> str:
    """Useful tail of renderer output for the job error: FFmpeg's own
    last lines. render_clips prints "[Render][ERROR] FFmpeg failed:\n"
    followed by the last 1000 chars of FFmpeg stderr — the generic
    ERROR-line picker discarded exactly that part, leaving users (and
    us) with a bare "FFmpeg failed" and nothing to act on."""
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    for i, ln in enumerate(lines):
        if "FFmpeg failed" in ln:
            tail = lines[i + 1:] or [ln]
            return " | ".join(tail[-6:])[:700]
    return " | ".join(lines[-6:])[:700] if lines else "no renderer output"


def _publish_error_tail(output: str) -> str:
    """Short human reason from uploader output: prefer an ERROR line,
    else the last non-empty line (a traceback's final line is the
    exception message, which is the useful part)."""
    reason = output.casefold()
    if "invalid_grant" in reason:
        return ("YouTube authorization expired or was revoked (invalid_grant). "
                "Check the system clock. Run python pipeline/youtube_auth.py "
                "from the repo and sign in again with the channel owner account.")
    if any(code in reason for code in ("insufficientpermissions", "insufficient authentication scopes",
                                       "access_token_scope_insufficient", "insufficient_scope")) or (
            "403" in reason and "scope" in reason):
        return ("YouTube refused permission (403). Revoke this app in Google Account > "
                "Third-party connections. Run python pipeline/youtube_auth.py from the repo "
                "and grant upload and read access for the correct channel.")
    if "moviepy" in reason:
        return ("Instagram video processing needs MoviePy. In the backend environment run "
                'python -m pip install "moviepy<2" imageio-ffmpeg for moviepy.editor, '
                "then restart the backend and retry.")
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()
             and not ln.lstrip().startswith(('File "', 'Traceback ', '^'))]
    for ln in reversed(lines):
        if "ERROR" in ln or "Error" in ln:
            return ln[:300]
    return (lines[-1] if lines else "Uploader produced no output")[:300]


def _receipt(platform, provider_id):
    pattern = r"[A-Za-z0-9_-]{11}" if platform == "youtube" else r"[A-Za-z0-9_-]{5,64}"
    if not isinstance(provider_id, str) or not re.fullmatch(pattern, provider_id):
        raise ValueError("Invalid provider ID")
    url = (f"https://youtube.com/shorts/{provider_id}" if platform == "youtube"
           else f"https://www.instagram.com/reel/{provider_id}/")
    return {"status": "published", "provider_id": provider_id, "url": url,
            "published_at": time.time(), "retry_confirmation_required": False}


def _run_publish(job_id: str, clip_id: str, platform: str, attempt_id: str) -> None:
    """Serialize shared CLI writes. A missing receipt never authorizes another send."""
    with _upload_lock:
        job = _get_job(job_id)
        clip = next((c for c in (job or {}).get("clips", []) if c["clip_id"] == clip_id), None)
        current = ((clip or {}).get("publish") or {}).get(platform, {})
        if current.get("status") != "publishing" or current.get("attempt_id") != attempt_id:
            return
        state = {"status": "failed", "retry_confirmation_required": False}
        launched = False
        try:
            if job["status"] != "done" or _clip_approval_status(clip) != "approved":
                raise ValueError("Publish blocked: clip is not approved and ready.")
            path = OUTPUTS_DIR / job_id / clip["filename"]
            if not path.is_file():
                raise ValueError("Clip file is missing on disk")
            title, description, caption = _publish_text(clip)
            if not title:
                title = path.stem
                description = f"{title}\n\n{DEFAULT_HASHTAGS}"
                caption = f"{title} {DEFAULT_HASHTAGS} #Reels"
            cmd = [sys.executable, str(WEB_UPLOADER), "--video", str(path),
                   "--platform", platform, f"--title={title}",
                   f"--description={description}", f"--caption={caption}"]
            launched = True
            proc = _run_registered(
                job_id, cmd, cwd=str(REPO_ROOT), capture_output=True,
                env=dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8"),
                text=True, encoding="utf-8", errors="replace", timeout=PUBLISH_TIMEOUT_SECONDS)
            if proc.returncode:
                raise ValueError("Uploader exited without a verified receipt")
            result = json.loads(proc.stdout)
            if result["status"] == "uploaded":
                state = _receipt(platform, result["provider_id"])
            elif result["status"] == "not_sent":
                state["error"] = _publish_error_tail(str(result.get("error") or "Upload not started"))
            else:
                raise ValueError("Unconfirmed response")
        except Exception as exc:
            state.update(error=("Upload outcome unknown. Check the platform before retrying."
                                if launched else str(exc)), retry_confirmation_required=launched)
        saved = _update_clip_publish(job_id, clip_id, platform, state, attempt_id)
        if saved and state["status"] == "published":
            _record_publish(job_id, clip_id, platform, state["url"])


def _unresolved(clip):
    return any(st.get("status") == "publishing" or st.get("retry_confirmation_required")
               for st in (clip.get("publish") or {}).values())


@app.post("/api/jobs/{job_id}/clips/{clip_id}/approval",
          response_model=JobOut)
def set_clip_approval(job_id: str, clip_id: str,
                      payload: ApprovalRequest) -> JobOut:
    """Record the human's approve/reject decision for one clip.
    Publishing requires 'approved' (enforced in publish_clip and
    again in _run_publish)."""
    job = _set_clip_approval(job_id, [clip_id], payload.decision)
    if job is None:
        raise HTTPException(404, "Job or clip not found")
    return _job_out(job)


@app.post("/api/jobs/{job_id}/clips/approval", response_model=JobOut)
def bulk_set_clip_approval(job_id: str,
                           payload: BulkApprovalRequest) -> JobOut:
    """Bulk approve/reject — only ever this explicit user call."""
    job = _set_clip_approval(job_id, payload.clip_ids, payload.decision)
    if job is None:
        raise HTTPException(404, "Job or clip not found")
    return _job_out(job)


def _clip_publish_statuses(clip: dict) -> set:
    return {(state or {}).get("status")
            for state in (clip.get("publish") or {}).values()}


@app.post("/api/jobs/{job_id}/clips/reject-delete-all",
          response_model=RejectDeleteAllOut)
def reject_delete_all_clips(job_id: str) -> RejectDeleteAllOut:
    """Reject AND delete every clip of one job — only ever this
    explicit user call (UI confirms with count + job name first).

    Safety: a clip already published on any platform is KEPT (its
    publish history and URL must not vanish), and a clip whose
    publish is in flight is kept too; both are counted in the
    response so the UI can report them. Deleted clips are recorded
    on the job (clip_deletions) with the rejected decision, and
    their rendered file, thumbnail and cached keyframes are removed.
    The job itself, its source and its log stay."""
    now = time.time()
    with _store_lock:
        jobs = _load_jobs()
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(404, "Job not found")
        if job.get("status") in ("queued", "running") or any(
                (c.get("trim") or {}).get("status") == "rendering" for c in job.get("clips", [])):
            raise HTTPException(409, "Wait for active rendering to finish before deleting clips.")
        kept, doomed = [], []
        skipped_published = skipped_publishing = 0
        for clip in job.get("clips", []):
            statuses = _clip_publish_statuses(clip)
            if "published" in statuses:
                kept.append(clip)
                skipped_published += 1
            elif _unresolved(clip):
                kept.append(clip)
                skipped_publishing += 1
            else:
                doomed.append(clip)
        history = job.setdefault("clip_deletions", [])
        for clip in doomed:
            history.append({
                "clip_id": clip.get("clip_id"),
                "title": clip.get("title"),
                "decision": "rejected",
                "deleted_at": now,
            })
        job["clips"] = kept
        _save_jobs(jobs)
    # Files go after the store is saved, outside the lock. A file
    # that cannot be removed (Windows lock) must not resurrect the
    # clip record — it is already gone from the job.
    out_dir = OUTPUTS_DIR / job_id
    for clip in doomed:
        names = [clip.get("filename"), clip.get("thumbnail_file")]
        paths = [out_dir / n for n in names if n]
        paths += _keyframe_paths(job_id, "clips",
                                 str(clip.get("clip_id")), clip)
        for path in paths:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
    return RejectDeleteAllOut(
        job=_job_out(job), deleted=len(doomed),
        skipped_published=skipped_published,
        skipped_publishing=skipped_publishing)


@app.post("/api/jobs/{job_id}/clips/{clip_id}/publish",
          response_model=JobOut, status_code=202)
def publish_clip(job_id: str, clip_id: str, payload: PublishRequest) -> JobOut:
    """Start (or report) a one-click publish of one clip to one platform.

    Publishing runs in a background thread; poll GET /api/jobs/{id} for the
    per-clip publish state. An unconfigured platform returns the
    not_configured state immediately instead of crashing.
    """
    platform = payload.platform
    configured, hint = _publish_setup(platform)
    with _store_lock:
        jobs = _load_jobs()
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(404, "Job not found")
        clip = next((c for c in job.get("clips", []) if c["clip_id"] == clip_id), None)
        if clip is None:
            raise HTTPException(404, "Clip not found")
        current = (clip.get("publish") or {}).get(platform) or {}
        uncertain = current.get("retry_confirmation_required", False)
        resolving = payload.existing_provider_id is not None
        start = False
        if uncertain or payload.attempt_id or resolving or payload.confirm_retry_unknown:
            if not uncertain or not payload.attempt_id or payload.attempt_id != current.get("attempt_id"):
                raise HTTPException(409, "Refresh and verify the latest upload attempt.")
            if resolving == payload.confirm_retry_unknown:
                raise HTTPException(409, "Record the existing post or confirm it was not posted.")
        if resolving:
            try:
                state = _receipt(platform, payload.existing_provider_id)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            state.update(attempt_id=payload.attempt_id, reconciled=True)
        elif current.get("status") in ("publishing", "published"):
            state = None
        else:
            if job["status"] != "done" or (clip.get("trim") or {}).get("status") == "rendering":
                raise HTTPException(409, "Wait for rendering to finish before publishing.")
            if _clip_approval_status(clip) != "approved":
                raise HTTPException(403, "Clip is not approved for publishing. Approve it first.")
            if uncertain and not configured:
                raise HTTPException(409, "Restore uploader configuration before retrying.")
            start = configured
            attempt = uuid.uuid4().hex
            state = {"status": "publishing" if start else "not_configured",
                     "attempt_id": attempt, "message": None if start else hint,
                     "retry_of": payload.attempt_id}
        if state is not None:
            clip.setdefault("publish", {})[platform] = state
            state_store.save_many({JOBS_FILE: jobs}, [(job_id, clip_id, platform, state)])
    if resolving:
        _record_publish(job_id, clip_id, platform, state["url"])
    if start:
        try:
            threading.Thread(target=_run_publish, args=(job_id, clip_id, platform, attempt),
                             daemon=True, name=f"publish-{platform}-{clip_id}").start()
        except RuntimeError:
            _update_clip_publish(job_id, clip_id, platform, {
                "status": "failed", "error": "Upload worker could not start",
                "retry_confirmation_required": False}, attempt)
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

    # Per-job render lock (Series 4): a trim collides only with renders
    # of the SAME job (same workdir → same ASS temp path), never with
    # other jobs' renders, which run in parallel in their own workdirs.
    render_lock = _render_lock_for(job_id)
    render_lock.acquire()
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
            # title feeds the Series 8 hook overlay in the renderer
            "title": clip.get("title") or "",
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
        # Trim re-renders honour the job's Series 8 interactive options.
        cmd += _interactive_args(opts)
        # Series 8 Step 5: re-plan b-roll for the trimmed range.
        try:
            transcript_words = json.loads(
                transcript_path.read_text(encoding="utf-8")).get("words", [])
        except (OSError, json.JSONDecodeError):
            transcript_words = []
        plan_path, b_status, b_message = _prepare_broll_plan(
            opts, [{"start": new_start, "end": new_end}],
            transcript_words, work)
        if b_status:
            _update_job(job_id, broll_status=b_status,
                        broll_message=b_message)
        if plan_path:
            cmd += ["--broll-plan", str(plan_path)]
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONUNBUFFERED"] = "1"  # live log/% streaming, no block buffering
        env["PYTHONIOENCODING"] = "utf-8"
        # Run the renderer with the job's workdir as CWD: its one
        # CWD-relative path — the temp ASS file (./temp_work/_temp_*.ass)
        # — then lands in the job's private temp_work/, isolated from
        # every other job's renders.
        workdir = _prepare_workdir(job_id)
        try:
            proc = _run_registered(
                job_id, cmd, cwd=str(workdir), env=env, capture_output=True,
                text=True, encoding="utf-8", errors="replace",
                timeout=TRIM_TIMEOUT_SECONDS)
            output = (proc.stdout or "") + (proc.stderr or "")
        except subprocess.TimeoutExpired as exc:
            _write_render_log(work, _timeout_output(exc))
            fail(f"Re-render timed out after {TRIM_TIMEOUT_SECONDS}s")
            return
        except Exception as exc:  # renderer failed to even start
            _write_render_log(work, f"renderer failed to start: {exc}")
            fail(f"Could not start the renderer: {exc}")
            return
        _write_render_log(work, output)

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
            fail(_render_error_tail(output) if output
                 else "The renderer produced no file")
            return

        target = out_dir / clip["filename"]
        os.replace(produced, target)
        _update_clip(job_id, clip_id,
                     clip_key=clip.get("clip_key") or feedback.clip_key(
                         job_id, clip.get("start"), clip.get("end")),
                     start=new_start, end=new_end,
                     duration=round(new_end - new_start, 1),
                     size_mb=round(target.stat().st_size / (1024 * 1024), 2),
                     tracking_mode=entry.get("tracking_mode"),
                     trim={"status": "idle", "error": None},
                     approval={"status": "pending", "decided_at": None})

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
            topts = (fresh or {}).get("options") or {}
            name = _make_thumbnail(
                job_id, fclip,
                style=topts.get("thumbnail_style", "classic"),
                brand_color=topts.get("brand_color"),
                emoji=bool(topts.get("caption_emphasis")
                           and topts.get("caption_emoji")))
            if name:
                _update_clip(job_id, clip_id, thumbnail_file=name)
    finally:
        # Keep _trim_<clip>/render.log for diagnosis (next trim wipes
        # the tree at its start); drop only rendered/partial MP4s.
        for _mp4 in work.rglob("*.mp4"):
            _mp4.unlink(missing_ok=True)
        render_lock.release()


@app.post("/api/jobs/{job_id}/clips/{clip_id}/trim",
          response_model=JobOut, status_code=202)
def trim_clip(job_id: str, clip_id: str, payload: TrimRequest) -> JobOut:
    """Shift one clip's start/end by the given deltas (seconds) and
    re-render just that clip in the background. Poll the job for the
    clip's trim state."""
    _check_disk_space()
    with _store_lock:
        jobs = _load_jobs()
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(404, "Job not found")
        clip = next((c for c in job.get("clips", []) if c["clip_id"] == clip_id), None)
        if clip is None:
            raise HTTPException(404, "Clip not found")
        if job["status"] != "done":
            raise HTTPException(409, "Wait for rendering to finish before trimming.")
        if (clip.get("trim") or {}).get("status") == "rendering":
            raise HTTPException(409, "Trim already queued or running")
        if _unresolved(clip) or "published" in _clip_publish_statuses(clip):
            raise HTTPException(409, "Published or unresolved media cannot be trimmed. Create a new job to edit it.")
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
        clip["trim"] = {"status": "rendering", "error": None}
        clip["approval"] = {"status": "pending", "decided_at": None}
        _save_jobs(jobs)
    _schedule_render(job_id, _run_trim, clip_id, new_start, new_end)
    return _job_out(_get_job(job_id) or job)


@app.get("/api/jobs/{job_id}/clips/{clip_id}/render.log")
def clip_render_log(job_id: str, clip_id: str) -> Response:
    job = _get_job(job_id)
    clip = next((c for c in (job or {}).get("clips", []) if c["clip_id"] == clip_id), None)
    if not clip or not clip_id.isdecimal():
        raise HTTPException(404, "Unknown clip")
    base = OUTPUTS_DIR / job_id
    paths = [base / f"_trim_{clip_id}" / "render.log"]
    candidate = str(clip.get("candidate_id", ""))
    if candidate.isdecimal():
        paths.append(base / "_select" / ("cand" + candidate) / "render.log")
    paths.append(LOG_DIR / (job_id + ".log"))
    for path in paths:
        if path.is_file() and path.resolve().is_relative_to(DATA_DIR.resolve()):
            with path.open("rb") as handle:
                handle.seek(max(0, path.stat().st_size - 1024*1024))
                content = _safe_log(handle.read().decode("utf-8", errors="replace"))
            return Response(content, media_type="text/plain", headers={
                "Content-Disposition": 'attachment; filename="render.log"',
                "Cache-Control": "no-store"})
    raise HTTPException(404, "No render log was retained for this clip.")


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


@app.get("/api/jobs/{job_id}/clips/{clip_id}/keyframes")
def clip_keyframes(job_id: str, clip_id: str) -> dict:
    """Factory P1: start/mid/end keyframes of a rendered clip,
    extracted lazily via ffmpeg and cached beside the clip.
    Unknown job/clip -> 404; extraction failure (missing file,
    no ffmpeg, decode error) -> {"keyframes": []}, never an error
    that could break the job or the review screen."""
    job = _get_job(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    clip = next((c for c in job.get("clips", []) if c["clip_id"] == clip_id), None)
    if clip is None:
        raise HTTPException(404, "Clip not found")
    source = OUTPUTS_DIR / job_id / (clip.get("filename") or "")
    return {"keyframes": _extract_keyframes(
        job_id, "clips", clip_id, source, 0.0,
        float(clip.get("duration") or 0), clip)}


@app.get("/api/jobs/{job_id}/candidates/{candidate_id}/keyframes")
def candidate_keyframes(job_id: str, candidate_id: str) -> dict:
    """Factory P1: start/mid/end keyframes of a review candidate,
    cut from the job's source video at the candidate's range and
    cached in the job output dir. Same fail-soft contract as the
    clip endpoint: unknown job/candidate -> 404, any extraction
    failure -> {"keyframes": []}."""
    job = _get_job(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    cand = next((c for c in job.get("candidates", [])
                 if c["candidate_id"] == candidate_id), None)
    if cand is None:
        raise HTTPException(404, "Candidate not found")
    source = Path(job["source_path"]) if job.get("source_path") else None
    start = float(cand.get("start") or 0)
    duration = float(cand.get("duration")
                     or (float(cand.get("end") or start) - start))
    return {"keyframes": _extract_keyframes(
        job_id, "candidates", candidate_id, source, start, duration)}


@app.get("/api/jobs/{job_id}/{kind}/{ident}/keyframes/{index}")
def keyframe_file(job_id: str, kind: str, ident: str,
                  index: int) -> FileResponse:
    """Serve one cached keyframe JPEG (index 0=start, 1=mid, 2=end).
    The path is derived from the stored clip/candidate, never from
    user-supplied filenames."""
    if kind not in ("clips", "candidates") or index not in (0, 1, 2):
        raise HTTPException(404, "Keyframe not found")
    job = _get_job(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    clip = None
    if kind == "clips":
        clip = next((c for c in job.get("clips", [])
                     if c["clip_id"] == ident), None)
        if clip is None:
            raise HTTPException(404, "Clip not found")
    elif not any(c["candidate_id"] == ident
                 for c in job.get("candidates", [])):
        raise HTTPException(404, "Candidate not found")
    path = _keyframe_paths(job_id, kind, ident, clip)[index]
    if not path.is_file():
        raise HTTPException(404, "Keyframe not extracted yet")
    return FileResponse(path, media_type="image/jpeg", filename=path.name)


@app.post("/api/jobs/{job_id}/select", response_model=JobOut, status_code=202)
def select_candidates(job_id: str, payload: SelectRequest) -> JobOut:
    """Series 5 review mode: render the candidates the user picked.

    409 unless the job is awaiting selection; 422 on unknown candidate
    ids. Rendering runs in the background — poll the job; it completes
    as a normal done job whose clips are the selected ones, in pick
    order."""
    _check_disk_space()
    if len(set(payload.candidate_ids)) != len(payload.candidate_ids):
        raise HTTPException(422, "Duplicate candidate IDs")
    with _store_lock:
        jobs = _load_jobs()
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(404, "Job not found")
        if job.get("status") != "awaiting_selection":
            raise HTTPException(
                409, "This job is not awaiting a selection — only review-mode "
                     "jobs paused after scoring accept one.")
        by_id = {c["candidate_id"]: c for c in job.get("candidates") or []}
        unknown = [cid for cid in payload.candidate_ids if cid not in by_id]
        if unknown:
            raise HTTPException(422, f"Unknown candidate id(s): {', '.join(unknown)}")
        selected = [by_id[cid] for cid in payload.candidate_ids]
        job.update(status="running", step="Rendering", error=None, selection_rendering=True)
        _save_jobs(jobs)
    _record_review_decisions(job, payload.candidate_ids)
    _record_agent_decisions(job, payload.candidate_ids)
    _schedule_render(job_id, _run_selection_render, selected)
    return _job_out(_get_job(job_id) or job)


@app.post("/api/jobs/{job_id}/pause", response_model=JobOut)
def pause_job(job_id: str) -> JobOut:
    """Pause a queued or running job. Queued: it will not start until
    resumed (and does not block the GPU worker). Running: the current
    stage (download/transcribe/score/render) finishes, then the
    pipeline holds before the next stage with the GPU free."""
    job = _get_job(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    if job.get("status") not in ("queued", "running"):
        raise HTTPException(
            409, "Only a queued or running job can be paused.")
    _set_pause_flag(job_id, True)
    # A queued job is stopped the moment the flag lands; a running one
    # reports paused=True only when it reaches the stage boundary.
    updated = _update_job(
        job_id, pause_requested=True,
        paused=job.get("status") == "queued" or bool(job.get("paused")))
    return _job_out(updated or job)


@app.post("/api/jobs/{job_id}/resume", response_model=JobOut)
def resume_job(job_id: str) -> JobOut:
    job = _get_job(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    if not job.get("pause_requested"):
        raise HTTPException(409, "This job is not paused.")
    _set_pause_flag(job_id, False)
    updated = _update_job(job_id, pause_requested=False, paused=False)
    return _job_out(updated or job)


@app.delete("/api/jobs/{job_id}", status_code=204)
def delete_job(job_id: str, delete_source: bool = False) -> None:
    with _store_lock:
        jobs = _load_jobs()
        job = jobs.pop(job_id, None)
        if job is None:
            raise HTTPException(404, "Job not found")
        if any(_unresolved(c) for c in job.get("clips", [])):
            raise HTTPException(409, "Resolve outstanding uploads before deleting the job.")
        receipts = [(job_id, c["clip_id"], platform, dict(st, archived=True))
                    for c in job.get("clips", []) for platform, st in c.get("publish", {}).items()
                    if st.get("status") == "published"]
        state_store.save_many({JOBS_FILE: jobs}, receipts)
    # The user's explicit Delete/Cancel click stops the work too:
    # kill the job's whole process tree (pipeline + ffmpeg/Whisper
    # children, or a trim/selection render, or an upload) and wait
    # for exit BEFORE removing files, so Windows file locks release.
    # Finished/queued jobs have nothing registered — unchanged.
    killed = _kill_job_processes(job_id)
    if killed:
        try:
            with open(LOG_DIR / f"{job_id}.log", "a",
                      encoding="utf-8") as log:
                log.write(f"[Backend] Job deleted by user — stopped "
                          f"{killed} running process tree(s).\n")
        except OSError:
            pass  # log may still be held open; it is deleted below
    # Remove rendered outputs + log + the job's private pipeline
    # workspace (Series 4: its scratch, its pipeline copy and ITS copy
    # of the download — with per-job workspaces the download belongs to
    # the job, so it goes with it). The user's uploaded original in
    # uploads/ is never touched, following Pack A's rule.
    shutil.rmtree(OUTPUTS_DIR / job_id, ignore_errors=True)
    shutil.rmtree(_job_workdir(job_id), ignore_errors=True)
    with _render_locks_guard:
        _render_locks.pop(job_id, None)
    if delete_source and job.get("source_type") == "upload" and job.get("source_path"):
        owned = Path(job["source_path"])
        with _store_lock:
            if (owned.parent.resolve() == UPLOADS_DIR.resolve()
                    and owned.name.startswith(job_id + "_") and not owned.is_symlink()
                    and owned.is_file() and owned.resolve() not in _referenced_uploads(_load_jobs())):
                owned.unlink(missing_ok=True)
    path = LOG_DIR / f"{job_id}.log"
    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        # Windows keeps a running worker's log open until its process exits.
        def retry_cleanup():
            for _ in range(120):
                time.sleep(1)
                try:
                    path.unlink(missing_ok=True)
                    return
                except PermissionError:
                    continue
        threading.Thread(target=retry_cleanup, daemon=True).start()


# ═══════════════════════════════════════════════════════════════════════════
# Series 3 — Automation. Design rule (user requirement): automation NEVER
# happens directly or by default. Every automated path sits behind an
# explicit user option: monitors default to "notify" mode (a human clicks
# "Clip this" before any job exists), "auto" must be deliberately chosen,
# the insights scoring bias is an unticked checkbox, and live sessions are
# started by hand.
# ═══════════════════════════════════════════════════════════════════════════

def _new_job(source_type: str, source: str, options: dict,
                  source_path: Optional[str] = None,
                  origin: Optional[dict] = None,
                  client_id: Optional[str] = None) -> dict:
    """Build a job record — the shared path for monitor- and
    live-created jobs (the POST /api/jobs endpoint builds its own record
    because it also handles the upload stream)."""
    job_id = uuid.uuid4().hex[:12]
    yt_fields = (_youtube_fields(source) if source_type == "youtube"
                 else {"video_id": None, "thumbnail_url": None, "embed_url": None})
    job = {
        "id": job_id,
        "source_type": source_type,
        "source": source,
        "source_path": source_path,
        "client_id": client_id,
        **yt_fields,
        "status": "queued",
        "step": None,
        "error": None,
        "created_at": time.time(),
        "started_at": None,
        "finished_at": None,
        "options": options,
        "clips": [],
        "origin": origin,
    }
    return job


def _register_job(source_type: str, source: str, options: dict,
                  source_path: Optional[str] = None, origin: Optional[dict] = None,
                  client_id: Optional[str] = None) -> dict:
    job = _new_job(source_type, source, options, source_path, origin, client_id)
    job_id = job["id"]
    with _store_lock:
        jobs = _load_jobs()
        jobs[job_id] = job
        _save_jobs(jobs)
    _job_queue.put(job_id)
    return job


# ── Opening-pattern classification + insights ────────────────────────────────
_QUESTION_WORDS = {
    "what", "why", "how", "when", "where", "who", "which", "did", "do",
    "does", "is", "are", "was", "were", "can", "could", "would", "will",
}


def _opening_pattern(text: str) -> str:
    """Classify a clip's opening (its hook title, i.e. the transcript's
    opening words) as 'question' | 'number' | 'statement'. Mirrors
    pipeline/score_clips.py's classifier — the two must agree, since the
    insights pick the pattern and the scorer boosts it."""
    words = [w.strip(".,!?\"'").lower() for w in (text or "").split()]
    words = [w for w in words if w]
    if not words:
        return "statement"
    if words[0] in _QUESTION_WORDS or "?" in (text or ""):
        return "question"
    if any(any(ch.isdigit() for ch in w) for w in words[:3]):
        return "number"
    return "statement"


def _insights_summary() -> dict:
    """Aggregate published-clip performance by opening pattern.

    Dead-simple math, sample sizes always reported: per bucket the clip
    count, total views and average views. `boost_pattern` is set only
    when the best bucket averages >= 1.5x the overall average AND has
    >= 3 clips — below that the data is too thin to bias anything.
    """
    with _store_lock:
        jobs = list(_load_jobs().values())
    buckets: dict[str, dict] = {}
    total_views = 0
    total_clips = 0
    for job in jobs:
        for clip in job.get("clips") or []:
            stats = clip.get("stats")
            if not stats:
                continue
            pattern = _opening_pattern(clip.get("title") or "")
            bucket = buckets.setdefault(pattern, {"clips": 0, "total_views": 0})
            views = int(stats.get("views") or 0)
            bucket["clips"] += 1
            bucket["total_views"] += views
            total_views += views
            total_clips += 1
    for bucket in buckets.values():
        bucket["avg_views"] = (round(bucket["total_views"] / bucket["clips"], 1)
                               if bucket["clips"] else 0.0)
    overall = round(total_views / total_clips, 1) if total_clips else 0.0
    best = None
    for name, bucket in buckets.items():
        if bucket["clips"] and (best is None
                                 or bucket["avg_views"] > buckets[best]["avg_views"]):
            best = name
    boost = None
    if (best is not None and buckets[best]["clips"] >= 3 and overall > 0
            and buckets[best]["avg_views"] >= 1.5 * overall):
        boost = best
    return {
        "buckets": buckets,
        "best_bucket": best,
        "overall_avg_views": overall,
        "total_clips_with_stats": total_clips,
        "boost_pattern": boost,
        "boost_qualified": boost is not None,
    }


@app.get("/api/insights")
def get_insights() -> dict:
    """Published-clip performance by opening pattern (see _insights_summary)."""
    return _insights_summary()


# ── Series 6: feedback dataset access ────────────────────────────────────────
@app.get("/api/feedback/summary")
def feedback_summary() -> dict:
    """Dataset counts: total rows, per-type counts, the review
    selected/rejected split, and how many distinct clips carry an
    outcome (performance) label. See feedback.py + web/README.md."""
    return feedback.summary()


@app.get("/api/reviewer/report-card")
def reviewer_report_card() -> dict:
    """Series 7 report card: agent-vs-human agreement from
    agent_decision feedback rows. agreement_rate is null until the
    agent has made at least one decided (approve/reject-gate) call
    the human then confirmed or overrode — clean empty state."""
    return reviewer.agreement_report(feedback.read_rows())


@app.get("/api/feedback/export")
def feedback_export():
    """Download the whole feedback dataset as JSONL (one event per
    line). An empty dataset downloads as an empty file. Same auth
    posture as every other /api route (the Series 4 gate)."""
    if feedback.FEEDBACK_FILE.exists():
        return FileResponse(feedback.FEEDBACK_FILE,
                            media_type="application/x-ndjson",
                            filename="feedback.jsonl")
    return Response(
        content="", media_type="application/x-ndjson",
        headers={"Content-Disposition": 'attachment; filename="feedback.jsonl"'})


# ── YouTube stats refresh (fetch_stats.py's mechanism) ───────────────────────
def _youtube_stats_via_fetch_stats(video_ids: list[str]) -> Optional[dict]:
    """Fetch statistics for the given video ids using
    pipeline/fetch_stats.py's own auth mechanism — the stored OAuth token
    (youtube_token.json, created by youtube_auth.py) loaded through that
    module's `_stored_credentials()` — plus the YouTube Data API.
    Returns {video_id: {views, likes, comments, fetched_at}}, or None
    when the auth isn't usable (the caller reports not_configured)."""
    if not (REPO_ROOT / "youtube_token.json").exists():
        return None
    try:
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "fetch_stats", REPO_ROOT / "pipeline" / "fetch_stats.py")
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        creds = module._stored_credentials()
    except Exception as exc:
        if "invalid_grant" in str(exc).lower():
            raise
        return None
    if creds is None:
        return None
    try:
        from googleapiclient.discovery import build
    except ImportError:
        return None
    youtube = build("youtube", "v3", credentials=creds)
    out: dict[str, dict] = {}
    for i in range(0, len(video_ids), 50):
        response = youtube.videos().list(
            part="statistics", id=",".join(video_ids[i:i + 50])).execute()
        for item in response.get("items", []):
            stats = item.get("statistics", {})
            out[item["id"]] = {
                "views": int(stats.get("viewCount", 0)),
                "likes": int(stats["likeCount"]) if "likeCount" in stats else None,
                "comments": (int(stats["commentCount"])
                             if "commentCount" in stats else None),
                "fetched_at": time.time(),
            }
    return out


@app.post("/api/jobs/{job_id}/refresh-stats", response_model=JobOut)
def refresh_stats(job_id: str) -> JobOut:
    """Refresh YouTube stats for this job's published clips.

    Mirrors the publish flow's honesty pattern: without the stored OAuth
    token the job lands in a clean not_configured state with the setup
    hint — never a 500, never invented numbers.
    """
    job = _get_job(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")

    targets: dict[str, str] = {}  # video_id -> clip_id
    for clip in job.get("clips", []):
        state = (clip.get("publish") or {}).get("youtube") or {}
        if state.get("status") == "published" and state.get("url"):
            vid = parse_youtube_id(state["url"])
            if vid:
                targets[vid] = clip["clip_id"]
    if not targets:
        _update_job(job_id, stats_status="no_published_clips",
                    stats_message="No clip of this job has been published "
                                  "to YouTube yet.")
        return _job_out(_get_job(job_id) or job)
    if not (REPO_ROOT / "youtube_token.json").exists():
        _update_job(job_id, stats_status="not_configured",
                    stats_message="Run pipeline/youtube_auth.py once to sign "
                                  "in — stats use the stored YouTube token "
                                  "(youtube_token.json).")
        return _job_out(_get_job(job_id) or job)
    try:
        fetched = _youtube_stats_via_fetch_stats(list(targets))
    except Exception as exc:
        _update_job(job_id, stats_status="failed",
                    stats_message=_publish_error_tail(str(exc)))
        return _job_out(_get_job(job_id) or job)
    if fetched is None:
        _update_job(job_id, stats_status="not_configured",
                    stats_message="The stored YouTube token is not usable — "
                                  "run pipeline/youtube_auth.py to sign in again.")
        return _job_out(_get_job(job_id) or job)

    refreshed: list[tuple[dict, dict]] = []
    with _store_lock:
        jobs = _load_jobs()
        stored = jobs.get(job_id)
        if stored is not None:
            for clip in stored.get("clips", []):
                vid = next((v for v, cid in targets.items()
                            if cid == clip["clip_id"]), None)
                if vid and vid in fetched:
                    clip["stats"] = fetched[vid]
                    refreshed.append((dict(clip), fetched[vid]))
            _save_jobs(jobs)
    # Series 6: refreshed stats are the dataset's outcome labels.
    for _clip, _stats in refreshed:
        _record_performance(job_id, _clip, _stats)
    _update_job(job_id, stats_status="done", stats_message=None)
    return _job_out(_get_job(job_id) or job)


# ── Channel auto-monitor ─────────────────────────────────────────────────────
MONITORS_FILE = DATA_DIR / "monitors.json"
_monitors_lock = _store_lock


class MonitorOptions(BaseModel):
    num_clips: int = Field(default=7, ge=1, le=25)
    caption_template: str = Field(default="classic", pattern="^(classic|bold|minimal)$")
    brand_color: Optional[str] = Field(default=None, pattern="^#?[0-9a-fA-F]{6}$")


class MonitorCreate(BaseModel):
    channel_input: str = Field(min_length=3, max_length=300)
    # "notify" is the DEFAULT and the safe mode: new videos are only
    # flagged as pending. "auto" (jobs created without a click) must be
    # chosen deliberately in the create form.
    mode: str = Field(default="notify", pattern="^(notify|auto)$")
    enabled: bool = True
    options: MonitorOptions = MonitorOptions()
    # Series 4: the workspace this monitor (and the jobs it creates)
    # belongs to. Null = personal / unassigned.
    client_id: Optional[str] = None


class MonitorUpdate(BaseModel):
    enabled: Optional[bool] = None
    mode: Optional[str] = Field(default=None, pattern="^(notify|auto)$")


class PendingVideo(BaseModel):
    video_id: str
    title: Optional[str] = None
    url: str
    detected_at: float = 0.0


class MonitorOut(BaseModel):
    id: str
    channel_input: str
    channel_name: str
    mode: str  # notify | auto
    enabled: bool
    baseline_video_id: Optional[str] = None
    seen_video_ids: list[str] = []
    pending_videos: list[PendingVideo] = []
    options: MonitorOptions
    last_checked_at: Optional[float] = None
    last_job_id: Optional[str] = None
    created_at: float
    # Series 4 workspace (name resolved at read time, like jobs).
    client_id: Optional[str] = None
    client_name: Optional[str] = None


def _load_monitors() -> dict[str, dict]:
    return state_store.load(MONITORS_FILE)


def _save_monitors(monitors: dict[str, dict]) -> None:
    state_store.save(MONITORS_FILE, monitors)


def _get_monitor(monitor_id: str) -> Optional[dict]:
    with _monitors_lock:
        return _load_monitors().get(monitor_id)


def _update_monitor(monitor_id: str, **updates) -> Optional[dict]:
    with _monitors_lock:
        monitors = _load_monitors()
        monitor = monitors.get(monitor_id)
        if monitor is None:
            return None
        monitor.update(updates)
        _save_monitors(monitors)
        return monitor


def _monitor_out(monitor: dict, clients: Optional[dict] = None) -> MonitorOut:
    data = {k: monitor[k] for k in MonitorOut.model_fields if k in monitor}
    if monitor.get("client_id"):
        if clients is None:
            clients = _clients_map()
        client = clients.get(monitor["client_id"])
        data["client_name"] = client.get("name") if client else None
    else:
        data["client_name"] = None
    return MonitorOut(**data)


def _channel_feed_url(channel_input: str) -> str:
    raw = (channel_input or "").strip()
    if re.fullmatch(r"UC[A-Za-z0-9_-]{22}", raw):
        return f"https://www.youtube.com/channel/{raw}/videos"
    if re.fullmatch(r"@?[\w.-]{2,100}", raw, re.UNICODE):
        return f"https://www.youtube.com/@{raw.lstrip('@')}/videos"
    url = _validated_youtube_url(raw, channel=True).rstrip("/")
    return re.sub(r"/streams$", "/videos", url) if url.endswith(("/videos", "/streams")) else url + "/videos"


def _list_channel_uploads(channel_input: str, limit: int = 8) -> dict:
    """Latest uploads of a channel via yt-dlp's flat playlist — NO API
    key, no account. Returns {"channel_name", "channel_id", "entries":
    [{"video_id", "title", "url"}, …]} newest first. Raises on failure;
    callers decide what a failure means (creation falls back to the raw
    input as the name; a poll just records the check time).

    Kept as a single module-level helper so the smoke test can stub the
    network out entirely.
    """
    url = _channel_feed_url(channel_input)
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONUNBUFFERED"] = "1"  # live log/% streaming, no block buffering
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [sys.executable, "-m", "yt_dlp", "--flat-playlist",
         "--dump-single-json", "--playlist-end", str(limit),
         "--no-warnings", url],
        cwd=str(REPO_ROOT), env=env, capture_output=True,
        text=True, encoding="utf-8", errors="replace", timeout=180)
    if proc.returncode != 0:
        raise RuntimeError(
            f"yt-dlp channel listing failed (code {proc.returncode})")
    data = json.loads(proc.stdout)
    entries = []
    for entry in data.get("entries") or []:
        vid = entry.get("id")
        if not vid:
            continue
        entry_url = entry.get("url") or ""
        if not entry_url.startswith("http"):
            entry_url = f"https://www.youtube.com/watch?v={vid}"
        entries.append({"video_id": vid, "title": entry.get("title"),
                        "url": entry_url})
    return {
        "channel_name": (data.get("channel") or data.get("uploader")
                         or data.get("title")),
        "channel_id": data.get("channel_id"),
        "entries": entries,
    }


def _monitor_job_options(monitor: dict) -> dict:
    opts = monitor.get("options") or {}
    return JobOptions(
        num_clips=opts.get("num_clips", 7),
        caption_template=opts.get("caption_template", "classic"),
        brand_color=opts.get("brand_color"),
        # Series 5: automation-created jobs never pause for a human
        # pick — the monitor's own mode (notify/auto) is the gate the
        # user chose. Explicit, not the JobOptions default.
        selection_mode="auto",
        review_agent="off",
    ).model_dump()


def _commit_monitor_job(monitors, monitor, video):
    """Caller owns the store lock. Claim the video and job atomically."""
    job = _new_job(
        "youtube", video["url"], _monitor_job_options(monitor),
        origin={"type": "monitor", "monitor_id": monitor["id"],
                "channel_name": monitor.get("channel_name") or monitor["channel_input"]},
        client_id=monitor.get("client_id"))
    jobs = _load_jobs()
    jobs[job["id"]] = job
    monitor["last_job_id"] = job["id"]
    state_store.save_many({MONITORS_FILE: monitors, JOBS_FILE: jobs})
    _job_queue.put(job["id"])
    return job


def _monitor_poll_once() -> None:
    """One poll over every enabled monitor. Mode decides what a new
    video means:
      · notify (default) — the video is recorded as PENDING on the
        monitor and a Telegram ping goes out if configured. NO job is
        created; a human clicks "Clip this" first.
      · auto — exactly one job (newest video) is created per poll, and
        the video is marked seen immediately so a crash can't
        double-create it.
    """
    with _monitors_lock:
        monitors = list(_load_monitors().values())
    for monitor in monitors:
        if not monitor.get("enabled", True):
            continue
        try:
            listing = _list_channel_uploads(monitor["channel_input"])
        except Exception:
            _update_monitor(monitor["id"], last_checked_at=time.time())
            continue
        # The network lookup may have taken minutes. Never write its old snapshot.
        with _monitors_lock:
            records = _load_monitors()
            current = records.get(monitor["id"])
            if not current or not current.get("enabled", True):
                continue
            current["last_checked_at"] = time.time()
            if listing.get("channel_name"):
                current["channel_name"] = listing["channel_name"]
            seen = current.setdefault("seen_video_ids", [])
            pending = current.setdefault("pending_videos", [])
            known = set(seen) | {p["video_id"] for p in pending} | {current.get("baseline_video_id")}
            new = []
            for entry in listing["entries"]:
                if entry["video_id"] not in known:
                    known.add(entry["video_id"])
                    new.append(entry)
            if new and current.get("mode") == "auto":
                seen.append(new[0]["video_id"])
                _commit_monitor_job(records, current, new[0])
                continue
            for entry in new:
                pending.append({"video_id": entry["video_id"], "title": entry.get("title"),
                                "url": entry["url"], "detected_at": time.time()})
            _save_monitors(records)
        if new:
            name = current.get("channel_name") or current["channel_input"]
            first = new[0].get("title") or new[0]["url"]
            extra = f" (+{len(new) - 1} more)" if len(new) > 1 else ""
            _telegram_notify(f"🔔 New video on {name}: {first[:80]}{extra} — "
                             "open Clipper and click “Clip this” to clip it.")


def _monitor_loop() -> None:
    """Daemon: poll every CLIPPER_MONITOR_POLL_MINUTES (default 15).
    Sleeps first — a restart must not hammer channels — and never lets
    a poll failure kill the thread."""
    while True:
        try:
            minutes = float(os.environ.get("CLIPPER_MONITOR_POLL_MINUTES", "15"))
        except ValueError:
            minutes = 15.0
        time.sleep(max(1.0, minutes) * 60)
        try:
            _monitor_poll_once()
        except Exception:
            pass


_monitor_thread = threading.Thread(target=_monitor_loop, daemon=True,
                                   name="channel-monitor")


@app.get("/api/monitors", response_model=list[MonitorOut])
def list_monitors() -> list[MonitorOut]:
    with _monitors_lock:
        monitors = list(_load_monitors().values())
    monitors.sort(key=lambda m: m["created_at"], reverse=True)
    clients = _clients_map()
    return [_monitor_out(m, clients) for m in monitors]


@app.post("/api/monitors", response_model=MonitorOut, status_code=201)
def create_monitor(payload: MonitorCreate) -> MonitorOut:
    """Add a channel monitor. The channel's CURRENT latest video becomes
    the baseline and is marked seen — adding a monitor never creates a
    job and never floods the queue with the channel's backlog. (The UI
    offers "Clip latest now" as a separate, explicit action.)"""
    if payload.client_id and _get_client(payload.client_id) is None:
        raise HTTPException(422, "Unknown client_id — create the client first")
    _channel_feed_url(payload.channel_input)  # reject invalid inputs before polling
    channel_name = payload.channel_input
    baseline = None
    seen: list[str] = []
    try:
        listing = _list_channel_uploads(payload.channel_input)
        entries = listing["entries"]
        if entries:
            baseline = entries[0]["video_id"]
            seen = [e["video_id"] for e in entries]
        if listing.get("channel_name"):
            channel_name = listing["channel_name"]
    except Exception:
        pass  # unresolvable channel: keep the raw input as the name
    monitor = {
        "id": uuid.uuid4().hex[:12],
        "channel_input": payload.channel_input,
        "channel_name": channel_name,
        "mode": payload.mode,
        "enabled": payload.enabled,
        "baseline_video_id": baseline,
        "seen_video_ids": seen,
        "pending_videos": [],
        "options": payload.options.model_dump(),
        "client_id": payload.client_id,
        "last_checked_at": time.time(),
        "last_job_id": None,
        "created_at": time.time(),
    }
    with _monitors_lock:
        monitors = _load_monitors()
        if payload.client_id and not _get_client(payload.client_id):
            raise HTTPException(422, "Client has been deleted")
        monitors[monitor["id"]] = monitor
        _save_monitors(monitors)
    return _monitor_out(monitor)


@app.patch("/api/monitors/{monitor_id}", response_model=MonitorOut)
def update_monitor(monitor_id: str, payload: MonitorUpdate) -> MonitorOut:
    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    monitor = _update_monitor(monitor_id, **updates) if updates else _get_monitor(monitor_id)
    if monitor is None:
        raise HTTPException(404, "Monitor not found")
    return _monitor_out(monitor)


@app.delete("/api/monitors/{monitor_id}", status_code=204)
def delete_monitor(monitor_id: str) -> None:
    with _monitors_lock:
        monitors = _load_monitors()
        if monitors.pop(monitor_id, None) is None:
            raise HTTPException(404, "Monitor not found")
        _save_monitors(monitors)


@app.post("/api/monitors/{monitor_id}/clip-latest",
          response_model=JobOut, status_code=202)
def clip_latest(monitor_id: str) -> JobOut:
    """Explicitly clip the monitor's baseline (latest-at-add-time) video.
    Separate from adding the monitor, which never creates a job."""
    monitor = _get_monitor(monitor_id)
    if monitor is None:
        raise HTTPException(404, "Monitor not found")
    video_id = monitor.get("baseline_video_id")
    if not video_id and monitor.get("seen_video_ids"):
        video_id = monitor["seen_video_ids"][0]
    if not video_id:
        raise HTTPException(422, "No video is known for this channel yet — "
                                 "the monitor hasn't seen an upload.")
    with _monitors_lock:
        records = _load_monitors()
        if monitor_id not in records:
            raise HTTPException(404, "Monitor not found")
        job = _commit_monitor_job(records, records[monitor_id], {
            "url": f"https://www.youtube.com/watch?v={video_id}"})
    return _job_out(job)


@app.post("/api/monitors/{monitor_id}/clip-pending/{video_id}",
          response_model=JobOut, status_code=202)
def clip_pending(monitor_id: str, video_id: str) -> JobOut:
    """The notify-mode human gate: create a job for ONE pending video,
    mark it seen and clear it from the pending list."""
    with _monitors_lock:
        records = _load_monitors()
        monitor = records.get(monitor_id)
        if monitor is None:
            raise HTTPException(404, "Monitor not found")
        pending = monitor.get("pending_videos") or []
        entry = next((p for p in pending if p["video_id"] == video_id), None)
        seen = monitor.setdefault("seen_video_ids", [])
        if entry is None or video_id in seen:
            raise HTTPException(404, "That video is not pending on this monitor")
        monitor["pending_videos"] = [p for p in pending if p["video_id"] != video_id]
        seen.append(video_id)
        job = _commit_monitor_job(records, monitor, entry)
    return _job_out(job)


# ── Live mode ────────────────────────────────────────────────────────────────
LIVE_DIR = DATA_DIR / "live"
LIVE_DIR.mkdir(parents=True, exist_ok=True)
LIVE_FILE = DATA_DIR / "live_sessions.json"
_live_lock = threading.Lock()
_live_recorders: dict[str, subprocess.Popen] = {}


class LiveSessionCreate(BaseModel):
    url: Optional[str] = None
    # Internal test hook: read windows from this local (growing) media
    # file instead of recording a stream with yt-dlp. Not a UI feature.
    source_file: Optional[str] = None
    window_minutes: int = Field(default=10, ge=1, le=120)
    # Internal test hook: window length in seconds (overrides minutes).
    window_seconds: Optional[int] = Field(default=None, ge=5, le=7200)
    num_clips_per_window: int = Field(default=3, ge=1, le=25)


class LiveSessionOut(BaseModel):
    id: str
    url: Optional[str] = None
    status: str  # recording | processing | done | stopped | failed
    window_minutes: int
    num_clips_per_window: int
    created_at: float
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    processed_until: float = 0.0
    windows_done: int = 0
    child_job_ids: list[str] = []
    error: Optional[str] = None


def _load_live_sessions() -> dict[str, dict]:
    return state_store.load(LIVE_FILE)


def _save_live_sessions(sessions: dict[str, dict]) -> None:
    state_store.save(LIVE_FILE, sessions)


def _get_live_session(session_id: str) -> Optional[dict]:
    with _live_lock:
        return _load_live_sessions().get(session_id)


def _update_live_session(session_id: str, **updates) -> Optional[dict]:
    with _live_lock:
        sessions = _load_live_sessions()
        session = sessions.get(session_id)
        if session is None:
            return None
        session.update(updates)
        _save_live_sessions(sessions)
        return session


def _live_session_out(session: dict) -> LiveSessionOut:
    data = {k: session[k] for k in LiveSessionOut.model_fields if k in session}
    return LiveSessionOut(**data)


def _probe_duration(path: Path) -> Optional[float]:
    """Duration in seconds via ffprobe, or None when unreadable — a
    still-growing media file is expected to fail probing sometimes."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe or not path.exists():
        return None
    try:
        proc = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=30)
        return float(proc.stdout.strip())
    except Exception:
        return None


def _live_cut_window(session: dict, start: float, duration: float,
                     snapshot: Path) -> Optional[Path]:
    """Re-encode-cut [start, start+duration] out of the snapshot into
    chunk_NNN.mp4 in the session dir. None on any failure — the caller
    leaves processed_until untouched and retries on the next tick."""
    out = Path(session["live_dir"]) / f"chunk_{session['windows_done'] + 1:03d}.mp4"
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    try:
        proc = subprocess.run(
            [ffmpeg, "-y", "-ss", f"{start:.2f}", "-i", str(snapshot),
             "-t", f"{duration:.2f}", "-c:v", "libx264", "-preset", "veryfast",
             "-c:a", "aac", "-movflags", "+faststart", str(out)],
            capture_output=True, timeout=3600)
    except Exception:
        return None
    if proc.returncode != 0 or not out.exists() or out.stat().st_size == 0:
        return None
    return out


def _live_register_window(session: dict, chunk: Path, start: float,
                          duration: float) -> dict:
    """Create the child pipeline job for one finished window and advance
    the session's bookkeeping past it."""
    index = session["windows_done"]
    job = _register_job(
        "upload", f"Live window {index + 1} · {session.get('url') or 'stream'}",
        # Series 5: live windows are automation — never pause for review.
        JobOptions(num_clips=session["num_clips_per_window"],
                   selection_mode="auto", review_agent="off").model_dump(),
        source_path=str(chunk),
        origin={"type": "live", "session_id": session["id"],
                "window_index": index})
    return _update_live_session(
        session["id"],
        processed_until=round(start + duration, 2),
        windows_done=index + 1,
        child_job_ids=list(session.get("child_job_ids") or []) + [job["id"]],
    ) or session


def _stop_recorder(session_id: str) -> None:
    proc = _live_recorders.get(session_id)
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def _live_session_loop(session_id: str) -> None:
    try:
        _chunk_live_session(session_id)
    except Exception as exc:
        _update_live_session(session_id, status="failed", error=str(exc)[:300],
                             finished_at=time.time())
    finally:
        _stop_recorder(session_id)
        _live_recorders.pop(session_id, None)


def _chunk_live_session(session_id: str) -> None:
    """Chunker thread for one live session.

    Every tick: snapshot-copy the recorded (still growing) media, probe
    its duration, and turn every complete window into a child job. When
    the recorder exits on its own (stream ended) or a stop was
    requested, a final partial window is processed too — but only when
    at least 60 s of unprocessed media remains — and the session lands
    in 'done' (stream ended) or 'stopped' (user stop).
    """
    while True:
        session = _get_live_session(session_id)
        if session is None:
            return  # deleted mid-flight
        live_dir = Path(session["live_dir"])
        if session.get("source_file"):
            media = Path(session["source_file"])
            recorder_done = False
        else:
            media = live_dir / "stream.ts"
            recorder = _live_recorders.get(session_id)
            recorder_done = recorder is not None and recorder.poll() is not None
        stop = bool(session.get("stop_requested"))

        duration = None
        snapshot = live_dir / "snapshot.ts"
        if media.exists():
            try:
                shutil.copyfile(media, snapshot)
                duration = _probe_duration(snapshot)
            except OSError:
                duration = None

        if duration is not None:
            window = float(session["window_seconds"])
            while session["processed_until"] + window <= duration:
                chunk = _live_cut_window(
                    session, session["processed_until"], window, snapshot)
                if chunk is None:
                    break  # partial write — retry next tick, don't advance
                session = _live_register_window(
                    session, chunk, session["processed_until"], window)

        if stop or recorder_done:
            stop = stop or bool((_get_live_session(session_id) or {}).get("stop_requested"))
            if duration is not None:
                remaining = duration - session["processed_until"]
                if remaining >= 60:
                    chunk = _live_cut_window(
                        session, session["processed_until"], remaining, snapshot)
                    if chunk is not None:
                        session = _live_register_window(
                            session, chunk, session["processed_until"], remaining)
            if stop:
                final, error = "stopped", None
            elif session["windows_done"] == 0 and duration is None:
                final = "failed"
                error = ("Recorder exited without producing any media — "
                         "the stream may be offline, or yt-dlp is unavailable.")
            else:
                final, error = "done", None
            _update_live_session(session_id, status=final, error=error,
                                 finished_at=time.time())
            return

        try:
            tick = float(os.environ.get("CLIPPER_LIVE_TICK_SECONDS", "5"))
        except ValueError:
            tick = 5.0
        time.sleep(max(0.5, tick))


def _start_live_recorder(session: dict) -> None:
    """Record the stream with yt-dlp --live-from-start into stream.ts
    (MPEG-TS appends cleanly, so the chunker can read it while it
    grows). Best effort: if the process dies instantly, the chunker
    notices and finalises the session as failed."""
    live_dir = Path(session["live_dir"])
    stream_path = live_dir / "stream.ts"
    log_path = live_dir / "recorder.log"
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONUNBUFFERED"] = "1"  # live log/% streaming, no block buffering
    env["PYTHONIOENCODING"] = "utf-8"
    with open(log_path, "w", encoding="utf-8") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "yt_dlp", "--live-from-start",
             "--hls-use-mpegts", "--no-part", "-o", str(stream_path),
             session["url"]],
            cwd=str(REPO_ROOT), env=env,
            stdout=log, stderr=subprocess.STDOUT)
        _live_recorders[session["id"]] = proc



@app.get("/api/live-sessions", response_model=list[LiveSessionOut])
def list_live_sessions() -> list[LiveSessionOut]:
    with _live_lock:
        sessions = list(_load_live_sessions().values())
    sessions.sort(key=lambda s: s["created_at"], reverse=True)
    return [_live_session_out(s) for s in sessions]


@app.get("/api/live-sessions/{session_id}", response_model=LiveSessionOut)
def get_live_session(session_id: str) -> LiveSessionOut:
    session = _get_live_session(session_id)
    if session is None:
        raise HTTPException(404, "Live session not found")
    return _live_session_out(session)


@app.post("/api/live-sessions", response_model=LiveSessionOut, status_code=201)
def create_live_session(payload: LiveSessionCreate) -> LiveSessionOut:
    """Start the (single) live session. User-started only — nothing in
    the system creates one automatically."""
    if not payload.url and not payload.source_file:
        raise HTTPException(422, "Provide a stream 'url' (or 'source_file' "
                                 "for the internal test hook)")
    if payload.source_file and not _flag("CLIPPER_TEST_MODE"):
        raise HTTPException(422, "Local file live-session hook is test-only")
    if payload.url:
        payload.url = _validated_youtube_url(payload.url)
    _check_disk_space()
    if payload.source_file and not Path(payload.source_file).exists():
        raise HTTPException(422, "source_file does not exist (test hook)")
    with _live_lock:
        sessions = _load_live_sessions()
        if any(s["status"] in ("recording", "processing")
               for s in sessions.values()):
            raise HTTPException(409, "A live session is already active")
        session_id = uuid.uuid4().hex[:12]
        live_dir = LIVE_DIR / session_id
        live_dir.mkdir(parents=True, exist_ok=True)
        session = {
            "id": session_id,
            "url": payload.url,
            "source_file": payload.source_file,
            "live_dir": str(live_dir),
            "status": "recording",
            "window_minutes": payload.window_minutes,
            "window_seconds": (payload.window_seconds
                               or payload.window_minutes * 60),
            "num_clips_per_window": payload.num_clips_per_window,
            "created_at": time.time(),
            "started_at": time.time(),
            "finished_at": None,
            "processed_until": 0.0,
            "windows_done": 0,
            "child_job_ids": [],
            "error": None,
            "stop_requested": False,
        }
        sessions[session_id] = session
        _save_live_sessions(sessions)
    if payload.url:
        try:
            _start_live_recorder(session)
        except OSError as exc:
            _update_live_session(session_id, status="failed", finished_at=time.time(),
                                 error=f"Cannot start recorder: {exc}")
            raise HTTPException(503, f"Cannot start recorder: {exc}") from exc
    threading.Thread(target=_live_session_loop, args=(session_id,),
                     daemon=True, name=f"live-{session_id}").start()
    return _live_session_out(session)


@app.post("/api/live-sessions/{session_id}/stop",
          response_model=LiveSessionOut)
def stop_live_session(session_id: str) -> LiveSessionOut:
    """Ask the session to stop: the recorder is terminated and the
    chunker finalises (including the >= 60 s partial-window rule) on
    its next tick, landing the session in 'stopped'."""
    session = _get_live_session(session_id)
    if session is None:
        raise HTTPException(404, "Live session not found")
    if session["status"] == "recording":
        session = _update_live_session(
            session_id, stop_requested=True, status="processing") or session
        _stop_recorder(session_id)
    return _live_session_out(session)


@app.delete("/api/live-sessions/{session_id}", status_code=204)
def delete_live_session(session_id: str) -> None:
    with _live_lock:
        sessions = _load_live_sessions()
        session = sessions.pop(session_id, None)
        if session is None:
            raise HTTPException(404, "Live session not found")
        if session["status"] in ("recording", "processing"):
            sessions[session_id] = session  # put it back — still active
            raise HTTPException(409, "Stop the session before deleting it")
        _save_live_sessions(sessions)
    shutil.rmtree(session.get("live_dir") or "", ignore_errors=True)


def _legacy_youtube(value, channel=False):
    """Upgrade old HTTP links only through the same strict YouTube allowlist."""
    value = re.sub(r"^http://", "https://", value.strip(), flags=re.IGNORECASE)
    try:
        if channel:
            _channel_feed_url(value)
            return value
        return _validated_youtube_url(value)
    except HTTPException as exc:
        raise ValueError("unsupported YouTube URL, correct the link before recovery") from exc


def _validate_state(data):
    """Check the actual API models before committing an import or running recovery."""
    models = {"jobs": JobOut, "clients": ClientOut, "monitors": MonitorOut,
              "live_sessions": LiveSessionOut}
    for name, model in models.items():
        for key, row in data[name].items():
            try:
                if not re.fullmatch(r"[A-Za-z0-9_-]+", key) or row["id"] != key:
                    raise ValueError("record ID mismatch")
                if name == "jobs":
                    if row["status"] not in ("queued", "running", "awaiting_selection", "done", "failed"):
                        raise ValueError("unknown job status")
                    if row["source_type"] not in ("upload", "youtube"):
                        raise ValueError("unknown source type")
                    if row["source_type"] == "youtube" and row["status"] in ("queued", "running"):
                        row["source"] = _legacy_youtube(row["source"])
                    if row.get("source_path") is not None and not isinstance(row["source_path"], str):
                        raise ValueError("invalid source path")
                    opts = row["options"]
                    opts.setdefault("selection_mode", "auto")
                    opts.setdefault("model", "medium")
                    opts.setdefault("num_clips", 7)
                    if int(row.get("restart_count") or 0) < 0:
                        raise ValueError("invalid restart count")
                    ids = set()
                    for clip in row.get("clips", []):
                        cid = clip["clip_id"]
                        if cid in ids or not re.fullmatch(r"[A-Za-z0-9_-]+", cid):
                            raise ValueError("invalid or duplicate clip ID")
                        ids.add(cid)
                        for field in ("publish", "approval", "trim", "ai_text"):
                            if clip.get(field) is None:
                                clip.pop(field, None)
                        if _clip_approval_status(clip) not in ("approved", "rejected", "pending"):
                            raise ValueError("invalid approval status")
                        for platform, state in clip.get("publish", {}).items():
                            if platform not in PUBLISH_PLATFORMS or state["status"] not in (
                                    "published", "publishing", "failed", "not_started", "not_configured"):
                                raise ValueError("invalid publish state")
                            # A legacy error alone cannot prove that no post was made.
                            if state["status"] == "failed":
                                state.setdefault("retry_confirmation_required", True)
                            if state.get("retry_confirmation_required") or state["status"] == "publishing":
                                if not state.get("attempt_id"):
                                    state["attempt_id"] = uuid.uuid4().hex
                elif name == "monitors":
                    if row["mode"] not in ("auto", "notify"):
                        raise ValueError("unknown monitor mode")
                    if row.get("enabled"):
                        row["channel_input"] = _legacy_youtube(row["channel_input"], channel=True)
                elif name == "live_sessions" and row["status"] not in (
                        "recording", "processing", "done", "stopped", "failed"):
                    raise ValueError("unknown live session status")
                if name in ("jobs", "monitors") and row.get("client_id") and row["client_id"] not in data["clients"]:
                    raise ValueError("missing client reference")
                model.model_validate(row)
            except (ValueError, TypeError, KeyError, AttributeError) as exc:
                raise ValueError(f"Invalid {name} record {key}: {exc}") from exc


state_store.migrate([JOBS_FILE, CLIENTS_FILE, MONITORS_FILE, LIVE_FILE], _validate_state)

# On API restart, jobs left mid-flight can never finish (their subprocess is
# gone) — mark them failed so the UI doesn't spin forever. Queued jobs are
# re-queued. One exception: a review-mode job whose pipeline already wrote
# candidates.json needs no subprocess to pause for the user's pick, so it is
# recovered into awaiting_selection below instead of failed. The same
# recovery covers review jobs that FAILED during selection rendering but
# still hold candidates + source snapshot + transcript: they return to
# awaiting_selection so the user can re-pick without starting from zero.
_recover_review_ids: list = []
with _store_lock:
    _jobs = _load_jobs()
    _changed = False
    _recovered_uploads = []
    for _job in _jobs.values():
        if _is_recoverable_review_job(_job):
            _recover_review_ids.append(_job["id"])
        elif _job["status"] == "running":
            # Factory P0 crash recovery: a job interrupted by a
            # backend restart is re-queued ONCE (restart_count guards
            # against a crash loop); a second interruption fails it
            # loudly instead of spinning forever.
            if _restart_requeue_allowed(_job):
                _job.update(status="queued", step=None, error=None,
                            restart_count=int(_job.get("restart_count") or 0) + 1)
                _job_queue.put(_job["id"])
            else:
                _job.update(status="failed", step=None,
                            error="Backend restarted while the job was running.")
            _changed = True
        elif _job["status"] == "queued":
            _job_queue.put(_job["id"])
        # Series 5: a scene-tagging pass left mid-flight by the restart
        # can never finish either. (awaiting_selection jobs are NOT
        # touched — waiting for the user is their correct state.)
        if _job.get("ai_status") == "generating":
            _job["ai_status"] = "failed"
            _changed = True
        # A publish left mid-flight by the restart can never finish either.
        for _clip in _job.get("clips", []):
            for _platform, _state in (_clip.get("publish") or {}).items():
                if _state.get("status") == "publishing":
                    _state.update(status="failed",
                                  error="Upload outcome unknown after restart. Check the platform before retrying.",
                                  retry_confirmation_required=True)
                    _recovered_uploads.append((_job["id"], _clip["clip_id"], _platform, _state))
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
        state_store.save_many({JOBS_FILE: _jobs}, _recovered_uploads)

# On API restart a live session's recorder/chunker are gone — the session
# can never advance again, so mark it failed instead of spinning forever.
with _live_lock:
    _live_records = _load_live_sessions()
    _live_changed = False
    for _session in _live_records.values():
        if _session["status"] in ("recording", "processing"):
            _session.update(status="failed",
                            error="Backend restarted while the session was live.")
            _live_changed = True
    if _live_changed:
        _save_live_sessions(_live_records)


# ── Built frontend (Series 4, Docker single-container mode) ─────────────────
# When the frontend has been built (web/frontend/dist exists — the Docker
# image builds it in a Node stage), serve it from this same app so one
# container on one port is the whole product. In dev the directory
# doesn't exist (Vite serves the frontend on 5173) and nothing changes.
# Mounted LAST so every /api/* route registered above wins.
_FRONTEND_DIST = BACKEND_DIR.parent / "frontend" / "dist"
if _FRONTEND_DIST.is_dir():
    app.mount("/", StaticFiles(directory=str(_FRONTEND_DIST), html=True),
              name="frontend")


# ── Review-job recovery (started last, after every def exists) ─────────────
_dispatcher.start()
_monitor_thread.start()
if _recover_review_ids:
    threading.Thread(target=_recover_stuck_review_jobs,
                     args=(_recover_review_ids,), daemon=True,
                     name="review-recovery").start()
