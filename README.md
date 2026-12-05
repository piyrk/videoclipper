# Universal Clipper

Autonomous pipeline that turns long-form YouTube videos, livestreams, or local video files into 9:16 vertical Shorts (`1080x1920`) with ASS karaoke captions, viral hook scoring, a live local web dashboard, and direct publishing to YouTube Shorts and Instagram Reels.

## Features
- **Video Ingest (`yt-dlp`)**: Downloads YouTube videos/livestreams (with optional `cookies.txt` and Deno EJS challenge support) or processes local MP4 files.
- **Word-Level Transcription (`faster-whisper`)**: Extracts 16kHz mono audio via FFmpeg and transcribes with word-level timestamps on CUDA/CPU (English, Hindi, Hinglish).
- **Viral Hook Scoring (`pipeline/score_clips.py`)**: Scores candidate segments using energy keywords, question hooks, emotional peaks, speaking pace (WPM), and natural silence boundaries.
- **9:16 Smart Rendering (`pipeline/render_clips.py`)**: Outputs `1080x1920` H.264 MP4 clips into `./final_clips/` with Arial Black ASS karaoke subtitles and blurred background fill / face tracking fallback.
- **Live Dashboard & 1-Click Upload (`pipeline/tracker.py` + `dashboard/index.html`)**: Preview rendered clips on `http://localhost:5500` and publish directly to YouTube Shorts and Instagram Reels.

## Setup
1. Install system dependencies:
   - **FFmpeg** (`winget install Gyan.FFmpeg`)
   - **Deno** (optional, for `yt-dlp` YouTube JS challenges)
2. Install Python dependencies:
   ```bash
   pip install -r requirements.txt
   ```
3. Configure platform credentials (kept git-ignored):
   - **YouTube**: Place `client_secrets.json` in the project root and run `python pipeline/youtube_auth.py` to generate `youtube_token.json`.
   - **Instagram**: Run `python pipeline/instagram_login.py` to save `instagram_session.json` (supports `sessionid` login or 2FA), or copy `instagram_config.template.json` to `instagram_config.json`.

## Usage
Run the full pipeline:
```bash
python pipeline/run_pipeline.py --url "https://www.youtube.com/watch?v=VIDEO_ID"
# or from a local file:
python pipeline/run_pipeline.py --file ./my_video.mp4
```

Launch the live dashboard on `http://localhost:5500`:
```bash
python pipeline/tracker.py
```
