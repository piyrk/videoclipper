#!/usr/bin/env python3
"""
run_pipeline.py — Master orchestrator for the Universal Clipper pipeline.

Usage:
  python pipeline/run_pipeline.py --url "https://youtube.com/watch?v=XXXX"
  python pipeline/run_pipeline.py --file ./my_video.mp4
  python pipeline/run_pipeline.py --url "..." --model small --top-n 10 --max-duration 60
"""
import argparse, json, os, subprocess, sys, time
from pathlib import Path

PIPELINE_DIR = Path(__file__).parent
WORKSPACE_DIR = PIPELINE_DIR.parent
TEMP_DIR = WORKSPACE_DIR / "temp_work"
OUTPUT_DIR = WORKSPACE_DIR / "final_clips"

def run_step(label: str, cmd: list) -> bool:
    print(f"\n{'='*60}")
    print(f"[Pipeline] ► {label}")
    print(f"{'='*60}")
    result = subprocess.run(cmd, cwd=str(WORKSPACE_DIR))
    if result.returncode != 0:
        print(f"[Pipeline][ERROR] Step '{label}' failed with code {result.returncode}")
        return False
    return True

def download_video(url: str, temp_dir: Path) -> Path | None:
    """Download YouTube video via yt-dlp. Returns path to downloaded file."""
    temp_dir.mkdir(parents=True, exist_ok=True)

    cookie_file = WORKSPACE_DIR / "cookies.txt"
    extra_args = []
    if cookie_file.exists():
        extra_args += ["--cookies", str(cookie_file)]
    extra_args += ["--remote-components", "ejs:github"]

    # First, get the video ID/filename without downloading
    info_cmd = [
        "yt-dlp",
        *extra_args,
        "--print", "%(id)s",
        "--no-download",
        url
    ]
    result = subprocess.run(info_cmd, capture_output=True, text=True)
    video_id = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else "video"

    out_template = str(temp_dir / f"{video_id}.%(ext)s")

    print(f"[Download] Video ID: {video_id}")
    print(f"[Download] Output → {temp_dir}")

    dl_cmd = [
        "yt-dlp",
        *extra_args,
        "-f", "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=1080]+bestaudio/best[height<=1080]/best",
        "--merge-output-format", "mp4",
        "--no-playlist",
        "--progress",
        "-o", out_template,
        url,
    ]
    result = subprocess.run(dl_cmd, cwd=str(WORKSPACE_DIR))
    if result.returncode != 0:
        print(f"[Download][ERROR] yt-dlp failed")
        return None

    # Find the downloaded file
    mp4_files = list(temp_dir.glob(f"{video_id}*.mp4"))
    if mp4_files:
        return mp4_files[0]

    # Fallback: any new MP4
    all_mp4 = sorted(temp_dir.glob("*.mp4"), key=lambda f: f.stat().st_mtime, reverse=True)
    return all_mp4[0] if all_mp4 else None


