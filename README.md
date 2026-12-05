# Universal Clipper

Turn long-form YouTube videos, livestreams, or local video files into ready-to-post **9:16 vertical Shorts/Reels** (`1080×1920`) — automatically.

The pipeline downloads the source, transcribes it with word-level timestamps, scores the most "viral-worthy" moments, renders clips with karaoke-style captions and loudness-normalised audio, and publishes them to **YouTube Shorts** and **Instagram Reels** from a local web dashboard.

```
YouTube / local file
        │
        ▼
  yt-dlp ingest ──► faster-whisper transcription (word timestamps)
        │                        │
        │                        ▼
        │               viral hook scoring (hooks, questions,
        │               emotion, pace, audio energy)
        │                        │
        ▼                        ▼
  two-pass mode:           FFmpeg render ──► 1080×1920 clips
  audio first, then        (ASS karaoke captions, face-aware
  only the clip sections    crop / blurred fill, −14 LUFS)
                                   │
                                   ▼
                    dashboard ──► YouTube Shorts / Instagram Reels
                                   │
                                   ▼
                    upload history + view stats tracking
```

## Features

- **Flexible ingest** — YouTube videos and livestreams via `yt-dlp` (optional `cookies.txt` and Deno EJS challenge support), or any local video file.
- **Two-pass ingest** (`--two-pass`) — downloads only the audio first, transcribes and scores it, then downloads *just the sections* that become clips. Huge bandwidth/time saving on long streams.
- **Word-level transcription** — `faster-whisper` on CUDA or CPU; English, Hindi and Hinglish; GPU is auto-detected with a safe CPU fallback.
- **Viral hook scoring** — candidate moments are ranked by energy keywords, question hooks, emotional peaks, speaking pace (WPM), silence boundaries **and actual audio energy**, so loud, punchy moments beat quiet ones with identical text.
- **Clean clip boundaries** — clips start and end on sentence boundaries with varied, natural durations instead of hard cuts mid-sentence.
- **Broadcast-ready rendering** — `1080×1920` H.264 clips in `./final_clips/`, phrase-by-phrase karaoke captions (ASS) with energy words highlighted, face-aware cropping with a blurred-background fallback, and audio normalised to **−14 LUFS** (the Shorts/Reels standard).
- **Resume & cache** — re-running the same video skips finished work instead of starting over (`--force` to redo everything).
- **Live dashboard** — preview clips at `http://localhost:5500`, watch real pipeline state, and publish with one click. Upload queues persist and mark items done, so nothing gets uploaded twice.
- **Upload history & stats** — every publish is recorded in `final_clips/upload_history.json`; `fetch_stats.py` pulls YouTube view/like/comment counts back into it.
- **Two Instagram paths** — session-based upload (`instagrapi`), or the **official Instagram Graph API** (`--graph-api`) for professional accounts.
- **Safe cleanup** — temp files are removed after a run, but the source video and transcript are always preserved.

## Requirements

- **Python 3.10+**
- **FFmpeg** on PATH — Windows: `winget install Gyan.FFmpeg` · Linux: `sudo apt install ffmpeg`
- **NVIDIA GPU** (optional, faster transcription/rendering) — everything also runs on CPU
- **Deno** (optional, helps `yt-dlp` with YouTube JS challenges)

## Setup

```bash
git clone https://github.com/piyrk/videoclipper.git
cd videoclipper
pip install -r requirements.txt
```

### YouTube (for uploads + stats)

1. Create an OAuth client in Google Cloud Console (YouTube Data API v3) and save it as `client_secrets.json` in the project root.
2. Generate the token once:
   ```bash
   python pipeline/youtube_auth.py
   ```
   This creates `youtube_token.json`. Both files are git-ignored.

### Instagram — session path

```bash
python pipeline/instagram_login.py
```
Saves `instagram_session.json` (supports `sessionid` login and 2FA). Alternatively copy `instagram_config.template.json` to `instagram_config.json` and fill it in.

### Instagram — official Graph API path

For a professional (Creator/Business) account, create `instagram_graph.json` (git-ignored) with your access token, IG user id and a `public_base_url` — the Graph API can only fetch clips from a **public URL**, so rendered clips must be reachable online. Then publish with `--graph-api` (below).

## Usage

### Run the full pipeline

```bash
# From a YouTube URL
python pipeline/run_pipeline.py --url "https://www.youtube.com/watch?v=VIDEO_ID"

# From a local file
python pipeline/run_pipeline.py --file ./my_video.mp4

# Long stream? Use two-pass so only the needed sections download
python pipeline/run_pipeline.py --url "https://www.youtube.com/watch?v=VIDEO_ID" --two-pass
```

| Flag | Default | What it does |
|---|---|---|
| `--url` / `--file` | — | Source video (exactly one) |
| `--model` | `base` | Whisper model: `tiny` `base` `small` `medium` `large-v3` |
| `--lang` | auto | `en`, `hi`, or leave unset for auto-detect |
| `--min-duration` | `30` | Minimum clip length (seconds) |
| `--max-duration` | `90` | Maximum clip length (seconds) |
| `--top-n` | `7` | Number of clips to render |
| `--two-pass` | off | Audio-first ingest; download only clip sections |
| `--force` | off | Ignore cache and redo all stages |
| `--no-cleanup` | off | Keep temp working files after rendering |
| `--output-dir` | `./final_clips` | Where finished clips are written |

### Dashboard

```bash
python pipeline/tracker.py
```
Open `http://localhost:5500` — preview rendered clips, check pipeline/upload state, and publish to YouTube or Instagram.

### Upload stats

```bash
python pipeline/fetch_stats.py
```
Refreshes view/like/comment counts for every YouTube entry in `final_clips/upload_history.json`.

### Instagram Graph API upload

```bash
python pipeline/instagram_uploader.py --video ./final_clips/clip.mp4 --graph-api
```

## Project structure

```
videoclipper/
├── dashboard/
│   └── index.html            # local web dashboard (preview + 1-click publish)
├── pipeline/
│   ├── run_pipeline.py       # main entry point — orchestrates every stage
│   ├── transcribe.py         # faster-whisper transcription
│   ├── score_clips.py        # viral hook scoring
│   ├── render_clips.py       # FFmpeg 9:16 rendering + karaoke captions
│   ├── tracker.py            # dashboard server + pipeline state
│   ├── uploader.py           # YouTube Shorts upload queue
│   ├── instagram_uploader.py # Instagram upload (session + Graph API)
│   ├── instagram_login.py    # Instagram session login helper
│   ├── youtube_auth.py       # YouTube OAuth helper
│   ├── fetch_stats.py        # YouTube stats → upload history
│   └── cleanup.py            # safe temp-file cleanup
├── instagram_config.template.json
├── requirements.txt
└── README.md
```

Runtime outputs (all git-ignored): `final_clips/` (clips + `upload_history.json`), `temp_work/`, `pipeline_state.json`.

## Notes

- **Credentials never leave your machine** — every token/session file is listed in `.gitignore`. Never commit them.
- **Run it on your own machine/IP** for Instagram work; the session path is safest from a residential connection on hardware you control. A rented GPU box is fine for rendering, but avoid plain CPU VPS hosting for uploads.
- **First real-hardware check:** face-aware cropping uses OpenCV/MediaPipe — on the first run with a talking-head video, eyeball one clip to confirm the crop follows the face as expected.
- The Graph API path needs your clips served at a public URL (`public_base_url`) and a professional Instagram account; the session path has neither requirement.

## Author

**Piyush Kumar** — [@piyrk](https://github.com/piyrk)
