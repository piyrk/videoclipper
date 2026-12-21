# Verification — December 14, 2026

| Item | Status | Evidence | Laptop follow-up |
| --- | --- | --- | --- |
| Full backend smoke | Passed, exit 0 | `RENDER HARDENING CHECKS PASSED` then `SMOKE TEST PASSED` | None for smoke; synthetic media and simulated services do not prove live publishing. |
| Frontend production build | Passed, exit 0 | `tsc -b && vite build`, 26 modules transformed, `✓ built in 5.42s` | None for build. |
| Launcher | Passed | `start-clipper.bat` calls the adjacent `clipper-keys.bat` before starting the backend. Its startup block loaded both dummy variables in a temporary copy. `.gitignore:9` excludes the private file. | Restore the missing private file and restart. |
| Coverr and Gemini | Not configured | Actual backend: `COVERR_API_KEY` not-set, `GEMINI_API_KEY` not-set. `/api/diagnostics` returned `Key not set (optional)` for both, and `Key set (untested)` with dummy variables. `JobsList.tsx:127` displays that detail in System health. | Check the browser after restart; real provider authentication was not tested. |
| Upload limit | Consistent | `web/backend/app.py:81` = 8,589,934,592 bytes; lines 2694–2695 reject larger uploads with HTTP 413. `NewJob.tsx:124` and `:193` use 8 GiB for validation and both messages. `web/README.md:675` agrees. | No multi-GiB transfer performed; optionally test a real file. |
| Git | Nothing staged | `git diff --cached --name-only` empty; no secrets or data staged. | Approval required before commit or push. |

## Failures fixed

- Smoke previously assumed local OAuth files did not exist. It now runs against temporary backend and pipeline copies so test credentials and jobs stay separate. The first interrupted run's synthetic job was verified and removed.
- On Windows, FFmpeg failed during a blurred-background zoom and retried without the progress bar. Reused fixed-size zoom rendering. The full-stack pixel checks and retry tests passed.
- Corrected the stale 4 GiB browser rejection, label, documentation and backend comment. Diagnostics now say explicitly when a key is missing.

## Laptop commands (PowerShell, repository root)

Close existing Clipper servers. Restore your private batch file or create it locally:

```powershell
notepad.exe .\clipper-keys.bat
```

Use these lines, replacing placeholders only in the local editor. Save as `clipper-keys.bat`, not `.txt`. Do not use `setlocal` inside it.

```bat
@echo off
set "COVERR_API_KEY=REPLACE_LOCALLY"
set "GEMINI_API_KEY=REPLACE_LOCALLY"
```

```powershell
.\start-clipper.bat
```

Open System health and check both rows. Set means present, not authenticated.

To repeat verification:

```powershell
$env:PYTHONUTF8='1'
Push-Location web/backend
.\.venv\Scripts\python.exe smoke_test.py
Pop-Location
Push-Location web/frontend
npm.cmd run build
Pop-Location
git status --short
git diff --cached --name-only
```

## Working tree, including pre-existing edits

```text
 M pipeline/broll.py
 M pipeline/render_clips.py
 M pipeline/run_pipeline.py
 M web/README.md
 M web/backend/app.py
 M web/backend/smoke_test.py
 M web/frontend/src/App.tsx
 M web/frontend/src/api.ts
 M web/frontend/src/components/Clients.tsx
 M web/frontend/src/components/JobDetail.tsx
 M web/frontend/src/components/JobsList.tsx
 M web/frontend/src/components/Login.tsx
 M web/frontend/src/components/Monitors.tsx
 M web/frontend/src/components/NewJob.tsx
 M web/frontend/src/index.css
?? STATUS.md
?? pipeline/check_coverr.py
```

## VRAM guard — December 15, 2026 (sandbox, NOT pushed)

Why: a GTA job transcribed for 132 minutes on the 4 GB RTX 3050 —
large-v3 did not fit in VRAM, spilled to shared memory, and crawled
with no warning.

- Backend `web/backend/app.py`: `_gpu_vram_gb()` detects total VRAM
  (torch.cuda, else nvidia-smi, else null; cached). `/api/diagnostics`
  GPU check detail now reads e.g. "1 CUDA devices · 4.0 GB VRAM" and
  carries machine-readable `vram_gb`; `/api/health` mirrors
  `gpu_vram_gb`. Still 10 diagnostic checks.
- New Job: warning only, never blocks, never changes the model.
  large-v3 on <=4.5 GB VRAM shows: "Warning: large-v3 needs more than
  X GB VRAM. On this GPU it spills to shared memory and transcription
  can take hours. Use medium — same quality here, far faster. You can
  still start; your model choice will not be changed for you."
  Medium on <=4.5 GB shows a softer close-to-limit note; large-v3 with
  undetectable VRAM shows a generic >4 GB note.
- Job page: progress % + elapsed already shown; added "Looks stuck —
  progress has not moved for 10 minutes" hint with a Cancel job button
  (confirm first, deletes via existing DELETE /api/jobs/{id}). No
  auto-cancel. Default model unchanged (no silent changes).
