#!/usr/bin/env python3
"""
run_pipeline.py — Master orchestrator for the Universal Clipper pipeline.

Usage:
  python pipeline/run_pipeline.py --url "https://youtube.com/watch?v=XXXX"
  python pipeline/run_pipeline.py --file ./my_video.mp4
  python pipeline/run_pipeline.py --url "..." --model small --top-n 10 --max-duration 60
  python pipeline/run_pipeline.py --url "..." --two-pass   # long videos: audio first,
                                                           # then only the clip sections
"""
import argparse, json, os, subprocess, sys, time
from pathlib import Path

PIPELINE_DIR = Path(__file__).parent
WORKSPACE_DIR = PIPELINE_DIR.parent
TEMP_DIR = WORKSPACE_DIR / "temp_work"
OUTPUT_DIR = WORKSPACE_DIR / "final_clips"
STATE_FILE = WORKSPACE_DIR / "pipeline_state.json"

_pipeline_state = {
    "video_id": "",
    "video_title": "",
    "current_step": 0,
    "step_name": "Idle",
    "status": "idle",
    "clips": [],
    "paused": False,
}

# Pause/resume (user request 2026-12-21): the backend drops a flag file
# in this job's workspace; the pipeline honours it only BETWEEN stages
# (before ingest and before every run_step subprocess). A stage already
# running — Whisper mid-transcribe, FFmpeg mid-render — finishes first:
# freezing those mid-flight is not safe. While paused no stage
# subprocess exists, so the GPU/VRAM is genuinely free.
PAUSE_FILE = Path(os.environ.get("CLIPPER_PAUSE_FILE")
                  or (WORKSPACE_DIR / "pause.flag"))


def wait_if_paused(next_label: str) -> None:
    if not PAUSE_FILE.exists():
        return
    print(f"[Pipeline] Paused by user — will continue with: {next_label}")
    write_state(status="running", paused=True,
                step_name=f"Paused — next: {next_label}")
    while PAUSE_FILE.exists():
        time.sleep(1)
    write_state(status="running", paused=False)
    print("[Pipeline] Resumed by user.")

def write_state(**updates):
    """Persist live progress to pipeline_state.json for the dashboard.

    Best-effort only: any failure here is swallowed so state writing can
    never crash the pipeline itself.
    """
    try:
        _pipeline_state.update(updates)
        _pipeline_state["updated_at"] = time.time()
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(_pipeline_state, f, indent=2)
    except Exception:
        pass

def run_step(label: str, cmd: list) -> bool:
    wait_if_paused(label)
    print(f"\n{'='*60}")
    print(f"[Pipeline] ► {label}")
    print(f"{'='*60}")
    result = subprocess.run(cmd, cwd=str(WORKSPACE_DIR))
    if result.returncode != 0:
        print(f"[Pipeline][ERROR] Step '{label}' failed with code {result.returncode}")
        return False
    return True

# Always run yt-dlp through THIS Python (the backend venv), never the
# bare "yt-dlp" on PATH - the PATH copy can be an old version without
# the EJS challenge solver, which silently breaks downloads.
YT_DLP = [sys.executable, "-m", "yt_dlp"]

# Prefer H.264 (avc1) explicitly: yt-dlp's default format sorting ranks
# AV1 above H.264 at the same resolution, and an AV1-in-MP4 download can
# fail to decode in some FFmpeg builds and in OpenCV/MediaPipe face
# tracking — every selected candidate then dies with "FFmpeg failed".
# H.264 decodes everywhere; AV1/VP9 remain fallbacks if no avc1 exists.
DL_FORMAT = ("bestvideo[height<=1080][ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/"
             "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/"
             "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best")

# Pack C15: seconds of extra footage downloaded on each side of a clip in
# two-pass mode, so keyframe-aligned section cuts never eat into the clip.
SECTION_BUFFER = 2.0


def yt_dlp_extra_args() -> list:
    """Shared yt-dlp args: the user's cookies.txt if present, plus the
    EJS remote-components flag the downloads have always used."""
    extra_args = []
    cookie_file = WORKSPACE_DIR / "cookies.txt"
    if cookie_file.exists():
        extra_args += ["--cookies", str(cookie_file)]
    extra_args += ["--remote-components", "ejs:github"]
    return extra_args