def main():
    parser = argparse.ArgumentParser(
        description="Universal Clipper — Full auto-pipeline from video to viral Shorts",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python pipeline/run_pipeline.py --url "https://youtube.com/watch?v=dQw4w9WgXcQ"
  python pipeline/run_pipeline.py --file ./vlog.mp4 --model small --top-n 10
  python pipeline/run_pipeline.py --url "..." --min-duration 45 --max-duration 60 --no-cleanup
        """
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--url", help="YouTube/livestream URL to download and process")
    source.add_argument("--file", help="Local video file path to process")

    parser.add_argument("--model", default="base", choices=["tiny", "base", "small", "medium", "large-v3"],
                        help="Whisper model size (default: base)")
    parser.add_argument("--lang", default=None, help="Language: en, hi, or None for auto-detect")
    parser.add_argument("--min-duration", type=float, default=30, help="Min clip duration in seconds")
    parser.add_argument("--max-duration", type=float, default=90, help="Max clip duration in seconds")
    parser.add_argument("--top-n", type=int, default=7, help="Number of clips to generate")
    parser.add_argument("--no-cleanup", action="store_true", help="Keep temp files after rendering")
    parser.add_argument("--output-dir", default=str(OUTPUT_DIR), help="Output directory for clips")
    args = parser.parse_args()

    t_start = time.time()
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    print(f"""
╔══════════════════════════════════════════════════════╗
║          UNIVERSAL CLIPPER — AUTO PIPELINE           ║
║  Model: {args.model:<10} Lang: {str(args.lang):<8} Top-N: {args.top_n:<4}        ║
║  Duration: {args.min_duration:.0f}s–{args.max_duration:.0f}s    Output: {output_dir}
╚══════════════════════════════════════════════════════╝
""")

    # ── Step 1: Ingest ────────────────────────────────────────────────────────
    if args.url:
        print("[Pipeline] Step 1/4 — Downloading video...")
        video_path = download_video(args.url, TEMP_DIR)
        if not video_path:
            print("[Pipeline][FATAL] Download failed. Exiting.")
            sys.exit(1)
    else:
        video_path = Path(args.file)
        if not video_path.exists():
            print(f"[Pipeline][FATAL] File not found: {video_path}")
            sys.exit(1)
        print(f"[Pipeline] Step 1/4 — Using local file: {video_path}")

    stem = video_path.stem
    transcript_json = TEMP_DIR / f"{stem}_transcript.json"
    clips_json = TEMP_DIR / f"{stem}_clips.json"

    # ── Step 2: Transcribe ────────────────────────────────────────────────────
    lang_args = ["--lang", args.lang] if args.lang else []
    ok = run_step("Transcribe (faster-whisper)", [
        sys.executable, str(PIPELINE_DIR / "transcribe.py"),
        "--input", str(video_path),
        "--output", str(transcript_json),
        "--model", args.model,
        *lang_args,
    ])
    if not ok:
        sys.exit(1)

    # ── Step 3: Score Clips ───────────────────────────────────────────────────
    ok = run_step("Score viral clip candidates", [
        sys.executable, str(PIPELINE_DIR / "score_clips.py"),
        "--transcript", str(transcript_json),
        "--output", str(clips_json),
        "--min-duration", str(args.min_duration),
        "--max-duration", str(args.max_duration),
        "--top-n", str(args.top_n),
    ])
    if not ok:
        sys.exit(1)

    # Print clip summary
    with open(clips_json, encoding="utf-8") as f:
        clips = json.load(f)
    print(f"\n[Pipeline] 🎯 Top {len(clips)} clip candidates:")
    for i, c in enumerate(clips, 1):
        print(f"  {i}. {c['start']:.0f}s–{c['end']:.0f}s | score={c['score']:.3f} | \"{c.get('hook_text','')[:55]}\"")

    # ── Step 4: Render ────────────────────────────────────────────────────────
    ok = run_step("Render 9:16 Shorts (FFmpeg + MediaPipe)", [
        sys.executable, str(PIPELINE_DIR / "render_clips.py"),
        "--video", str(video_path),
        "--clips", str(clips_json),
        "--transcript", str(transcript_json),
        "--output-dir", str(output_dir),
    ])
    if not ok:
        sys.exit(1)

    # ── Step 5: Cleanup ───────────────────────────────────────────────────────
    if not args.no_cleanup:
        run_step("Cleanup temp files", [
            sys.executable, str(PIPELINE_DIR / "cleanup.py"),
            "--temp-dir", str(TEMP_DIR),
        ])
    else:
        print("[Pipeline] Skipping cleanup (--no-cleanup)")

    elapsed = time.time() - t_start
    clips_out = list(output_dir.glob(f"{stem}_clip*.mp4"))
    print(f"""
╔══════════════════════════════════════════════════════╗
║                  ✅ PIPELINE COMPLETE                 ║
╠══════════════════════════════════════════════════════╣
║  Source  : {str(video_path.name)[:48]}
║  Clips   : {len(clips_out)} MP4(s) in {output_dir}
║  Time    : {elapsed:.0f}s elapsed
╚══════════════════════════════════════════════════════╝
""")

if __name__ == "__main__":
    main()
