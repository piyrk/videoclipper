# Universal Clipper — Web Product (MVP)

A web UI + API around the existing CLI pipeline (`pipeline/run_pipeline.py`).
The pipeline itself is untouched: the backend starts it as a subprocess with
the same flags you would use on the command line, and reads the clips from a
per-job output directory.

## Layout

```text
web/
├── backend/    FastAPI app (app.py), job store, uploads + rendered outputs
└── frontend/   Vite + React + TypeScript + Tailwind v3 single-page app
```

## Run it

### 1. Backend (port 8000)

```bash
cd web/backend
python3 -m venv .venv
.venv/bin/pip install -r requirements-web.txt
.venv/bin/uvicorn app:app --host 127.0.0.1 --port 8000
```

The pipeline's own dependencies (yt-dlp, faster-whisper, FFmpeg, … from the
repo's `requirements.txt`) must be installed for the same Python that runs
uvicorn — jobs shell out to `sys.executable pipeline/run_pipeline.py`.

### 2. Frontend (port 5173)

```bash
cd web/frontend
npm install
npm run dev
```

Open http://localhost:5173. The frontend talks to `http://localhost:8000` by
default; override with `VITE_API_URL` (e.g. in `web/frontend/.env`).

## API

| Method | Path | What it does |
| --- | --- | --- |
| GET | `/api/health` | Liveness + pipeline presence |
| POST | `/api/jobs` | Create a job — JSON `{source_type: "youtube", url, options}` or multipart form with a `file` field (upload). Returns 202 + job |
| GET | `/api/jobs` | List jobs, newest first |
| GET | `/api/jobs/{id}` | Job detail incl. clips (title, hook score, duration) |
| GET | `/api/jobs/{id}/clips/{clip_id}/file` | Stream/download one clip (Range supported, so `<video>` previews can seek) |
| DELETE | `/api/jobs/{id}` | Delete the job record + rendered clips. The source video is kept, per the pipeline's cleanup rules |

Job options: `num_clips` (1–25, default 7), `language` (`en` / `hi` / auto),
`model` (whisper size, JSON jobs only for now).

## How jobs run

Jobs execute **one at a time** in a background worker thread. This is
deliberate: the pipeline shares `temp_work/` and `pipeline_state.json` at the
repo root, so concurrent runs would corrupt each other. Extra jobs stay
`queued` until the worker is free. While a job runs, the API reads the
pipeline's own `pipeline_state.json` to report the live step ("Transcribing",
"Scoring clip candidates", …). Job records live in
`web/backend/data/jobs.json`; per-job clips in `web/backend/data/outputs/<job_id>/`
and per-job pipeline logs in `web/backend/data/logs/`.

## MVP limits (known, deliberate)

- **No auth, single user.** Anyone who can reach the backend can create and
  delete jobs. Localhost/dev use only until auth exists.
- **Sequential processing** (see above) — no parallel jobs.
- **Polling, not push.** The UI refreshes job status every 3 s while a job is
  active; no websockets/SSE yet.
- **Local disk storage.** Uploads, outputs and the JSON job store live under
  `web/backend/data/` — no database, no object storage, no cleanup schedule.
- **Upload cap** of 4 GiB per file.
- Deleting a job removes its rendered clips but **keeps the source video**
  (uploaded file / pipeline download cache), matching Pack A cleanup rules.