- Verified in sandbox: `py_compile` OK; frontend `npm run build`
  passed (tsc + vite, 26 modules); full smoke suite PASSED exit 0
  (`VRAM guard diagnostics OK -> vram_gb: None` in sandbox — no GPU —
  then `RENDER HARDENING CHECKS PASSED`, `SMOKE TEST PASSED`).
- Not verified: real 4 GB detection + warning on the laptop, stuck
  hint timing on a real long job. Awaiting approval before push.

## Cancel-kill + single-instance guard — December 15, 2026

- Bug: `DELETE /api/jobs/{id}` removed the record/files but never
  stopped the running pipeline — a cancelled 132-min job kept eating
  GPU in the background. There was no process registry at all.
- Fix (`web/backend/app.py`): thread-safe registry
  `_job_processes` (job_id -> set of Popen). The pipeline, review
  selection renders, trim re-renders and publish uploads register
  there, spawned in their own process group
  (`CREATE_NEW_PROCESS_GROUP` on Windows, `start_new_session` on
  POSIX), unregistered on exit. Delete kills the whole tree first
  (Windows `taskkill /PID <pid> /T /F`; POSIX SIGTERM to the group,
  5 s grace, then SIGKILL), waits for exit so file locks release,
  then removes record/files as before. Finished/queued jobs are
  unchanged. Nothing auto-cancels — only the user's Delete/Cancel
  click kills. A job deleted between queue pickup and spawn is
  stopped at spawn; the worker never recreates a deleted job's
  outputs. Selection render stops between candidates if deleted.
  Live-session recorders are separate (own stop path, unchanged).
- Fix (`start-clipper.bat`): single-instance guard — if port 8000
  or 5173 is already LISTENING, it prints "Clipper is already
  running!", tells the user to close the "Clipper Backend" and
  "Clipper Frontend" windows first, pauses, and exits without
  starting duplicates and without closing anything automatically.
- Verified in sandbox: `py_compile` OK for app.py + smoke_test.py;
  new smoke section B2 (fake pipeline + child sleeper, both sleeping
  120 s): `cancel-kill OK (delete in 0.0s killed pipeline pid +
  child)`, `CANCEL-KILL CHECKS PASSED` — delete killed BOTH
  processes, registry empty, record 404, workspace gone. Full smoke
  suite PASSED exit 0 (`RENDER HARDENING CHECKS PASSED`,
  `SMOKE TEST PASSED`). Four smoke stubs moved from
  `subprocess.run` to the `_run_registered` seam.
- Not verified: Windows `taskkill /T /F` path and the .bat guard
  (cannot run on Linux) — laptop eyeball needed: start Clipper,
  run start-clipper.bat again (must warn + exit), then cancel a
  running job and confirm GPU use drops in Task Manager.
  Awaiting approval before push; nothing pushed.

## GPU-only transcription + live progress — December 15, 2026

- Incident: medium Whisper loaded on GPU (2999 MiB) but GPU util 0%
  and CPU spinning; no % in UI; log stale. Causes found in code:
  (1) silent CUDA->CPU fallback in transcribe.py could hide GPU
  library failures for hours; (2) segments were materialised with
  list(segs) BEFORE the progress loop, so every "[Transcribe]
  Progress" line printed only after transcription finished;
  (3) prints were block-buffered through the pipe (no flush, no
  PYTHONUNBUFFERED), so the job log/UI stayed stale; (4) download
  stage had no % signal at all; (5) New Job text wrongly implied
  only large-v3 uses CUDA.
- Fix (`pipeline/transcribe.py`): GPU-only rule — CUDA device
  present means CUDA float16, no CPU fallback; CUDA failure exits
  loud naming `pip install nvidia-cublas-cu12 nvidia-cudnn-cu12`
  (CUDA_VISIBLE_DEVICES=-1 remains the explicit CPU opt-out; CPU
  only when no CUDA device exists). Segments now stream, progress
  prints live (first segment immediately, then every 10 s), all
  prints flush=True.
- Fix (`web/backend/app.py`): PYTHONUNBUFFERED=1 in every pipeline
  child env; `_step_progress` parses yt-dlp "[download] N% of"
  during Ingesting so download shows % too.
- Fix (`NewJob.tsx`): "All models use the GPU (CUDA) when
  available. CPU fallback can be slow."
- Awaiting approval before push; nothing pushed. Laptop eyeball:
  pull + restart, run a job — download % then transcribe % should
  move live; GPU util should rise during Transcribing.

## Series 7 Reviewer Agent Assist MVP — December 17, 2026 (sandbox, NOT pushed)

