# Universal Clipper — Web Product (MVP)

A web UI + API around the existing CLI pipeline (`pipeline/run_pipeline.py`).
The backend starts the pipeline as a subprocess with the same flags you
would use on the command line, and reads the clips from a per-job output
directory. (Series 2 added two optional, default-off flags to the pipeline
— `--caption-template` / `--brand-color` — purely as pass-throughs to the
renderer; with defaults every invocation is identical to before.)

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
| GET | `/api/jobs/{id}` | Job detail incl. clips (title, hook score, duration, publish state) |
| GET | `/api/jobs/{id}/clips/{clip_id}/file` | Stream/download one clip (Range supported, so `<video>` previews can seek) |
| POST | `/api/jobs/{id}/clips/{clip_id}/publish` | One-click publish — JSON `{platform: "youtube" \| "instagram"}`. Runs in the background; poll the job for the clip's publish state |
| POST | `/api/jobs/{id}/generate-text` | Generate AI title/description/hashtags for every clip (background; poll the job for each clip's `ai_text` state) |
| PATCH | `/api/jobs/{id}/clips/{clip_id}/text` | Save user-edited publish text for one clip |
| GET | `/api/jobs/{id}/clips/{clip_id}/thumbnail` | The clip's auto-generated thumbnail (JPEG), when one exists |
| POST | `/api/jobs/{id}/clips/{clip_id}/trim` | Shift one clip's start/end — JSON `{start_delta, end_delta}` seconds — and re-render just that clip (background; poll the clip's `trim` state) |
| DELETE | `/api/jobs/{id}` | Delete the job record + rendered clips. The source video is kept, per the pipeline's cleanup rules |
| POST | `/api/jobs/{id}/refresh-stats` | Refresh YouTube stats (views/likes/comments) for the job's published clips; the outcome lands on the job's `stats_status` |
| GET | `/api/insights` | Published-clip performance bucketed by opening pattern, with sample sizes and the qualifying boost pattern (if any) |
| GET / POST | `/api/monitors` | List / add channel monitors. Adding one only sets a baseline — it never creates a job |
| PATCH / DELETE | `/api/monitors/{id}` | Enable/disable or switch a monitor's mode / remove it |
| POST | `/api/monitors/{id}/clip-latest` | Explicitly clip the monitor's baseline video |
| POST | `/api/monitors/{id}/clip-pending/{video_id}` | The notify-mode gate: clip ONE pending video (marks it seen) |
| GET / POST | `/api/live-sessions` | List / start live sessions (one active at a time; a second start returns 409) |
| POST | `/api/live-sessions/{id}/stop` | Stop a session — finalises it, incl. the ≥ 60 s partial-window rule |
| DELETE | `/api/live-sessions/{id}` | Remove a finished session and its recorded files |

Job options: `num_clips` (1–25, default 7), `language` (`en` / `hi` / auto),
`model` (whisper size, JSON jobs only for now), `caption_template`
(`classic` / `bold` / `minimal`, default `classic`), `brand_color`
(hex `#RRGGBB`, default the classic yellow highlight) and `use_insights`
(Series 3 scoring bias — opt-in, default off; see below). Jobs created by
a monitor or a live session carry an `origin` object and are badged in
the UI ("Auto · \<channel\>" / "Live · window N").

Job responses also carry `step_progress`: a real % *inside* the current
step, parsed from the job's own pipeline log — transcribe progress lines
for Transcribing, finished/total clip counts for Rendering. It is `null`
for every other step (no signal exists; nothing is invented).

## How jobs run

Jobs execute **one at a time** in a background worker thread. This is
deliberate: the pipeline shares `temp_work/` and `pipeline_state.json` at the
repo root, so concurrent runs would corrupt each other. Extra jobs stay
`queued` until the worker is free. While a job runs, the API reads the
pipeline's own `pipeline_state.json` to report the live step ("Transcribing",
"Scoring clip candidates", …). Job records live in
`web/backend/data/jobs.json`; per-job clips in `web/backend/data/outputs/<job_id>/`
and per-job pipeline logs in `web/backend/data/logs/`.

## Publishing (Series 1)

