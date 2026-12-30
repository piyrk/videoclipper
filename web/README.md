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
├── frontend/   Vite + React + TypeScript + Tailwind v3 single-page app
└── docker/     Single-container deploy pack (Dockerfile + compose)
```

## Run it

**Either** with Docker — one command, one port, everything included
(see [Docker](#docker-series-4) below) — **or** the two dev servers:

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
| POST | `/api/jobs/{id}/select` | Series 5 review mode: render the picked candidates — JSON `{candidate_ids: [...]}`. 409 unless the job is `awaiting_selection`; rendering is background, poll the job |
| DELETE | `/api/jobs/{id}` | Delete the job record, its rendered clips and its private pipeline workspace (incl. its copy of the download). The uploaded original is retained unless explicit `?delete_source=true` is supplied |
| GET / POST | `/api/clients` | List / create clients (workspaces) — name, default caption template + brand colour, notes; list entries carry a `job_count` |
| PATCH / DELETE | `/api/clients/{id}` | Edit a client / delete it — deleting never deletes work: its jobs and monitors just become unassigned |
| GET | `/api/auth/me` | `{auth_required, authenticated}` — `auth_required` is true only when `CLIPPER_ADMIN_PASSWORD` is set on the backend |
| POST | `/api/auth/login` | `{password}` → session cookie (only meaningful when the gate is on) |
| POST | `/api/auth/logout` | Clear the session |
| POST | `/api/jobs/{id}/refresh-stats` | Refresh YouTube stats (views/likes/comments) for the job's published clips; the outcome lands on the job's `stats_status` |
| GET | `/api/insights` | Published-clip performance bucketed by opening pattern, with sample sizes and the qualifying boost pattern (if any) |
| GET | `/api/feedback/summary` | Series 6 feedback-dataset counts (total rows, per type, review split, clips with outcome labels) |
| GET | `/api/feedback/export` | Series 6: download the feedback dataset (`feedback.jsonl`) |
| GET | `/api/reviewer/report-card` | Series 7: reviewer-agent vs human agreement (rate is `null` until a decided agent call meets a human selection) |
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
(hex `#RRGGBB`, default the classic yellow highlight), `use_insights`
(Series 3 scoring bias — opt-in, default off; see below), `focus`
(`mixed` / `comedy` / `educational`, default `mixed`) and
`selection_mode` (`review` / `auto`, default `review` — see
[Smart scene detection](#smart-scene-detection-series-5) below),
`review_agent` (`assist` / `auto` / `off`, default `assist` — see
[Reviewer agent](#reviewer-agent-series-7) below),
`punch_in`, `caption_emphasis`, `caption_emoji`, `sfx`, `hook_overlay`,
`progress_bar`, `cta_card`, `cta_text`, `broll` and `layout`
(`standard` / `split`) (Series 8 interactive
styling — all opt-in, default off/standard; see below). Jobs created by
a monitor or a live session carry an `origin` object and are badged in
the UI ("Auto · \<channel\>" / "Live · window N").

Job responses also carry `step_progress`: a real % *inside* the current
step, parsed from the job's own pipeline log — transcribe progress lines
for Transcribing, finished/total clip counts for Rendering. It is `null`
for every other step (no signal exists; nothing is invented).

## How jobs run

Jobs run in a small **worker pool** — `CLIPPER_MAX_PARALLEL` at a time
(default **1**); extra jobs stay `queued` until a slot frees. Parallel
jobs can't corrupt each other because every job runs in its own
**private workspace**: `run_pipeline.py` resolves all of its working
paths from its own location, so the backend copies the (small)
`pipeline/` tree into `web/backend/data/work/<job_id>/` and runs that
copy — each job gets its own `temp_work/`, its own
`pipeline_state.json`, its own renderer temp files. While a job runs,
the API reads *that job's* state file to report the live step
("Transcribing", "Scoring clip candidates", …). Job records live in
`web/backend/data/state.sqlite3` (SQLite; legacy JSON is migrated once); per-job clips in
`web/backend/data/outputs/<job_id>/` and per-job pipeline logs in
`web/backend/data/logs/`.

One honest trade-off: the pipeline's transcript/score caches (Pack C16)
live in `temp_work/`, so they no longer carry *across* jobs — re-clipping
the same video re-downloads and re-transcribes it. Within a job,
everything works as before. Deleting a job removes its workspace too.

## Publishing (Series 1)

Each clip card in the UI has **Publish: YouTube** and **Publish: Instagram**
buttons. The backend runs `pipeline/web_publish.py` to obtain a structured
receipt from the existing uploaders. Web requests never stage CLI queue items. The clip's hook title becomes the title/caption, plus a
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
  The web worker never starts interactive OAuth.
- **Instagram** needs a cached `instagram_session.json` or an
  `instagram_config.json` with credentials. Graph API publishing remains
  a separate CLI option.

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
the download in the job's own `temp_work/` — two-pass jobs have no
single source file, so trim reports unavailable for them). Renders of
the *same* job serialise on a per-job lock (the renderer's temp caption
file lives in the job's workspace); renders of different jobs proceed
in parallel.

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
the SQLite state database.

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

## Clients / workspaces (Series 4)

A **client** is the brand or channel owner whose work this is — an
organising label, *not* an account: nobody logs in as a client, and
there is no registration. Each client has a name, a default caption
template + brand colour, and notes (Clients page; records in
the SQLite state database).

- New jobs and new monitors can be assigned to a client (the selector
  appears once at least one client exists). Picking a client applies
  its default caption look — unless you change the look by hand, which
  is never overridden.
- Monitor-created jobs inherit the monitor's client.
- The Jobs view can be filtered by client (or to personal/unassigned),
  and job/monitor rows show the client name.
- Deleting a client **never deletes work**: its jobs and monitors just
  become unassigned.

## Admin login and local-only access

The default development launcher is local-only (loopback and localhost host
names); requests from other machines require an administrator password.
Docker additionally requires the password and binds port 8000 to the host's
loopback interface. Clients remain organizing labels, not separate user accounts.

For a tunnel or reverse proxy, configure a strong password and require auth:

```bash
export CLIPPER_ADMIN_PASSWORD='replace-with-a-strong-password'
export CLIPPER_REQUIRE_AUTH=1
uvicorn app:app --host 127.0.0.1 --port 8000
```

Authenticated sessions use an HttpOnly, SameSite=Lax cookie with a seven-day
lifetime. For HTTPS deployments set `CLIPPER_SECURE_COOKIE=1` and
`CLIPPER_PUBLIC_ORIGIN=https://your-host.example`. Run behind a TLS reverse
proxy. The configured browser origin applies to CORS and writes.
The localhost development origins are available only without a public origin
or mandatory authentication. Prefer a single HTTPS site for cookie support. Do not expose the app directly to the
internet: use an outbound network policy that blocks private/link-local and
metadata IPs, restrict downloads to permitted public service endpoints, and
configure request-size/rate limits at the proxy. This is a single-admin
application, not a multi-tenant service. Never set `CLIPPER_TEST_MODE` in
production; it is reserved for isolated synthetic tests.

## Reliability and storage

- One API process owns each data directory; additional Uvicorn workers or
  concurrent instances fail fast. One processing slot is the default, and
  review renders and trim renders share the same scheduler. Queued jobs no
  longer create a thread each. Running/paused jobs may still occupy a slot.
- Jobs, monitors, clients and live sessions use transactional SQLite
  (`data/state.sqlite3`). All four collections are validated together before
  recovery. SQLite takes precedence for collections already imported. Feedback
  remains in JSONL. Treat the original JSON as a frozen backup.
- Each publish reserves one attempt per clip and platform. A missing receipt
  after launch requires manual verification, including after a restart.
  Use Job Detail or Publish Queue to record the existing YouTube video ID or
  Instagram reel code. Only confirm a retry after verifying absence and checking
  that no prior uploader is still running. API clients must send the latest
  `attempt_id` plus either `existing_provider_id` or `confirm_retry_unknown: true`.
  Stale confirmations return 409. Keep CLI queue processors and standalone
  uploads stopped during web publishing because they share credential and
  history files. SQLite retains publish events after intentional job deletion.
- Active or unresolved uploads block job deletion. Bulk cleanup skips them.
  Published clips are immutable. Create a new job to edit and approve a new
  version. Approval resets on trims of unpublished media.
- The web API accepts HTTPS YouTube video URLs, channel feeds/handles for
  monitors, and local video uploads. Local filesystem live input is enabled
  only in isolated tests. URLs are normalized to a supported YouTube path;
  this is defense in depth, not a replacement for network egress controls.
- `CLIPPER_MIN_FREE_BYTES` defaults to 5 GiB (5368709120). New work checks
  available space, and multipart uploads require Content-Length and retain
  the existing 8 GiB file limit. Configure the proxy's maximum request size
  and provision enough storage for temporary transcodes and live recording;
  the reserve is an admission check, not a filesystem quota.
- In Jobs, Delete can optionally remove the associated original upload.
  System health shows old unreferenced uploads; explicit Clean up removes
  only those older than `CLIPPER_UPLOAD_RETENTION_DAYS` (default 30,
  minimum 1). Existing jobs are kept. No automatic media deletion occurs.
- Offline regression checks: `python web/backend/test_reliability.py`.
  The synthetic end-to-end suite is `python web/backend/smoke_test.py`;
  neither verifies real publishing, credentials or CUDA hardware.

### Upgrade and rollback

1. Pause monitors, drain jobs, stop live recording and reconcile uploads.
   Stop the API and all writers. Record the deployed revision, image, absolute
   paths and Docker volume. Back up the entire data directory or volume, all
   SQLite sidecars, configuration, credentials and `final_clips/` history and queues.
   Before pulling, save any locally modified `clients.json`, `monitors.json`
   and `live_sessions.json` outside the checkout. The empty Git placeholders
   have been retired. Restore your actual JSON files before the first launch.
2. Restore a separate copy with network access disabled. Check the four legacy
   JSON files and any existing SQLite state. Correct invalid records in their
   authoritative store after backing them up. Only allowlisted HTTP YouTube
   links are converted to HTTPS during active-job or enabled-monitor recovery.
3. Start one process on the copy. Check `PRAGMA integrity_check`, record IDs,
   counts, client links, approvals, pending videos, media and publishing receipts.
   Restart and compare again. Rehearse the restore before upgrading the original.
4. Use one worker and keep integrations disconnected until access, queued work
   and a test render are verified. Configure a password before starting Docker.
5. On failure, stop all writers, preserve a second full snapshot and restore
   the previous build and pre-upgrade backup together. Keep loopback and login
   protection enabled. If new writes occurred, reconcile new media, records
   and actual provider posts first. Never discard SQLite to force JSON import.
   Do not delete the Docker volume.

## Docker (Series 4)

One container serves everything — backend, pipeline and the built
frontend — on a single port:

```bash
cd web/docker
# set CLIPPER_ADMIN_PASSWORD in your shell or a private .env file
docker compose up --build
# open http://localhost:8000
```

- State (SQLite jobs, clients, monitors, outputs, workspaces) persists in the
  `clipper-data` volume.
- Optional env (shell or a `.env` beside the compose file):
  `GEMINI_API_KEY` (the admin password is required), `CLIPPER_TELEGRAM_BOT_TOKEN`, `CLIPPER_TELEGRAM_CHAT_ID`,
  `CLIPPER_MAX_PARALLEL`.
- Uploader auth files (`client_secrets.json`, `youtube_token.json`,
  `instagram_config.json`, `instagram_session.json`,
  `instagram_graph.json`, `cookies.txt`) are **not** baked into the
  image: drop them into `web/docker/auth/` and the entrypoint links
  them into place at startup. The read-only mount seeds refreshable tokens
  in the private `data/.auth/` cache. Changing a seed replaces its cached copy.
  Protect backups of this directory and clear cached credentials when retiring
  accounts. The image requires a password even without Compose.
- **CPU by default.** Transcription auto-falls back to CPU (int8) when
  no CUDA libraries are present, so the plain image works anywhere.
  GPU is optional and not wired into the compose file — it would need
  the NVIDIA Container Toolkit and a CUDA-enabled base; expect CPU
  speeds either way unless you build that variant yourself.

## Smart scene detection (Series 5)

The pipeline's scorer has always ranked moments by hook strength. Series 5
adds *what kind* of moment each candidate is, and — by default — a human
checkpoint before anything is rendered: **the human is the judge, not the
labour.**

**Review mode (default for hand-created jobs).** Two new job options drive
it, both on the New Job form:

- `focus` — `mixed` (default), `comedy` or `educational`: what kind of
  moment to rank for.
- `selection_mode` — `review` (default, preselected) or `auto`.

In review mode the backend runs the pipeline with two extra flags:
`--top-n` is raised to `min(max(num_clips*3, num_clips+4), 15)` so there
are more candidates than requested, and `--stop-after-scoring` makes
`run_pipeline.py` write the scored candidates to
`<output-dir>/candidates.json` and exit 0 after the scoring step (the flag
is ignored in the pipeline's two-pass mode, which has no single source
file to render from later — such a job would simply complete end-to-end,
and the job records `selection_mode_effective`; the web backend never
passes `--two-pass` today). The job then sits in the new status
`awaiting_selection` with a `candidates` list — each with its time range,
hook title, `base_score` (the pipeline's hook score on a 0–100 scale), a
~200-character transcript excerpt, scene `tags`, `signals` and a
`final_score`. `POST /api/jobs/{id}/select {candidate_ids}` renders
exactly the picked candidates, one by one, through the same single-clip
render path as the trim editor (the job's snapshotted transcript, caption
template and brand colour, its own workspace and render lock), builds
thumbnails, and completes the job as a normal `done` job whose clips are
the selected ones, in pick order. Select on a job that isn't awaiting
selection returns 409; deleting an awaiting job works like any other
deletion. **Recovery:** on backend startup, a review job left `running`
after scoring (restart/hang) — or one that `failed` during selection
rendering but still holds `candidates.json`, its source snapshot and
transcript, with zero rendered clips — is returned to
`awaiting_selection` automatically, so the user can re-pick and
re-render without re-downloading or re-transcribing. Jobs that failed
before scoring (no `candidates.json`) are never resurrected, and
deleting a job removes it for good. Render failures now include the
last lines of FFmpeg's stderr in the job error. In `auto` mode nothing changes: the pipeline runs end-to-end
and renders the top-N, exactly as before Series 5 (monitor- and
live-created jobs always store `selection_mode: "auto"` explicitly —
automation never pauses, per the Series 3 design rule).

**Scene tags.** After scoring, ONE batched Gemini call (the Series 2
`llm.py` layer, extended with `tag_candidates()`) classifies every
candidate from its transcript excerpt into `comedy` / `emotional` /
`shocking` / `insightful` / `general`, with a 0–100 fit score and a
≤12-word reason. In review mode this happens before the pause, so the
tags drive the ranking below; in auto mode the finished clips are tagged
in the background and the tags ride on the clip records. No
`GEMINI_API_KEY` → tags stay null and the job's `ai_status` reads
`not_configured`; any LLM failure → `ai_status: "failed"`, tags null,
job completely unaffected.

**Signals (no LLM involved).**

- *Reaction spike* — the scorer also computes a fine (0.25s) loudness
  track. A candidate is flagged when, in its last 40%, some bucket rises
  to ≥ 1.8× the candidate's median loudness and a bucket within the
  preceding ~1.5s dips to ≤ 0.6× the median (the pause before the
  punchline lands). It is a loudness pattern that often coincides with
  laughter, applause or a cheer — it is **not** laughter detection, and
  the UI labels it "Reaction spike".
- *Replay heat* — for YouTube jobs the pipeline is also run with
  `--fetch-heatmap`: the download gains `--write-info-json`, and the
  info JSON's `heatmap` array (YouTube's most-replayed data — exposed
  only for some videos) is persisted as `heatmap.json` in the job's
  output dir. A candidate's `replay_heat` is the max heat value
  overlapping its range, or null when no heatmap exists.

**Focus reweighting.** Candidates are ordered by `final_score` (the
Select-top-N helper uses the same order). With `base` = the pipeline
score × 100 and `cat` = the tag score for the candidate's category:

- `mixed` → `final = base`
- `comedy` → category is comedy: `final = 0.55·base + 0.45·cat`;
  otherwise `final = 0.7·base + 0.3·cat·0.5`
- `educational` → same shape with category `insightful`
- then, in comedy/educational modes: `+6` if the reaction-spike signal
  fired, `+8 · replay_heat` when a heat value is present (bonuses apply
  with or without tags)
- clamped to 0–100

Reweighting applies to the review-mode candidate list. Auto mode's
ordering is decided inside the pipeline run itself, so it is unchanged
(auto-mode clips still receive tags afterwards, for display).

## Model brain (Series 6)

Series 6 deepens the model's senses and starts collecting the data a
future learned ranker will train on.

**Visual signals.** The backend runs the pipeline with
`--visual-signals` (a scorer flag; CLI/default behaviour is unchanged
without it). Each scored candidate then also carries:

- `scene_cuts_per_min` — ffmpeg scene detection (`select='gt(scene,0.4)'`
  at width 480) over the source; the cut list is cached beside the
  transcript cache (`<stem>_cuts.json`) and recomputed only when the
  source file changes. Per candidate: cuts/minute inside its range.
- `expression` — a 0–100 face-expression-**energy** score from
  MediaPipe FaceMesh landmark geometry on sampled frames (≤2 fps, only
  inside candidate ranges, width 480, at most 600 frames per video):
  `100 · (0.55 · smile + 0.45 · openness)`, where *smile* maps mouth
  width (0.34→0, 0.50→1 of face width) and mouth-corner lift
  (0→0, 0.025→1 of face height), and *openness* maps the variation and
  mean of the mouth-open ratio. It measures expressive motion — it is
  **not emotion recognition**. Candidates show an "Expressive" badge
  at ≥ 60.

Both signals are best-effort: unavailable (no face, no MediaPipe,
ffmpeg failure) → null, never a failed run.

**LLM rubric.** The same single batched tagging call now also grades
each candidate as a standalone short: `rubric = {hook, standalone,
payoff, replay}` (0–100 each; hook = first-3-seconds pull, standalone
= makes sense without the full video, payoff = satisfying peak or
ending, replay = would rewatch/share). Candidate cards show the four
grades as mini bars. A candidate the model didn't grade has no rubric
(null) and everything behaves as in Series 5.

**final_score v2.** The Series 5 formula (above) stays as the base —
call its clamped result `v1`. Then, only when the new data is present:

- with rubric grades: `final = 0.7 · v1 + 0.3 · rubric_mean`
  (mean of the graded axes)
- `+4` when `expression ≥ 60`, `+3` when `scene_cuts_per_min ≥ 8`
- clamped to 0–100

When neither rubric nor visual signals are present, v2 reproduces the
v1 numbers exactly. Auto mode is unchanged (pipeline order; tags and
rubric still computed afterwards for display).

**Feedback dataset.** Every decision and outcome is appended to
`web/backend/data/feedback.jsonl` (one JSON object per line; appends
are locked + fsynced, and reads skip a torn final line). Event types:

| type | when | label semantics |
|---|---|---|
| `review_decision` | a review-mode user picks — **one row per candidate**, picked and rejected alike | `selected` is the human's label; `label_source: "review"` |
| `auto_outcome` | an auto-mode (or monitor/live/fallback) job completes — one row per rendered clip | `selected: true`, `label_source: "auto"` — the machine's own pick |
| `publish` | a clip reaches `published` on a platform | carries `platform` + `url` |
| `performance` | a stats refresh stores a clip's numbers | the outcome label: `views`, `likes`, `comments`, `fetched_at` |
| `agent_decision` | Series 7: the human makes their final selection on a job whose candidates carried reviewer verdicts — **one row per verdict-carrying candidate** | `agent` = the verdict (gate/confidence/reason/rank); `selected` = what the human actually did |

Candidate/clip rows carry a **feature snapshot** (`features`):
`start`, `end`, `duration`, `hook_title`, `base_score`, `final_score`
(null for auto/published clips — they were never reweighted), `tags`
(incl. `rubric`), `signals` (`reaction`, `replay_heat`,
`scene_cuts_per_min`, `expression`), `focus`, `source_type`.

The join key is **`clip_key` = `sha1("<job_id>|<start:.2f>|<end:.2f>")[:12]`**,
present on every row whose range is known (publish/performance rows
included) — a future ranker joins features → decisions → outcomes on
it. Known gap: rows for clips whose record has no start/end (very old
jobs) carry `clip_key: null` and cannot be joined.

Access: `GET /api/feedback/summary` (counts: total, per type, review
selected/rejected split, distinct clips with a performance row — the
Jobs list's Insights card shows the labelled-example count) and
`GET /api/feedback/export` (the raw JSONL as a download). Both sit
behind the same optional admin gate as the rest of the API.

## Reviewer agent (Series 7)

The reviewer agent reviews the scored candidates *for* you before the
review pause, so confirming picks takes seconds instead of minutes.
**Hard gate: the agent only recommends. It never renders and NEVER
publishes by itself** — rendering always needs your Render click and
publishing always stays the existing per-clip human click, in every
mode.

**Modes** (`review_agent` job option, on the New Job form; review-mode
jobs only):

- `assist` (**default**) — each candidate gets a verdict badge
  (approve/reject + confidence + one-line reason + suggested rank).
  High-confidence approves come **pre-ticked**; you confirm or change.
- `auto` — deliberate opt-in only. Same pause, same pre-selection of
  the agent's high-confidence picks — it does **not** skip the pause,
  auto-render, or auto-publish.
- `off` — no agent call; review works exactly as in Series 5/6.

Monitor- and live-created jobs store `review_agent: "off"` explicitly
and keep their existing fully-auto selection — automation never gains
a review pause or an agent.

**How it decides.** One extra batched Gemini call per review job
(`web/backend/reviewer.py`, same `GEMINI_API_KEY` / `CLIPPER_LLM_MODEL`
as scene tagging — no new key, no new dependency). Per candidate the
agent sees the transcript excerpt, hook/title, duration, base/final
scores, scene tag + rubric, and signals (reaction spike, replay heat,
scene cuts, expression energy). The prompt also carries a **taste
summary** built from your own past `review_decision` rows (categories
you pick/reject, average scores, recent example hooks) — with no
labelled history it says so and judges generically, conservatively.
(Keyframes are not sent in this MVP: sampled frames aren't persisted
per candidate and the LLM layer is text-only; the visual signals ride
along as numbers.)

**Confidence gate.** `confidence` is *approval* confidence (0–1: how
sure the agent is the candidate IS worth rendering):

| confidence | gate | UI |
|---|---|---|
| ≥ 0.80 | `approve` | badge + **pre-ticked** |
| ≤ 0.30 | `reject` | badge, unticked |
| between | `needs_your_eye` | flagged "Needs your eye", unticked |

The candidate panel can sort/filter by agent recommendation and has a
"Select agent-approved" button (your click, like everything else).
Verdicts ride on each candidate as `agent`; the job carries
`agent_status`: `ok` / `not_configured` (no `GEMINI_API_KEY` — clean,
flow unchanged) / `error` (call or parse failed — verdicts null, job
parks normally) / `off`. Every failure is fail-soft.

**Report card.** When you make your final selection, one
`agent_decision` feedback row per verdict-carrying candidate records
the verdict next to what you actually did. `GET
/api/reviewer/report-card` (shown in the Jobs list Insights card)
reports agent-vs-you agreement over *decided* calls (approve/reject
gates; `needs_your_eye` abstentions are counted but excluded from the
rate). Until the first decided call meets a selection, the rate is
`null` and the card shows a clean empty state.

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

## Interactive clips (Series 8)

Per-job styling toggles in the New Job form's **Interactive** group —
all **opt-in, default off**, and automation (monitors, live windows)
never enables them. With all of them off, renders, caption files and
audio are byte-identical to before. Trim re-renders and review-mode
selection renders honour the job's stored toggles. Finished clips show
small badges for whichever toggles the job used.

Two always-on render fixes from the Series 8 polish (the user's first
real full-interactive test clip): **captions now sit above the bottom
~13% of the frame** (MarginV 260 on every template, CTA pill raised to
match) so Shorts/Reels title/channel UI can't cover them — this
intentionally changes caption files versus earlier versions, toggles
off included; and a **trailing trim** caps a clip's render end at
last-spoken-word + 0.5 s when the scored end runs more than 1.5 s past
the speech (applause/credits tails), never cutting into speech.

**Punch-in zooms** (`punch_in`). The frame eases between 1.0× and
1.15× on sentence starts and after pauses of ~0.6 s or more (word
timestamps; minimum 1.6 s between changes, 0.5 s smootherstep ease —
a slow pro-editor push; softened in the Series 8 polish after the
first real test clip).
The zoom is anchored on the tracked face centre when face tracking is
active, so the speaker stays put while the frame breathes; in
blur-letterbox mode the foreground zooms around its centre and the
blurred backdrop stays still. Captions are burned after the zoom, in
output space, so they are never cropped. (The scorer's reaction signal
is a per-clip boolean without a timestamp, so it cannot place zooms —
triggers are sentence/pause only.)

**Keyword emphasis** (`caption_emphasis`). In each caption page, the
single strongest keyword scale-pops (to 132%, settling back over
~230 ms, timed to when the word is spoken) in an accent colour — the
job's brand colour when one is set, otherwise a built-in orange kept
distinct from the classic yellow karaoke fill. Candidates, strongest
first: numbers/percentages/amounts, a small curated power-word list
(English + Hinglish: *secret, never, mistake, kabhi, galti, sach, …*),
ALL-CAPS words, mid-sentence Capitalised words, then emoji-concept
words. At most one word per caption page pops, so it stays special.
Works with all three caption templates.

**Emoji accents** (`caption_emoji`, only with keyword emphasis). One
curated emoji per caption page is appended after the first concept
word anywhere on the page (*money* 💰, *fire* 🔥, *time/hours* ⏰,
*growth* 📈, *warning* ⚠️, *love* ❤️, *idea* 💡, *check* ✅,
*learn/study* 📚, *speak/voice* 🎤, *brain* 🧠, *target/goal* 🎯,
*rocket* 🚀, plus Hinglish equivalents) — even when a number wins the
emphasis pop, so "20 hours" still earns its ⏰. **Honest caveat:** whether the emoji
renders in colour depends on a colour-emoji font on the machine doing
the rendering (Windows ships Segoe UI Emoji; libass may still draw it
monochrome or as a box on systems without one) — which is exactly why
this is a separate default-off toggle. Try one clip before enabling it
for a batch.

**Sound effects** (`sfx`, step 2). A small pack of synthesized sounds
(`pipeline/sfx/*.wav`, generated automatically on first use by
`pipeline/make_sfx.py` — pure Python, no third-party audio) placed
deterministically: a **riser** at clip start, a **whoosh** on each
punch-in zoom (needs punch-in on), a **pop** on each emphasised
keyword (needs keyword emphasis on), a **ding** when the CTA card
appears (needs CTA on). With neither punch-in nor emphasis, it's just
the riser (plus ding with CTA). Caps keep it seasoning: at most 12
events per clip, at least 0.35 s apart. Speech is loudness-normalised
first (so the -14 LUFS target measures speech alone), then effects are
mixed in at -18 dB under it with a limiter ceiling — speech stays
clearly intelligible and nothing clips. These are clean, simple synth
sounds, not studio SFX; expect subtle, not cinematic. Sources without
an audio stream skip SFX with a warning.

**Hook overlay** (`hook_overlay`, step 3). The clip's hook title as a
bold pill in the upper safe zone (below platform chrome, well above
the captions) for the first ~2.5 s, sliding/fading in and fading out.
Long titles wrap to at most two lines, shrink, and ellipsise rather
than spill. Clips without a hook title skip it with a warning.

**Progress bar** (`progress_bar`, step 3). A thin (8 px) bar along the
very top edge filling left-to-right over the clip, in the brand colour
when set, otherwise emerald.

**CTA card** (`cta_card` + `cta_text`, step 3). A call-to-action pill
(default text "Follow for more", max 40 characters) above the caption
zone for the last ~1.5 s, in the brand colour when set, otherwise
emerald — it never covers the captions, even when they run to the
final frame. The pill's text colour is chosen by luminance (near-black
on light brand colours like yellow, white on dark ones); the bold
thumbnail pill follows the same rule.

**Thumbnail style** (`thumbnail_style`, step 4). `classic` (default)
is the original frame-at-40% + title thumbnail, unchanged. `bold`
samples ~6 frames and picks the one with the largest detected face
(MediaPipe when available, else OpenCV Haar, else the 40% frame),
zooms slightly toward the face with it in the upper two-thirds, adds
a dark gradient scrim, the hook shortened to at most 5 words in very
large type on a brand-colour pill in the bottom third (clear of the
right-edge buttons and bottom UI zones), and a thin brand border.
Fonts are bundle-free — first bold font found wins (Arial Black on
Windows, DejaVu/Liberation/Noto/Lato on Linux), else Pillow's default,
so the exact typeface depends on the machine. An emoji appears only
when emoji accents are on, a colour emoji font exists on the machine,
and the title carries a concept word; otherwise it is skipped
silently. Trim regeneration honours the job's stored style.

**B-roll overlays** (`broll`, step 5). When a visual concept word is
spoken — *money, city, gym, code, food, travel, nature, success,
learn, speak* and the other emoji concepts, Hinglish included — a
stock-footage window (92% of the frame width, 16:9, thin brand
border, 0.3 s fades, slight Ken Burns push) pops into the upper area
for ~2.5 s, below the hook pill when that is on, never covering
captions, CTA or the progress bar. At most 4 moments per clip, at
least 6 s apart; the speaker's audio continues (b-roll is muted).
Footage is resolved per concept in this order, fetched/planned
*before* rendering by `pipeline/broll.py` (the renderer itself only
receives local file paths + timings and never touches the network):

1. **Local folder (zero-API, most robust).** Drop your own mp4 files
   into `web/backend/data/broll_local/<concept>/` — e.g.
   `broll_local/money/anything.mp4`. No key, no network, and local
   files **win over every API provider** for that concept, so
   hand-picked footage is always what renders. The first file
   (sorted by name) in the folder is used; `.mov`/`.webm` also work.
   Concept slugs: `brain, car, city, code, fire, food, gaming, gym,
   health, idea, learn, love, money, music, nature, phone, rocket,
   speak, success, target, time, travel, warning`.
2. **Download cache** (`web/backend/data/broll_cache/`, see below).
3. **An API provider**: **Pexels** when `PEXELS_API_KEY` is set,
   else **Pixabay** (`PIXABAY_API_KEY`), else **Coverr**
   (`COVERR_API_KEY`). Pexels paused new API key issuance (Dec 2026)
   and Pixabay can rate-limit by IP, so for a new setup Pixabay
   ([pixabay.com/api/docs](https://pixabay.com/api/docs)) or Coverr
   ([coverr.co/developers](https://coverr.co/developers)) is the way
   in — free keys, set as environment variables on the backend,
   never pasted in chat:

```bash
export PIXABAY_API_KEY=your-key-here
# or: export COVERR_API_KEY=your-key-here
# or, if you already have one: export PEXELS_API_KEY=your-key-here
uvicorn app:app --host 127.0.0.1 --port 8000
```

Downloads (smallest file at least 720p, portrait preferred — same
rule for every provider) are cached in
`web/backend/data/broll_cache/`, keyed by query + provider + video
id, with a `credits.json` provenance manifest (provider — including
`local` for folder footage — query, provider id, photographer, page
URL, licence note). A cache hit needs no network and no key,
whichever provider fetched it originally. **No route or an API
failure never fails the job**: clips render without the missing
footage and the job carries `broll_status`
(`ready` / `not_configured` / `failed`) with a setup note on the job
page. Honest limits: concept detection is a deterministic word list,
not understanding — stock relevance varies; the first real provider
fetch still needs a live key to prove end-to-end (the smoke suite
stubs all three APIs, Coverr's parser being deliberately tolerant of
response-shape variations); local files' rights are yours.

**Split-screen layout** (`layout: "split"`, step 5). Speaker in the
top half (1080×960, face-tracked crop when available, else centre
crop; punch-in zooms this half only), bottom half cycling the
fetched b-roll clips in equal looped segments — or a blurred,
darkened zoom of the source when b-roll is off or no footage was
available. In split layout the b-roll fills the bottom half
*instead of* window overlays. Captions sit just below the seam, the
CTA pill anchors at the bottom of the speaker half (above the
captions), the hook pill stays in the top zone and the progress bar
on the top edge. Keyword emphasis, emoji, SFX and the bold
thumbnail are unchanged. `standard` (default) is byte-identical to
before.

## MVP limits (known, deliberate)

- **Single operator.** The optional admin gate (above) protects the one
  operator's instance; there are no user accounts and no per-client
  logins — clients are organising labels, not users.
- **Polling, not push.** The UI refreshes job status every 3 s while a job is
  active; no websockets/SSE yet.
- **Local disk storage.** Uploads, outputs and SQLite live in
  `web/backend/data/`. The per-file cap is 8 GiB.
- Deleting a job removes rendered clips and its private workspace. The
  original upload is retained by default. Removal requires explicit consent
  and a verified, unshared upload path.
- **Publishing needs your own account setup** (files listed above) — the
  web layer adds no credentials of its own. Upload text is the AI text
  when generated/edited, otherwise the hook title + default hashtags.
- **Live mode is verified against a simulated growing file**, not a real
  livestream: the chunker, window cutting, child jobs and stop semantics
  are smoke-tested end-to-end, but the `yt-dlp --live-from-start`
  recorder path itself still needs a first real-stream run.
