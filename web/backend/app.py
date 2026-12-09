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


class JobCreate(BaseModel):
    source_type: str = Field(pattern="^(youtube|upload)$")
    url: Optional[str] = None
    options: JobOptions = JobOptions()


class ClipOut(BaseModel):
    clip_id: str
    title: str
    score: float
    duration: float
    filename: str
    size_mb: Optional[float] = None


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


def _job_out(job: dict) -> JobOut:
    return JobOut(**{k: job[k] for k in JobOut.model_fields if k in job})


# ── Pipeline execution (single worker, sequential) ───────────────────────────
_job_queue: "Queue[str]" = Queue()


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
    rendered = summary.get("clips", [])
    if rendered:
        stem = rendered[0]["filename"].split("_clip")[0]
        scored_path = TEMP_WORK_DIR / f"{stem}_clips.json"
        try:
            scored = json.loads(scored_path.read_text(encoding="utf-8"))
            for i, c in enumerate(scored, start=1):
                if c.get("hook_text"):
                    hooks[i] = c["hook_text"]
        except (OSError, json.JSONDecodeError, TypeError):
            pass

    clips = []
    for c in rendered:
        idx = c.get("clip_idx", 0)
        clips.append({
            "clip_id": str(idx),
            "title": hooks.get(idx) or f"Clip {idx}",
            "score": float(c.get("score", 0)),
            "duration": float(c.get("duration", 0)),
            "filename": c["filename"],
            "size_mb": c.get("size_mb"),
        })
    return clips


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
    cmd += ["--output-dir", str(out_dir)]

    _update_job(job_id, status="running", started_at=time.time(), step="Starting")
    log_path = LOG_DIR / f"{job_id}.log"
    try:
        with open(log_path, "w", encoding="utf-8") as log:
            proc = subprocess.Popen(
                cmd, cwd=str(REPO_ROOT),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
            assert proc.stdout is not None
            for line in proc.stdout:  # stream to log; poll state file for step
                log.write(line)
                step = _read_pipeline_step()
                if step:
                    _update_job(job_id, step=step)
            return_code = proc.wait()
    except Exception as exc:  # subprocess failed to even start
        _update_job(job_id, status="failed", finished_at=time.time(),
                    error=f"Could not start pipeline: {exc}", step=None)
        return

    if return_code == 0:
        clips = _collect_clips(job_id)
        _update_job(job_id, status="done", finished_at=time.time(),
                    clips=clips, step="Complete", error=None)
    else:
        tail = ""
        try:
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            tail = " | ".join(lines[-3:])[:500]
        except OSError:
            pass
        _update_job(job_id, status="failed", finished_at=time.time(), step=None,
                    error=f"Pipeline exited with code {return_code}. {tail}")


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

    if content_type.startswith("multipart/form-data"):
        form = await request.form()
        file = form.get("file")
        if file is None or not hasattr(file, "read"):
            raise HTTPException(422, "multipart body must include a 'file' field")
        options = JobOptions(
            num_clips=int(form.get("num_clips", 7)),
            language=form.get("language") or None,
            model=str(form.get("model", "base")),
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

    job = {
        "id": job_id,
        "source_type": source_type,
        "source": source,
        "source_path": source_path,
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