Each clip card in the UI has **Publish: YouTube** and **Publish: Instagram**
buttons. The backend runs the pipeline's *existing* uploader CLIs
(`pipeline/uploader.py`, `pipeline/instagram_uploader.py`) as subprocesses —
no new upload code. The clip's hook title becomes the title/caption, plus a
default hashtag line (`#Shorts #Viral #Trending`); YouTube uploads are
`private` (the uploader's own default). Publishing runs in a background
thread; the per-clip state (`not_started` / `not_configured` / `publishing`
/ `published` / `failed`, with URL or error) is stored on the clip record
and returned with every job response.

Setup is detected *before* anything runs — an unconfigured platform shows
"setup needed" with the hint below instead of crashing:

- **YouTube** needs both files in the repo root: `client_secrets.json`
  (Google Cloud OAuth client) **and** `youtube_token.json`. Get the token
  by running `python pipeline/youtube_auth.py` once (browser sign-in).
  Without the token the uploader would try an interactive OAuth flow
  inside a subprocess, which can never complete.
- **Instagram** needs any one of, in the repo root: `instagram_session.json`
  (cached login), `instagram_config.json` (username + password — copy
  `instagram_config.template.json`), or `instagram_graph.json` (official
  Graph API path; see the uploader's docstring for its extra requirement
  of a public video URL).

## AI text, thumbnails, caption styles, trim (Series 2)

**AI publish text.** "Generate titles & descriptions" on a finished job
asks Gemini for a hook-style title (≤ 70 chars), a 2–3 line description
and 5–8 hashtags per clip, grounded in the clip's hook + its actual
transcript excerpt. Publishing prefers this text automatically; every
clip's text can also be edited by hand in the UI. Configure with:

```bash
export GEMINI_API_KEY=<free key from Google AI Studio>
export CLIPPER_LLM_MODEL=gemini-2.0-flash   # optional, this is the default
```

Without the key, generation reports "not configured" with that hint —
nothing crashes. The provider lives in `web/backend/llm.py` (stdlib
urllib only) behind a two-function surface, so another provider can
replace Gemini later.

**Auto thumbnails.** At job completion each clip gets a `thumbnail.jpg`:
the frame at ~40% of the clip with its hook title overlaid in bold text
on a translucent band (ffmpeg + Pillow). It is the video's poster in the
UI and has its own download link. Any failure leaves the clip without a
thumbnail — never a failed job.

**Caption templates + brand colour.** New-job options (also CLI flags on
`run_pipeline.py` / `render_clips.py`): `classic` (the original look),
`bold` (larger, opaque-box, uppercase) and `minimal` (smaller, lower, no
box), plus a brand colour that replaces the yellow energy-word
highlight. Defaults reproduce the classic renders byte-for-byte.

**Trim editor.** Each clip card can shift its start/end by ± seconds and
re-render *only that clip*: the backend drives `render_clips.py` with a
single-clip JSON against the transcript snapshotted into the job's
output dir at completion, so captions rebuild from the word timestamps.
It needs the source video to still exist (uploads: kept; YouTube jobs:
the `temp_work/` download — two-pass jobs have no single source file,
so trim reports unavailable for them). A render lock keeps trims and
pipeline jobs from ever rendering at the same time.

## Automation (Series 3) — always behind an explicit option

Design rule for everything in this section: **automation never happens
directly or by default.** Each automated path is gated by a choice the
user makes on purpose.

**Channel monitors.** Add a channel (URL or @handle) on the Monitors
page. A daemon thread polls each enabled monitor's `/videos` feed with
yt-dlp (flat playlist — no API key) every `CLIPPER_MONITOR_POLL_MINUTES`
minutes (default 15). Adding a monitor only records the channel's
current latest video as the *baseline* — no job, no backlog flood. What
a later upload does depends on the monitor's `mode`, chosen in the
create form:

- **`notify` (default, preselected)** — the video is recorded as
  *pending* on the monitor and a Telegram ping goes out if configured.
  **No job is created** until someone clicks **Clip this** for that
  video (`POST /api/monitors/{id}/clip-pending/{video_id}`), which makes
  exactly one job and marks the video seen.
- **`auto`** — one job (newest video) is created per poll, marked seen
  immediately so a crash can't double-create it.

"Clip latest now" (`clip-latest`) is a separate explicit action that
clips the baseline video. Monitor records live in
`web/backend/data/monitors.json`.

**Performance loop.** "Refresh stats" on a finished job pulls
views/likes/comments for its published YouTube clips through
`pipeline/fetch_stats.py`'s mechanism — the stored OAuth token
(`youtube_token.json`; run `pipeline/youtube_auth.py` once) plus the
YouTube Data API. No token → a clean `not_configured` state with the
hint, never invented numbers. `GET /api/insights` aggregates all clips
that have stats by opening pattern — *question* (opens with a question
word or contains "?"), *number* (a digit in the first three words), else
*statement* — reporting clip counts and average views per bucket. A
bucket *qualifies* when it averages ≥ 1.5× the overall average from
≥ 3 clips.

**Scoring bias (opt-in).** The New Job form has a "Use performance
insights" checkbox — **never ticked by default**, and disabled until a
bucket qualifies. When ticked (and a bucket qualifies), the run passes
`--insight-boost <pattern>` through `run_pipeline.py` to
`score_clips.py`, which multiplies matching candidates' scores by
1.25 (capped at 1.0). Without the checkbox the flag is never passed and
scoring is byte-identical to before; the flag is part of the pipeline's
score-cache key, so boosted and unboosted runs never share a cache.

**Live mode.** Started by hand from the Monitors page (one session at a
time — a second start returns 409). The stream is recorded with
`yt-dlp --live-from-start` (MPEG-TS) into
`web/backend/data/live/<session_id>/`; a chunker thread cuts every
complete window (default 10 min) into a chunk file and registers it as
a normal job (origin `live`). Stopping — or the stream ending on its
own — processes one final partial window when ≥ 60 s remains
unclipped, then lands the session in `stopped` / `done`.

## Telegram notifications (optional)

When a job finishes, the backend can send one Telegram message
(done → "✅ … N clips ready", failed → "❌ … failed at \<step\> — \<error\>").
Set both variables before starting the backend:

```bash
export CLIPPER_TELEGRAM_BOT_TOKEN=<token from @BotFather>
export CLIPPER_TELEGRAM_CHAT_ID=<your chat id>
uvicorn app:app --host 127.0.0.1 --port 8000
```

Unset = completely silent no-op. A failed notification never affects the
job — it is best-effort only.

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
- **Publishing needs your own account setup** (files listed above) — the
  web layer adds no credentials of its own. Upload text is the AI text
  when generated/edited, otherwise the hook title + default hashtags.
- **Live mode is verified against a simulated growing file**, not a real
  livestream: the chunker, window cutting, child jobs and stop semantics
  are smoke-tested end-to-end, but the `yt-dlp --live-from-start`
  recorder path itself still needs a first real-stream run.
