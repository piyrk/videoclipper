#!/usr/bin/env python3
"""
render_clips.py — Smart 9:16 rendering with ASS karaoke captions + MediaPipe face tracking.
Outputs H.264 1080x1920 MP4s to ./final_clips/
"""
import argparse, json, os, shutil, subprocess, sys, time
from pathlib import Path

# Ensure ffmpeg is discovered even if environment PATH hasn't refreshed
def ensure_ffmpeg():
    if shutil.which("ffmpeg"):
        return "ffmpeg"
    local_app_data = Path(os.environ.get("LOCALAPPDATA", ""))
    winget_pkgs = local_app_data / "Microsoft" / "WinGet" / "Packages"
    if winget_pkgs.exists():
        for p in winget_pkgs.glob("**/ffmpeg.exe"):
            if p.exists():
                os.environ["PATH"] = str(p.parent) + os.pathsep + os.environ.get("PATH", "")
                return str(p)
    return "ffmpeg"

FFMPEG_BIN = ensure_ffmpeg()

# ─── ASS Caption Generation ───────────────────────────────────────────────────

ASS_HEADER = """\
[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial Black,54,&H00FFFFFF,&H0000FFFF,&H00000000,&HAA000000,-1,0,0,0,100,100,0,0,1,4,2,2,15,15,45,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

def seconds_to_ass(t: float) -> str:
    """Convert seconds to ASS timestamp format H:MM:SS.cc"""
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = int(t % 60)
    cs = int((t % 1) * 100)
    return f"{h}:{m:02}:{s:02}.{cs:02}"

def build_ass_captions(words: list, clip_start: float, clip_end: float) -> str:
    """
    Build ASS subtitle content with karaoke word-level highlighting.
    Words in the clip are grouped into lines of ~6-8 words.
    Active word is highlighted yellow using \\k karaoke tags.
    """
    clip_words = [w for w in words if w["start"] >= clip_start - 0.1 and w["end"] <= clip_end + 0.1]
    if not clip_words:
        return ASS_HEADER

    lines = []
    group_size = 7
    for i in range(0, len(clip_words), group_size):
        group = clip_words[i:i + group_size]
        line_start = group[0]["start"] - clip_start
        line_end = group[-1]["end"] - clip_start

        karaoke_parts = []
        for w in group:
            dur_cs = max(1, int((w["end"] - w["start"]) * 100))
            karaoke_parts.append(f"{{\\k{dur_cs}}}{w['word']}")

        text = " ".join(karaoke_parts)
        lines.append(f"Dialogue: 0,{seconds_to_ass(max(0, line_start))},{seconds_to_ass(line_end)},Default,,0,0,0,,{text}")

    return ASS_HEADER + "\n".join(lines) + "\n"

# ─── Face Detection (MediaPipe) ───────────────────────────────────────────────

def detect_face_crop(video_path: str, start: float, duration: float, out_w=1080, out_h=1920) -> dict:
    """
    Sample frames from the clip segment and find the dominant face region.
    Returns crop dict: {x, y, w, h} in original video coordinates.
    Returns None if no face found (triggers blur fallback).
    """
    try:
        import cv2
        import mediapipe as mp
    except Exception as e:
        print(f"[Render][WARN] MediaPipe import issue: {e}")
        return None

    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        return None

    vid_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    vid_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    if vid_w <= 0 or vid_h <= 0:
        cap.release()
        return None

    sample_times = [start + i for i in range(0, min(int(duration), 30), 2)]
    face_xs, face_ys = [], []

    try:
        mp_face = mp.solutions.face_detection
        with mp_face.FaceDetection(model_selection=0, min_detection_confidence=0.5) as detector:
            for t in sample_times:
                cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
                ret, frame = cap.read()
                if not ret or frame is None:
                    continue
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                results = detector.process(rgb)
                if results.detections:
                    for det in results.detections:
                        bbox = det.location_data.relative_bounding_box
                        cx = (bbox.xmin + bbox.width / 2) * vid_w
                        cy = (bbox.ymin + bbox.height / 2) * vid_h
                        face_xs.append(cx)
                        face_ys.append(cy)
    except Exception as e:
        print(f"[Render][WARN] Face detection error: {e}")
    finally:
        cap.release()

    if not face_xs:
        return None

    avg_cx = sum(face_xs) / len(face_xs)
    avg_cy = sum(face_ys) / len(face_ys)

    if vid_w / vid_h > 9 / 16:
        crop_h = vid_h
        crop_w = int(vid_h * 9 / 16)
    else:
        crop_w = vid_w
        crop_h = int(vid_w * 16 / 9)

    crop_x = int(avg_cx - crop_w / 2)
    crop_y = int(avg_cy - crop_h / 2)
    crop_y = max(0, crop_y - int(crop_h * 0.1))

    crop_x = max(0, min(crop_x, vid_w - crop_w))
    crop_y = max(0, min(crop_y, vid_h - crop_h))

    return {"x": crop_x, "y": crop_y, "w": crop_w, "h": crop_h, "vid_w": vid_w, "vid_h": vid_h}

# ─── FFmpeg Rendering ─────────────────────────────────────────────────────────

def render_clip(video_path: str, ass_rel_path: str, output_path: str,
                clip_start: float, clip_duration: float,
                crop: dict = None):
    """Render a single clip to 1080x1920 MP4 with ASS captions."""

    ass_filter_path = ass_rel_path.replace("\\", "/")

    cmd = [
        FFMPEG_BIN, "-y",
        "-ss", str(clip_start),
        "-i", video_path,
        "-t", str(clip_duration),
    ]

    if crop:
        vf = (
            f"crop={crop['w']}:{crop['h']}:{crop['x']}:{crop['y']},"
            f"scale=1080:1920,"
            f"ass={ass_filter_path}"
        )
        cmd += ["-vf", vf]
    else:
        vf = (
            f"[0:v]split=2[bg][fg];"
            f"[bg]scale=1080:1920:force_original_aspect_ratio=increase,"
            f"crop=1080:1920,boxblur=25:5[blurred];"
            f"[fg]scale=-2:1080[scaled];"
            f"[blurred][scaled]overlay=(W-w)/2:(H-h)/2,"
            f"ass={ass_filter_path}[outv]"
        )
        cmd += ["-filter_complex", vf, "-map", "[outv]", "-map", "0:a?"]

    cmd += [
        "-c:v", "libx264",
        "-preset", "fast",
        "-crf", "22",
        "-c:a", "aac",
        "-b:a", "192k",
        "-movflags", "+faststart",
        "-pix_fmt", "yuv420p",
        output_path,
    ]

    print(f"[Render] Running FFmpeg for {Path(output_path).name}...")
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"[Render][ERROR] FFmpeg failed:\n{result.stderr[-1000:]}")
        return False
    print(f"[Render] ✓ Saved → {output_path}")
    return True


# ─── Main ─────────────────────────────────────────────────────────────────────

def render_all(video_path: str, clips_json: str, transcript_json: str, output_dir: str):
    t_start = time.time()
    video_path = Path(video_path)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    with open(clips_json, encoding="utf-8") as f:
        clips = json.load(f)
    with open(transcript_json, encoding="utf-8") as f:
        transcript = json.load(f)

    words = transcript["words"]
    video_stem = video_path.stem

    rendered_info = []

    for idx, clip in enumerate(clips, 1):
        start = clip["start"]
        end = clip["end"]
        duration = end - start
        score = clip.get("score", 0)
        score_str = str(int(score * 100))

        print(f"\n[Render] ── Clip {idx}/{len(clips)} | {start:.1f}s–{end:.1f}s | score={score:.3f}")

        # Build ASS captions for this clip (time-shifted to 0)
        ass_content = build_ass_captions(words, start, end)

        # Write ASS to temp_work so path is clean and relative
        temp_dir = Path("./temp_work")
        temp_dir.mkdir(parents=True, exist_ok=True)
        ass_file = temp_dir / f"_temp_clip{idx}.ass"
        with open(ass_file, "w", encoding="utf-8") as f:
            f.write(ass_content)

        # Detect face crop
        print(f"[Render] Checking for face tracking...")
        crop = detect_face_crop(str(video_path), start, duration)
        tracking_mode = "MediaPipe Face Tracked" if crop else "Blurred Background Fill (1080x1920)"
        if crop:
            print(f"[Render] Face found at x={crop['x']}, y={crop['y']} — smart crop enabled")
        else:
            print(f"[Render] No face detected — using blurred center-crop fallback")

        # Output filename
        out_name = f"{video_stem}_clip{idx:02d}_score{score_str}.mp4"
        out_path = output_dir / out_name

        if out_path.exists() and out_path.stat().st_size > 10 * 1024 * 1024:
            print(f"[Render] ✓ Clip {idx} already rendered ({round(out_path.stat().st_size/(1024*1024), 2)} MB) — skipping.")
            rendered_info.append({
                "clip_idx": idx,
                "filename": out_name,
                "size_mb": round(out_path.stat().st_size / (1024 * 1024), 2),
                "duration": round(duration, 1),
                "tracking_mode": "Existing Render",
                "score": score
            })
            continue

        ok = render_clip(str(video_path), str(ass_file).replace("\\", "/"), str(out_path), start, duration, crop)

        # Clean up temp ASS
        try:
            ass_file.unlink()
        except Exception:
            pass

        if ok and out_path.exists():
            size_mb = round(out_path.stat().st_size / (1024 * 1024), 2)
            rendered_info.append({
                "clip_idx": idx,
                "filename": out_name,
                "size_mb": size_mb,
                "duration": round(duration, 1),
                "tracking_mode": tracking_mode,
                "score": score
            })

    total_time = round(time.time() - t_start, 1)

    # Save summary manifest
    summary_path = output_dir / "render_summary.json"
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump({
            "total_time_seconds": total_time,
            "clips_count": len(rendered_info),
            "clips": rendered_info
        }, f, indent=2)

    print(f"\n[Render] Complete! {len(rendered_info)}/{len(clips)} clips rendered in {total_time}s → {output_dir}/")
    return rendered_info


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Render scored clips to 9:16 vertical Shorts")
    parser.add_argument("--video", required=True)
    parser.add_argument("--clips", required=True, help="Clips JSON from score_clips.py")
    parser.add_argument("--transcript", required=True, help="Transcript JSON from transcribe.py")
    parser.add_argument("--output-dir", default="./final_clips/")
    args = parser.parse_args()
    render_all(args.video, args.clips, args.transcript, args.output_dir)
