---
name: universal-clipper
description: >-
  Automatically turns any YouTube video/livestream or local video file into
  9:16 vertical Shorts (1080x1920) with dynamic ASS karaoke captions, smart
  face/subject tracking via MediaPipe, viral hook scoring, and clean temp
  cleanup. Supports English, Hindi, and Hinglish. Outputs H.264 MP4s into
  ./final_clips/.
trigger: model_decision
---

# Universal Clipper — Full Skill Instructions

## Overview

This skill drives the full pipeline: **Ingest → Transcribe → Score → Render → Cleanup**.
All scripts live in `./pipeline/`. All intermediate files go to `./temp_work/`. All
finished clips go to `./final_clips/`.

---

## Step 0 — Prerequisites Check

Before running, verify these are available on PATH or via `pip`:

| Tool | Check command |
|------|---------------|
| `ffmpeg` | `ffmpeg -version` |
| `yt-dlp` | `yt-dlp --version` |
| `faster-whisper` | `pip show faster-whisper` |
| `opencv-python` | `pip show opencv-python` |
| `mediapipe` | `pip show mediapipe` |

If any are missing, run: `pip install faster-whisper opencv-python mediapipe yt-dlp`
and install FFmpeg via `winget install Gyan.FFmpeg`.

---

## Step 1 — Ingest

### YouTube / Livestream
```bash
yt-dlp \
  --extractor-args "youtube:player_client=android,web" \
  -f "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best" \
  --merge-output-format mp4 \
  -o "./temp_work/%(id)s.%(ext)s" \
  "<URL>"
```

### Local file
Copy or symlink the file into `./temp_work/<filename>.mp4`. The pipeline picks it up automatically.

**Key yt-dlp flags:**
- `--extractor-args "youtube:player_client=android,web"` — avoids 403 blocks on restricted streams
- `-f "bestvideo+bestaudio"` — downloads best quality and merges
- `--merge-output-format mp4` — always outputs an MP4

---

## Step 2 — Transcribe (faster-whisper)

Run `pipeline/transcribe.py`:

```bash
python pipeline/transcribe.py --input ./temp_work/<video>.mp4 --output ./temp_work/<video>.json
```

**What it does:**
- Loads `faster-whisper` with model `base` (balances speed vs accuracy)
- Auto-detects language: English, Hindi (`hi`), or Hinglish (mixed)
- Outputs word-level timestamps as JSON: `[{word, start, end}, ...]`
- Also writes a `.srt` for reference

**Model sizing guide:**
| Model | VRAM | Speed | Use when |
|-------|------|-------|----------|
| `tiny` | <1 GB | fastest | quick drafts |
| `base` | ~1 GB | fast | **default** |
| `small` | ~2 GB | balanced | Hindi accuracy |
| `medium` | ~5 GB | slow | best accuracy |

---

## Step 3 — Viral Hook Scoring

Run `pipeline/score_clips.py`:

```bash
python pipeline/score_clips.py --transcript ./temp_work/<video>.json --output ./temp_work/<video>_clips.json
```

**Scoring signals (weighted):**
| Signal | Weight | Description |
|--------|--------|-------------|
| Energy words | 30% | "insane", "wait", "bro", "actually", "secret", "never" etc. |
| Question hooks | 20% | Sentences ending in `?` near segment start |
| Emotional peaks | 20% | Words like "shocked", "crazy", "unbelievable", "finally" |
| Pacing | 15% | High WPM segments (excitement) |
| Silence gaps | 15% | Segments preceded by 1–3s silence (natural breaks) |

Outputs top 5–10 clip candidates with `{start, end, score, hook_text}`.
Each clip is 30–90 seconds long (configurable via `--min-duration` / `--max-duration`).

---

## Step 4 — Render (Smart 9:16 + ASS Captions)

Run `pipeline/render_clips.py`:

```bash
python pipeline/render_clips.py \
  --video ./temp_work/<video>.mp4 \
  --clips ./temp_work/<video>_clips.json \
  --transcript ./temp_work/<video>.json \
  --output-dir ./final_clips/
```

### Smart Framing (MediaPipe Face Detection)
1. Samples 1 frame per second from the clip segment
2. Uses **MediaPipe Face Detection** to locate face(s)
3. Crops a 1080×1920 window centered on the detected face
4. Fallback: **center-crop with blurred background** (Gaussian blur, scale-to-fill technique via FFmpeg `scale + boxblur + overlay`)