def fetch_video_id(url: str) -> str:
    """Ask yt-dlp for the video's ID without downloading anything."""
    info_cmd = [
        *YT_DLP,
        *yt_dlp_extra_args(),
        "--no-playlist", "--print", "%(id,title,channel,uploader,duration)j",
        "--no-download",
        url
    ]
    result = subprocess.run(info_cmd, capture_output=True, encoding="utf-8", errors="replace")
    try:
        info = json.loads(result.stdout.strip().splitlines()[-1])
        write_state(video_title=info.get("title"), source_channel=info.get("channel") or info.get("uploader"),
                    source_duration=info.get("duration"))
        return info.get("id") or "video"
    except (ValueError, IndexError, AttributeError):
        return "video"


def download_video(url: str, temp_dir: Path, video_id: str = None,
                   write_info: bool = False) -> Path | None:
    """Download YouTube video via yt-dlp. Returns path to downloaded file.

    Series 5: write_info=True adds --write-info-json so the info JSON
    (which carries YouTube's most-replayed `heatmap` when the platform
    exposes it) lands beside the download for fetch_heatmap(). Default
    off — plain CLI downloads are unchanged.
    """
    temp_dir.mkdir(parents=True, exist_ok=True)

    extra_args = yt_dlp_extra_args()
    if video_id is None:
        video_id = fetch_video_id(url)

    out_template = str(temp_dir / f"{video_id}.%(ext)s")

    print(f"[Download] Video ID: {video_id}")
    print(f"[Download] Output → {temp_dir}")

    dl_cmd = [
        *YT_DLP,
        *extra_args,
        "-f", DL_FORMAT,
        "--merge-output-format", "mp4",
        "--no-playlist",
        "--progress",
        *(["--write-info-json"] if write_info else []),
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


def fetch_heatmap(url: str, video_id: str, temp_dir: Path):
    """Series 5: YouTube's most-replayed heatmap for a video, or None.

    The heatmap is a list of {"start_time", "end_time", "value"} segments
    that yt-dlp includes in the info JSON for SOME videos (the platform
    only exposes it when a video has enough replay data). Reads the
    {video_id}.info.json a --write-info-json download left behind; when
    there is none (cached download, two-pass audio ingest), falls back to
    one metadata-only `yt-dlp --dump-single-json` call. Any failure or a
    missing/empty heatmap returns None — the signal is simply absent.
    """
    info = None
    info_path = temp_dir / f"{video_id}.info.json"
    if info_path.exists():
        try:
            info = json.loads(info_path.read_text(encoding="utf-8"))
        except Exception:
            info = None
    if info is None:
        try:
            result = subprocess.run(
                [*YT_DLP, *yt_dlp_extra_args(), "--dump-single-json",
                 "--no-download", url],
                capture_output=True, text=True, timeout=120,
            )
            if result.returncode == 0 and result.stdout.strip():
                info = json.loads(result.stdout)
        except Exception:
            info = None
    heatmap = (info or {}).get("heatmap") or None
    if not heatmap:
        return None
    cleaned = []
    for seg in heatmap:
        try:
            cleaned.append({
                "start_time": float(seg["start_time"]),
                "end_time": float(seg["end_time"]),
                "value": float(seg["value"]),
            })
        except (KeyError, TypeError, ValueError):
            continue
    return cleaned or None


def download_audio(url: str, temp_dir: Path, video_id: str) -> Path | None:
    """Pack C15, two-pass pass 1: download ONLY the audio track.

    A multi-hour stream's audio is a few hundred MB at most, versus many
    GB of 1080p video — transcription and scoring only need the audio.
    Format is MP3 on purpose: cleanup.py's scratch list deletes .wav /
    .m4a / .webm intermediates at the end of a run, but not .mp3, so the
    two-pass audio survives and the C16 cache can reuse it next run.
    """
    temp_dir.mkdir(parents=True, exist_ok=True)
    out_template = str(temp_dir / f"{video_id}.%(ext)s")
    print(f"[Download] Audio only (two-pass) → {temp_dir}")
    cmd = [
        *YT_DLP,
        *yt_dlp_extra_args(),
        "-x", "--audio-format", "mp3",
        "--no-playlist",
        "--progress",
        "-o", out_template,
        url,
    ]
    result = subprocess.run(cmd, cwd=str(WORKSPACE_DIR))
    if result.returncode != 0:
        print("[Download][ERROR] yt-dlp audio download failed")
        return None
    audio = temp_dir / f"{video_id}.mp3"
    if audio.exists():
        return audio
    mp3s = sorted(temp_dir.glob(f"{video_id}*.mp3"))
    return mp3s[0] if mp3s else None


def download_section(url: str, sec_start: float, sec_end: float,
                     temp_dir: Path, section_stem: str) -> Path | None:
    """Pack C15, two-pass pass 2: download just one time range of the video
    (same format string as a full download). Returns the section file."""
    temp_dir.mkdir(parents=True, exist_ok=True)
    out_template = str(temp_dir / f"{section_stem}.%(ext)s")
    cmd = [
        *YT_DLP,
        *yt_dlp_extra_args(),
        "-f", DL_FORMAT,
        "--merge-output-format", "mp4",
        "--no-playlist",
        "--download-sections", f"*{sec_start:.2f}-{sec_end:.2f}",
        "--progress",
        "-o", out_template,
        url,
    ]
    result = subprocess.run(cmd, cwd=str(WORKSPACE_DIR))
    if result.returncode != 0:
        print(f"[Download][ERROR] yt-dlp section download failed ({sec_start:.1f}s–{sec_end:.1f}s)")
        return None
    mp4s = sorted(temp_dir.glob(f"{section_stem}*.mp4"))
    return mp4s[0] if mp4s else None


def section_range(clip: dict, duration: float = None, buffer: float = SECTION_BUFFER):
    """Time range to download for one clip: the clip plus `buffer` seconds
    on each side, clamped to [0, duration]. Pure function (unit-tested)."""
    sec_start = max(0.0, float(clip["start"]) - buffer)
    sec_end = float(clip["end"]) + buffer
    if duration:
        sec_end = min(sec_end, float(duration))
    return sec_start, sec_end


def make_section_clip(clip: dict, sec_start: float) -> dict:
    """Copy of a scored clip with start/end shifted into section-local
    time (t=0 at the section's first frame). Pure function (unit-tested)."""
    shifted = dict(clip)
    shifted["start"] = round(float(clip["start"]) - sec_start, 3)
    shifted["end"] = round(float(clip["end"]) - sec_start, 3)
    if "duration" in shifted:
        shifted["duration"] = round(shifted["end"] - shifted["start"], 3)
    return shifted


def make_section_transcript(transcript: dict, sec_start: float) -> dict:
    """Copy of the transcript with every word timestamp (and the total
    duration) shifted by -sec_start, matching make_section_clip.
    Pure function (unit-tested)."""
    shifted = dict(transcript)
    shifted["words"] = [
        {**w,
         "start": round(float(w["start"]) - sec_start, 3),
         "end": round(float(w["end"]) - sec_start, 3)}
        for w in transcript.get("words", [])
    ]
    if transcript.get("duration") is not None:
        shifted["duration"] = round(float(transcript["duration"]) - sec_start, 3)
    return shifted


# ── Pack C16: resume/cache for scored clips ──────────────────────────────────
# The transcript cache is keyed on the file simply existing (Pack A's safe
# cleanup keeps it). The clips cache additionally requires the sidecar
# params file to match, so changing --min-duration/--top-n re-scores.

def _score_params(args) -> dict:
    return {
        "min_duration": args.min_duration,
        "max_duration": args.max_duration,
        "top_n": args.top_n,
        # Series 3: the insight bias changes scores, so it must be part
        # of the cache key — a boosted run must never reuse (or poison)
        # an unboosted cached result, and vice versa.
        "insight_boost": getattr(args, "insight_boost", None),
        # Series 6: visual signals add keys to the scored output, so the
        # flag is part of the cache key for the same reason.
        "visual_signals": bool(getattr(args, "visual_signals", False)),
    }


def _score_cache_hit(clips_json: Path, stem: str, args) -> bool:
    params_file = TEMP_DIR / f"{stem}_clips.params.json"
    if not clips_json.exists() or not params_file.exists():
        return False
    try:
        with open(params_file, encoding="utf-8") as f:
            return json.load(f) == _score_params(args)
    except Exception:
        return False


def _write_score_params(stem: str, args):
    params_file = TEMP_DIR / f"{stem}_clips.params.json"
    try:
        with open(params_file, "w", encoding="utf-8") as f:
            json.dump(_score_params(args), f, indent=2)
    except Exception:
        pass


def caption_args(args) -> list:
    """Series 2 caption-look + Series 8 interactive flags for
    render_clips.py, shared by both render paths. Only non-default
    values are passed, so an invocation without the new flags behaves
    exactly as before."""
    extra = []
    if getattr(args, "caption_template", "classic") != "classic":
        extra += ["--caption-template", args.caption_template]
    if getattr(args, "brand_color", None):
        extra += ["--brand-color", args.brand_color]
    # Series 8 interactive options — opt-in per job, default off.
    if getattr(args, "punch_in", False):
        extra += ["--punch-in"]
    if getattr(args, "caption_emphasis", False):
        extra += ["--caption-emphasis"]
        if getattr(args, "caption_emoji", False):
            extra += ["--caption-emoji"]
    # Series 8 Steps 2+3 — opt-in per job, default off.
    if getattr(args, "sfx", False):
        extra += ["--sfx"]
    if getattr(args, "hook_overlay", False):
        extra += ["--hook-overlay"]
    if getattr(args, "progress_bar", False):
        extra += ["--progress-bar"]
    if getattr(args, "cta_card", False):
        extra += ["--cta-card"]
        cta_text = getattr(args, "cta_text", None)
        if cta_text and cta_text != "Follow for more":
            extra += ["--cta-text", cta_text]
    # Series 8 Step 5 — b-roll flag + split layout. The plan file
    # itself is appended by the render paths below (it is prepared
    # after scoring, once clip ranges are known).
    if getattr(args, "broll", False):
        extra += ["--broll"]
    if getattr(args, "layout", "standard") != "standard":
        extra += ["--layout", args.layout]
    return extra


def prepare_broll(clips: list, words: list, cache_dir, plan_path: Path):
    """Series 8 Step 5: fetch/plan b-roll BEFORE rendering (the
    renderer does no network). Writes the plan JSON to plan_path and
    returns (status, message) — ready | not_configured | failed.
    Never raises: b-roll problems degrade to no footage."""
    try:
        import broll as broll_mod
        plan, status, message = broll_mod.prepare_broll_plan(
            clips, words, cache_dir)
    except Exception as exc:  # planner itself broken — still render
        print(f"[B-roll][WARN] Planning failed ({exc}) — no b-roll")
        return "failed", f"B-roll planning failed: {exc}"
    try:
        plan_path.parent.mkdir(parents=True, exist_ok=True)
        plan_path.write_text(json.dumps(plan, indent=2), encoding="utf-8")
    except OSError as exc:
        return "failed", f"Could not write the b-roll plan: {exc}"
    moments = sum(len(c.get("moments") or []) for c in plan["clips"])
    print(f"[B-roll] Status: {status} · {moments} moment(s) planned"
          + (f" · {message}" if message else ""))
    return status, message


def write_broll_status(output_dir: Path, status: str, message) -> None:
    """Job-level b-roll outcome for the web backend to surface."""
    try:
        (output_dir / "broll_status.json").write_text(
            json.dumps({"status": status, "message": message}),
            encoding="utf-8")
    except OSError:
        pass


def render_two_pass(url: str, stem: str, clips: list, transcript_json: Path,
                    output_dir: Path, force: bool = False,
                    extra_render_args: list = None,
                    broll: bool = False, broll_cache_dir=None) -> bool:
    """Pack C15 render stage: for each scored clip, download only that
    section of the source video, render it with timestamps shifted into
    section-local time, and rename the result to the standard
    <stem>_clipNN_scoreSS.mp4 name so the dashboard, the upload hook
    lookup and the final glob all work exactly as in a normal run.

    A failed section/render skips that clip and continues; returns True
    if at least one clip ended up rendered (or already existed).
    """
    with open(transcript_json, encoding="utf-8") as f:
        transcript = json.load(f)
    duration = transcript.get("duration")

    rendered = 0
    failures = 0
    summary_clips = []
    summary_time = 0.0
    broll_outcomes = []  # (status, message) per clip, worst wins

    for i, clip in enumerate(clips, 1):
        score_str = str(int(clip.get("score", 0) * 100))
        target_name = f"{stem}_clip{i:02d}_score{score_str}.mp4"
        target_path = output_dir / target_name

        # Same skip rule render_clips.py uses for normal renders.
        if (not force and target_path.exists()
                and target_path.stat().st_size > 10 * 1024 * 1024):
            print(f"[Two-Pass] ✓ Clip {i} already rendered ({target_name}) — skipping.")
            rendered += 1
            continue

        sec_start, sec_end = section_range(clip, duration)
        section_stem = f"{stem}_section{i:02d}"
        print(f"\n[Two-Pass] ── Clip {i}/{len(clips)}: section {sec_start:.1f}s–{sec_end:.1f}s")

        section_path = download_section(url, sec_start, sec_end, TEMP_DIR, section_stem)
        if section_path is None:
            print(f"[Two-Pass][ERROR] Section download failed for clip {i} — skipping this clip.")
            failures += 1
            continue

        # Per-clip inputs for render_clips.py, in section-local time.
        # (Named *.clips.json / *.transcript.json so the dashboard's
        # *_clips.json glob never mistakes them for the main clips file.)
        section_clips = TEMP_DIR / f"{section_stem}.clips.json"
        with open(section_clips, "w", encoding="utf-8") as f:
            json.dump([make_section_clip(clip, sec_start)], f, indent=2)
        section_transcript = TEMP_DIR / f"{section_stem}.transcript.json"
        with open(section_transcript, "w", encoding="utf-8") as f:
            json.dump(make_section_transcript(transcript, sec_start), f,
                      ensure_ascii=False, indent=2)

        # Series 8 Step 5: plan this section's b-roll (section-local
        # times) before rendering it.
        plan_args = []
        if broll:
            shifted = make_section_transcript(transcript, sec_start)
            plan_path = TEMP_DIR / f"{section_stem}.broll_plan.json"
            broll_outcomes.append(prepare_broll(
                [make_section_clip(clip, sec_start)],
                shifted.get("words", []), broll_cache_dir, plan_path))
            plan_args = ["--broll-plan", str(plan_path)]

        run_step(f"Render clip {i} (two-pass section)", [
            sys.executable, str(PIPELINE_DIR / "render_clips.py"),
            "--video", str(section_path),
            "--clips", str(section_clips),
            "--transcript", str(section_transcript),
            "--output-dir", str(output_dir),
            *(extra_render_args or []),
            *plan_args,
        ])

        # Genuine success is proven by this call's render_summary.json —
        # a failed ffmpeg run can still leave a 0-byte shell file behind,
        # so existence of the output file alone is NOT proof of a render.
        summary_path = output_dir / "render_summary.json"
        call_summary = None
        if summary_path.exists():
            try:
                with open(summary_path, encoding="utf-8") as f:
                    call_summary = json.load(f)
            except Exception:
                call_summary = None
        entry = None
        if call_summary:
            for e in call_summary.get("clips", []):
                if e.get("filename", "").startswith(f"{section_stem}_clip01_"):
                    entry = e
                    break
        produced = output_dir / entry["filename"] if entry else None
        if produced is None or not produced.exists() or produced.stat().st_size == 0:
            # Remove any empty shell a failed ffmpeg run left behind.
            for stub in output_dir.glob(f"{section_stem}_clip01_*.mp4"):
                try:
                    stub.unlink()
                except Exception:
                    pass
            print(f"[Two-Pass][ERROR] Render produced no file for clip {i} — skipping this clip.")
            failures += 1
            continue

        # Fold this call's summary into the run total before the next
        # call overwrites it, pointing its entry at the final name.
        summary_time += call_summary.get("total_time_seconds", 0)
        entry["filename"] = target_name
        summary_clips.append(entry)

        if produced.name != target_name:
            os.replace(produced, target_path)
        print(f"[Two-Pass] ✓ Clip {i} → {target_name}")
        rendered += 1

    if broll and broll_outcomes:
        rank = {"ready": 0, "not_configured": 1, "failed": 2}
        worst = max(broll_outcomes, key=lambda o: rank.get(o[0], 2))
        write_broll_status(output_dir, worst[0], worst[1])

    if summary_clips:
        with open(output_dir / "render_summary.json", "w", encoding="utf-8") as f:
            json.dump({
                "total_time_seconds": round(summary_time, 1),
                "clips_count": len(summary_clips),
                "clips": summary_clips,
            }, f, indent=2)

    if failures:
        print(f"[Two-Pass] {failures} clip(s) failed and were skipped; {rendered} rendered.")
    return rendered > 0 or not clips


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
    parser.add_argument("--caption-template", default="classic",
                        choices=["classic", "bold", "minimal"],
                        help="Caption style template passed to render_clips.py "
                             "(default: classic — the original look)")
    parser.add_argument("--brand-color", default=None,
                        help="Caption highlight (brand) colour, hex like #FF5733 "
                             "(default: the classic yellow)")
    parser.add_argument("--punch-in", action="store_true",
                        help="Series 8, opt-in: face-anchored punch-in zooms "
                             "in render_clips.py. Default off.")
    parser.add_argument("--caption-emphasis", action="store_true",
                        help="Series 8, opt-in: keyword scale-pop + accent "
                             "colour in captions. Default off.")
    parser.add_argument("--caption-emoji", action="store_true",
                        help="Series 8, opt-in: emoji after concept words "
                             "(only with --caption-emphasis). Default off.")
    parser.add_argument("--sfx", action="store_true",
                        help="Series 8, opt-in: synthesized sound effects "
                             "mixed under speech. Default off.")
    parser.add_argument("--hook-overlay", action="store_true",
                        help="Series 8, opt-in: hook title pill for the "
                             "first ~2.5s. Default off.")
    parser.add_argument("--progress-bar", action="store_true",
                        help="Series 8, opt-in: top-edge progress bar. "
                             "Default off.")
    parser.add_argument("--cta-card", action="store_true",
                        help="Series 8, opt-in: CTA pill for the last "
                             "~1.5s. Default off.")
    parser.add_argument("--cta-text", default="Follow for more",
                        help="CTA card text (only with --cta-card).")
    parser.add_argument("--broll", action="store_true",
                        help="Series 8, opt-in: stock b-roll overlays "
                             "on concept words (local broll_local/ "
                             "folder, or PIXABAY_API_KEY / "
                             "COVERR_API_KEY / PEXELS_API_KEY env var; "
                             "default off).")
    parser.add_argument("--layout", default="standard",
                        choices=["standard", "face", "full", "split"],
                        help="Series 8: standard 9:16 or split-screen.")
    parser.add_argument("--broll-cache-dir", default=None,
                        help="B-roll download cache + credits manifest "
                             "directory (default: "
                             "web/backend/data/broll_cache).")
    parser.add_argument("--insight-boost", default=None,
                        choices=["question", "number", "statement"],
                        help="Series 3, opt-in: bias scoring toward candidates whose "
                             "opening matches this pattern (the web app passes the "
                             "best-performing opening pattern from published-clip "
                             "stats, only when the user enabled it). Absent = "
                             "scoring exactly as before.")
    parser.add_argument("--two-pass", action="store_true",
                        help="URL only: download audio first, transcribe + score, then download "
                             "only the chosen clip sections (big saving on long videos). "
                             "Ignored for --file input.")
    parser.add_argument("--force", action="store_true",
                        help="Ignore all caches (downloaded source, transcript, scored clips) "
                             "and redo every step")
    parser.add_argument("--stop-after-scoring", action="store_true",
                        help="Series 5 (web review mode): after scoring, write the "
                             "candidates to <output-dir>/candidates.json and exit 0 "
                             "without rendering — the caller renders chosen "
                             "candidates later. Ignored in --two-pass mode (there "
                             "is no single source file to render from later).")
    parser.add_argument("--fetch-heatmap", action="store_true",
                        help="Series 5: capture YouTube's most-replayed heatmap "
                             "(when the platform exposes one) into "
                             "<output-dir>/heatmap.json. Adds --write-info-json "
                             "to the download. URL input only; default off.")
    parser.add_argument("--visual-signals", action="store_true",
                        help="Series 6: pass --visual-signals to the scorer so "
                             "each candidate gains scene_cuts_per_min + "
                             "expression keys (best-effort; null when a signal "
                             "is unavailable). Default off — scoring output is "
                             "unchanged without it.")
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
    wait_if_paused("Ingesting")
    write_state(status="running", current_step=1, step_name="Ingesting")
    two_pass = bool(args.two_pass and args.url)
    if args.two_pass and args.file:
        print("[Pipeline] Note: --two-pass only applies to --url input "
              "(a local file is already on disk) — ignoring it.")
    video_path = None   # full source video (None in two-pass mode)
    media_path = None   # file fed to transcription + the scoring energy track

    if two_pass:
        # Pack C15: audio first; the full video is never downloaded.
        print("[Pipeline] Step 1/4 — Two-pass ingest: downloading audio only...")
        video_id = fetch_video_id(args.url)
        audio_path = TEMP_DIR / f"{video_id}.mp3"
        if audio_path.exists() and not args.force:
            print(f"[Cache] Reusing downloaded audio: {audio_path}")
        else:
            audio_path = download_audio(args.url, TEMP_DIR, video_id)
            if not audio_path:
                write_state(status="failed", step_name="Download failed")
                print("[Pipeline][FATAL] Audio download failed. Exiting.")
                sys.exit(1)
        media_path = audio_path
        stem = video_id
        write_state(video_id=stem)
    elif args.url:
        print("[Pipeline] Step 1/4 — Downloading video...")
        # Pack C16: reuse a previous download of the same video if present.
        video_id = fetch_video_id(args.url) if not args.force else None
        cached_video = None
        if video_id and video_id != "video":
            matches = sorted(TEMP_DIR.glob(f"{video_id}*.mp4"))
            if matches:
                cached_video = matches[0]
        if cached_video is not None:
            print(f"[Cache] Reusing downloaded video: {cached_video}")
            video_path = cached_video
        else:
            video_path = download_video(args.url, TEMP_DIR, video_id=video_id,
                                        write_info=bool(args.fetch_heatmap))
            if not video_path:
                write_state(status="failed", step_name="Download failed")
                print("[Pipeline][FATAL] Download failed. Exiting.")
                sys.exit(1)
        media_path = video_path
        stem = video_path.stem
        write_state(video_id=stem)
    else:
        video_path = Path(args.file)
        if not video_path.exists():
            write_state(status="failed", step_name="Input file not found")
            print(f"[Pipeline][FATAL] File not found: {video_path}")
            sys.exit(1)
        print(f"[Pipeline] Step 1/4 — Using local file: {video_path}")
        media_path = video_path
        stem = video_path.stem
        write_state(video_id=stem, video_title=video_path.name)

    transcript_json = TEMP_DIR / f"{stem}_transcript.json"
    clips_json = TEMP_DIR / f"{stem}_clips.json"

    # Series 5: most-replayed heatmap capture (flag-guarded, URL only).
    # Best-effort — a missing heatmap just means the signal is absent.
    if args.fetch_heatmap and args.url:
        heatmap = fetch_heatmap(args.url, stem, TEMP_DIR)
        if heatmap:
            (output_dir / "heatmap.json").write_text(
                json.dumps(heatmap), encoding="utf-8")
            print(f"[Pipeline] Most-replayed heatmap captured: "
                  f"{len(heatmap)} segments → {output_dir / 'heatmap.json'}")
        else:
            print("[Pipeline] No most-replayed heatmap available for this video.")

    # ── Step 2: Transcribe ────────────────────────────────────────────────────
    write_state(status="running", current_step=2, step_name="Transcribing (faster-whisper)")
    if transcript_json.exists() and not args.force:
        print(f"[Cache] Reusing transcript: {transcript_json}")
    else:
        lang_args = ["--lang", args.lang] if args.lang else []
        ok = run_step("Transcribe (faster-whisper)", [
            sys.executable, str(PIPELINE_DIR / "transcribe.py"),
            "--input", str(media_path),
            "--output", str(transcript_json),
            "--model", args.model,
            *lang_args,
        ])
        if not ok:
            write_state(status="failed", step_name="Transcription failed")
            sys.exit(1)

    # ── Step 3: Score Clips ───────────────────────────────────────────────────
    write_state(status="running", current_step=3, step_name="Scoring clip candidates")
    if not args.force and _score_cache_hit(clips_json, stem, args):
        print(f"[Cache] Reusing scored clips: {clips_json}")
    else:
        ok = run_step("Score viral clip candidates", [
            sys.executable, str(PIPELINE_DIR / "score_clips.py"),
            "--transcript", str(transcript_json),
            "--output", str(clips_json),
            "--min-duration", str(args.min_duration),
            "--max-duration", str(args.max_duration),
            "--top-n", str(args.top_n),
            # Series 3 insight bias — passed only when explicitly set, so
            # the scorer invocation is identical to before by default.
            *(["--insight-boost", args.insight_boost] if args.insight_boost else []),
            # Series 6 visual signals — same opt-in pattern.
            *(["--visual-signals"] if args.visual_signals else []),
            # Pack B: lets the scorer add its audio-energy component; if the
            # audio can't be decoded it falls back to text-only scoring.
            # Pack C15: in two-pass mode this is the audio file — PyAV
            # decodes its audio stream exactly the same way.
            "--video", str(media_path),
        ])
        if not ok:
            write_state(status="failed", step_name="Scoring failed")
            sys.exit(1)
        _write_score_params(stem, args)

    # Print clip summary
    with open(clips_json, encoding="utf-8") as f:
        clips = json.load(f)
    write_state(clips=clips)
    print(f"\n[Pipeline] 🎯 Top {len(clips)} clip candidates:")
    for i, c in enumerate(clips, 1):
        print(f"  {i}. {c['start']:.0f}s–{c['end']:.0f}s | score={c['score']:.3f} | \"{c.get('hook_text','')[:55]}\"")

    # Series 5 review mode: stop here and hand the candidates to the
    # caller (the web backend), which renders only the ones the user
    # picks. Two-pass can't split — its renders download per-clip
    # sections from the source — so the flag is ignored there and the
    # run continues end-to-end exactly as before.
    if args.stop_after_scoring:
        if two_pass:
            print("[Pipeline] Note: --stop-after-scoring ignored in two-pass "
                  "mode — rendering all clips now.")
            # Marker for the web backend: it reads this from the state
            # file and records selection_mode_effective="auto (two-pass)".
            write_state(selection_fallback="two-pass")
        else:
            candidates_path = output_dir / "candidates.json"
            candidates_path.write_text(json.dumps(clips, indent=2), encoding="utf-8")
            write_state(step_name="Scoring complete — awaiting selection", clips=clips)
            print(f"[Pipeline] ⏸  Stopping after scoring (--stop-after-scoring): "
                  f"{len(clips)} candidates → {candidates_path}")
            return

    # ── Step 4: Render ────────────────────────────────────────────────────────
    write_state(status="running", current_step=4, step_name="Rendering 9:16 Shorts")
    broll_cache_dir = (Path(args.broll_cache_dir) if args.broll_cache_dir
                       else WORKSPACE_DIR / "web" / "backend" / "data"
                       / "broll_cache")
    if two_pass:
        # Pack C15: download + render one section per clip. Individual
        # failures skip that clip; only "nothing rendered at all" is fatal.
        ok = render_two_pass(args.url, stem, clips, transcript_json,
                             output_dir, force=args.force,
                             extra_render_args=caption_args(args),
                             broll=args.broll,
                             broll_cache_dir=broll_cache_dir)
        if not ok:
            write_state(status="failed", step_name="Rendering failed")
            print("[Pipeline][FATAL] Two-pass rendering produced no clips. Exiting.")
            sys.exit(1)
    else:
        # Series 8 Step 5: fetch/plan b-roll after scoring, before
        # rendering; the renderer only receives local paths + timings.
        plan_args = []
        if args.broll:
            with open(transcript_json, encoding="utf-8") as f:
                words = json.load(f).get("words", [])
            plan_path = output_dir / "broll_plan.json"
            status, message = prepare_broll(
                clips, words, broll_cache_dir, plan_path)
            write_broll_status(output_dir, status, message)
            plan_args = ["--broll-plan", str(plan_path)]
        ok = run_step("Render 9:16 Shorts (FFmpeg + MediaPipe)", [
            sys.executable, str(PIPELINE_DIR / "render_clips.py"),
            "--video", str(video_path),
            "--clips", str(clips_json),
            "--transcript", str(transcript_json),
            "--output-dir", str(output_dir),
            *caption_args(args),
            *plan_args,
        ])
        if not ok:
            write_state(status="failed", step_name="Rendering failed")
            sys.exit(1)

    # ── Step 5: Cleanup ───────────────────────────────────────────────────────
    write_state(status="running", current_step=5, step_name="Cleaning up")
    if not args.no_cleanup:
        run_step("Cleanup temp files", [
            sys.executable, str(PIPELINE_DIR / "cleanup.py"),
            "--temp-dir", str(TEMP_DIR),
        ])
    else:
        print("[Pipeline] Skipping cleanup (--no-cleanup)")

    write_state(status="complete", current_step=5, step_name="Complete")

    elapsed = time.time() - t_start
    clips_out = list(output_dir.glob(f"{stem}_clip*.mp4"))
    print(f"""
╔══════════════════════════════════════════════════════╗
║                  ✅ PIPELINE COMPLETE                 ║
╠══════════════════════════════════════════════════════╣
║  Source  : {str(media_path.name)[:48]}
║  Clips   : {len(clips_out)} MP4(s) in {output_dir}
║  Time    : {elapsed:.0f}s elapsed
╚══════════════════════════════════════════════════════╝
""")

if __name__ == "__main__":
    main()
