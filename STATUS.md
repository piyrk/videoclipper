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