- New `web/backend/reviewer.py`: one batched Gemini call per review
  job (same `GEMINI_API_KEY`/`CLIPPER_LLM_MODEL` via a new
  `llm.generate_json_text` seam; no new deps). Per candidate: transcript
  excerpt, hook/title, duration, base/final scores, scene tag + rubric,
  signals, plus a taste summary from past `review_decision` feedback
  rows (empty history = generic, conservative). Verdict:
  approve/reject + approval-confidence 0-1 + reason + suggested_rank.
  Gate: >=0.80 approve (pre-ticked), <=0.30 reject, middle
  `needs_your_eye` (unticked, flagged). Defensive parse (fences, prose,
  wrapper, partial, bad types clamped/abstain); fail-soft everywhere.
- Modes (`review_agent` job option): `assist` DEFAULT, `auto` deliberate
  opt-in (same `awaiting_selection` pause, picks pre-selected, Render
  click still required), `off` available. **The agent NEVER renders or
  publishes by itself in any mode.** Monitor/live jobs store
  `review_agent: "off"` + `selection_mode: "auto"` — unchanged.
  No key -> `agent_status: "not_configured"`, verdicts null, flow
  unchanged; reviewer error -> `agent_status: "error"`, job parks.
- Frontend: New Job reviewer-agent selector (Assist default, disabled
  outside Review mode); candidate panel verdict badge + reason +
  confidence + suggested rank, needs-your-eye flag, sort/filter by
  agent recommendation, "Select agent-approved" button, pre-ticked
  high-confidence approves; report card in Jobs Insights
  (`GET /api/reviewer/report-card`, agreement rate null = clean empty
  state). Selection writes `agent_decision` feedback rows (verdict vs
  human's final call) for the agreement maths.
- Deviation from plan: no keyframes (FrameSampler frames are not
  persisted per candidate; `llm.py` is text-only) — visual signals
  ride along as numbers. Phase 3 auto-threshold tightening and
  agent-vs-human views comparison not built (agreement rate only).
  Review-recovery re-entry re-runs the reviewer call.
- Verification (sandbox): py_compile OK for app/reviewer/llm/feedback/
  smoke_test; frontend `npm run build` passed (tsc + vite, 26 modules);
  full smoke suite PASSED exit 0 in 5m14.9s, isolated sandbox copy —
  all Series 1-8 + review-recovery + render-hardening sections green,
  incl. new SERIES 7 CHECKS (parse/gate/taste/agreement/default/
  fail-soft/no-key/assist/auto/off E2E/feedback rows/report card).
  oxlint on touched frontend files: 0 errors (9 pre-existing warnings,
  none in new code).
- Not verified on laptop: real Gemini verdict quality/taste with his
  key, pre-tick UX on a real review job, report card after real picks.
  Awaiting approval before push; nothing pushed.

## Factory P0 — audit + approval/GPU/recovery (2026-12-21, sandbox, NOT pushed)

Audit: `clipper-factory-audit-2026-12-21.md` in the goal files.
Clone verified byte-for-byte vs GitHub main `fe7c2f3` before edits.

- **Mandatory human approval, backend-enforced.** Every clip carries
  `approval {status: pending|approved|rejected, decided_at}` (older
  records default pending). `POST /api/jobs/{id}/clips/{clip}/approval`
  and explicit bulk `POST /api/jobs/{id}/clips/approval` record the
  human decision persistently with timestamp. `publish_clip` returns
  403 for pending/rejected; `_run_publish` re-validates at upload
  time. Trim re-render resets approval to pending. Agent/monitors/
  auto paths never set approval. UI: approve/reject/reset + badge on
  card and theater, publish disabled until approved, explicit
  "Approve all pending" bulk button.
- **One GPU-heavy worker by default.** `CLIPPER_MAX_PARALLEL` default
  2 -> 1 (raising it is explicit opt-in).
- **Default Whisper model medium** (backend options, upload fallback,
  New Job UI); small remains the fallback; large-v3 never default.
- **GPU/queue status.** `/api/health` adds `gpu {name, vram_used_gb,
  vram_total_gb}` + `workers {active, limit, queued}`; diagnostics
  GPU line shows name, used/total VRAM, workers, queued.
- **Crash recovery.** A job running at backend restart is re-queued
  once (`restart_count` guard), second interruption fails loudly.
  Queued/review recovery unchanged.
- Verification (sandbox, no GPU, not Windows): FACTORY P0 APPROVAL
  CHECKS PASSED; Series 1-6 smoke sections PASSED; frontend
  `npm run build` PASSED. Full smoke still stops at the PRE-EXISTING
  Series 8 synthetic punch-in zoom assertion in this sandbox
  (identical failure on unmodified main; later sections not reached
  in a linear run). Real CUDA/Windows behaviour NOT verified here.
- Laptop test after an approved push: `git pull` in aads, restart via
  start-clipper.bat, open a finished job, confirm publish buttons are
  disabled until Approve, approve one clip and publish (private),
  trim an approved clip and confirm approval resets, check System
  health GPU line, run one medium-model podcast job and confirm
  `[Transcribe] Compute device: CUDA (float16)` in the backend log.