### ASS Caption Style (Karaoke)
Dynamic word-level highlighting via `.ass` subtitle format:

```
Style: Default,Arial Black,52,&H00FFFFFF,&H0000FFFF,&H00000000,&H88000000,
       1,0,0,0,100,100,0,0,1,4,2,2,10,10,40,1
```

| Property | Value |
|----------|-------|
| Font | Arial Black (bold sans-serif) |
| Base color | White `&H00FFFFFF` |
| Active word | Yellow `&H0000FFFF` |
| Outline | Heavy black, size 4 |
| Shadow | Semi-transparent |
| Position | Lower-middle safe zone (MarginV 40) |
| Animation | `\k` karaoke tags per word |

### FFmpeg render command (per clip)
```bash
ffmpeg -i input.mp4 -vf "
  scale=1080:1920:force_original_aspect_ratio=increase,
  crop=1080:1920,
  ass=captions.ass
" -c:v libx264 -preset fast -crf 23 -c:a aac -b:a 192k \
  -movflags +faststart output.mp4
```

For center-crop fallback with blur:
```bash
ffmpeg -i input.mp4 -filter_complex "
  [0:v]scale=1080:1920:force_original_aspect_ratio=increase,
        crop=1080:1920,
        boxblur=20:5[bg];
  [0:v]scale=-1:1080[fg];
  [bg][fg]overlay=(W-w)/2:(H-h)/2,
  ass=captions.ass[out]
" -map "[out]" -map 0:a -c:v libx264 -preset fast -crf 23 \
  -c:a aac -b:a 192k -movflags +faststart output.mp4
```

### Output naming
`./final_clips/<video_id>_clip<N>_score<SCORE>.mp4`

---

## Step 5 — Auto-Upload (YouTube Shorts API)

Run `pipeline/uploader.py`:

```bash
# Upload a single clip
python pipeline/uploader.py --video ./final_clips/<clip>.mp4 --title "Viral Title #Shorts" --privacy private

# Or process all pending clips in queue
python pipeline/uploader.py --process-queue
```

- Injects `#Shorts` in title and description.
- Sets category to Gaming (`ID 20`).
- Supports `private`, `unlisted`, or `public`.
- Uses Google OAuth (`client_secrets.json`). If credentials are not yet configured, clips are automatically staged to `final_clips/upload_queue.json` for one-click upload once authenticated.

---

## Step 6 — Live Web Dashboard & Tracker

A real-time web dashboard runs on:
👉 **`http://localhost:5500`**

Launch anytime via:
```bash
python pipeline/tracker.py
```
- Real-time pipeline progress (Download → Transcribe → Score → Render → Upload)
- Scored clip list with hooks, titles, and virality badges
- Live video player for finished Shorts in `./final_clips/`
- One-click upload trigger buttons

---

## Step 7 — Cleanup

After all clips are confirmed rendered and uploaded:

```bash
python pipeline/cleanup.py --temp-dir ./temp_work/
```

Deletes: `.mp4`, `.json`, `.srt`, `.ass` files from `./temp_work/`.
Keeps: `./final_clips/` untouched.

---

## Full One-Command Run

```bash
python pipeline/run_pipeline.py --url "https://youtube.com/watch?v=XXXX"
# or for local file:
python pipeline/run_pipeline.py --file ./my_video.mp4
```

Optional flags:
```
--model         base|tiny|small|medium   (default: base)
--min-duration  30                       (seconds)
--max-duration  90                       (seconds)
--top-n         5                        (number of clips)
--no-cleanup                             (keep temp files)
--lang          auto|en|hi               (default: auto)
```

---

## Troubleshooting

| Problem | Fix |
|---------|-----|
| yt-dlp 403 error | Add `--extractor-args "youtube:player_client=android,web"` |
| FFmpeg not found | Run `winget install Gyan.FFmpeg` then restart terminal |
| CUDA out of memory | Switch to `--model tiny` or `--device cpu` |
| No face detected | Pipeline auto-falls back to center-crop blur — no action needed |
| Hindi words garbled | Use `--model small` or `--lang hi` explicitly |
| Clip too short/long | Adjust `--min-duration` and `--max-duration` |
