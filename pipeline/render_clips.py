#!/usr/bin/env python3
"""
render_clips.py — Smart 9:16 rendering with ASS karaoke captions + MediaPipe face tracking.
Outputs H.264 1080x1920 MP4s to ./final_clips/
"""
import argparse, json, os, re, shutil, subprocess, sys, time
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

# Energy words for caption emphasis (Pack B13). score_clips.py sits next to
# this file, so it is importable when the script runs from the pipeline dir;
# fall back to a small local set if the import ever fails.
try:
    from score_clips import ENERGY_WORDS as _CAPTION_ENERGY_WORDS
except Exception:
    _CAPTION_ENERGY_WORDS = {
        "insane", "crazy", "wild", "secret", "never", "always", "shocking",
        "wait", "actually", "best", "worst", "broken", "hack", "mistake",
    }

# ASS colours are &HAABBGGRR: yellow highlight for energy words, white base.
HIGHLIGHT_COLOUR = "&H0000FFFF&"
BASE_COLOUR = "&H00FFFFFF&"

# ─── Caption templates + brand colour (Series 2) ─────────────────────────────
# "classic" reproduces the original look exactly; the other templates change
# ONLY the ASS style fields listed here (font size, bold, border/box,
# outline, shadow, bottom margin) — plus, for "bold", upper-cased caption
# text. The highlight colour is separately parameterised (brand colour).
CAPTION_TEMPLATES = {
    "classic": {"fontsize": 54, "bold": -1, "border_style": 1, "outline": 4,
                "shadow": 2, "margin_v": 45, "uppercase": False},
    "bold":    {"fontsize": 68, "bold": -1, "border_style": 3, "outline": 2,
                "shadow": 0, "margin_v": 60, "uppercase": True},
    "minimal": {"fontsize": 40, "bold": 0, "border_style": 1, "outline": 2,
                "shadow": 1, "margin_v": 30, "uppercase": False},
}

# The classic Style line, exactly as it appears in ASS_HEADER below. The
# parameterised header is built by swapping this one line, so every other
# byte of the header (and therefore the classic render) is unchanged.
_CLASSIC_STYLE_LINE = ("Style: Default,Arial Black,54,&H00FFFFFF,&H0000FFFF,"
                       "&H00000000,&HAA000000,-1,0,0,0,100,100,0,0,1,4,2,2,15,15,45,1")


def hex_to_ass_colour(value: str):
    """'#FF5733' / 'FF5733' → ASS '&H003357FF&' (&HAABBGGRR, opaque).
    Returns None for anything that isn't a 6-digit hex colour."""
    if not value:
        return None
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", str(value).strip())
    if not m:
        return None
    rr, gg, bb = (m.group(1)[i:i + 2].upper() for i in (0, 2, 4))
    return f"&H00{bb}{gg}{rr}&"


def build_ass_header(template: str = "classic",
                     highlight_colour: str = HIGHLIGHT_COLOUR) -> str:
    """ASS_HEADER with the Style line parameterised by caption template and
    highlight (brand) colour. With the defaults it returns ASS_HEADER
    unchanged, byte for byte."""
    t = CAPTION_TEMPLATES.get(template) or CAPTION_TEMPLATES["classic"]
    style = (
        f"Style: Default,Arial Black,{t['fontsize']},&H00FFFFFF,"
        f"{highlight_colour.rstrip('&')},&H00000000,&HAA000000,{t['bold']},"
        f"0,0,0,100,100,0,0,{t['border_style']},{t['outline']},{t['shadow']},"
        f"2,15,15,{t['margin_v']},1"
    )
    return ASS_HEADER.replace(_CLASSIC_STYLE_LINE, style)

# Pack B12: normalise every clip's audio to the Shorts/Reels standard.
LOUDNORM_FILTER = "loudnorm=I=-14:TP=-1:LRA=11"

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

def _clean_caption_word(text: str) -> str:
    """Neutralise characters that would break ASS override parsing."""
    return text.replace("{", "(").replace("}", ")").replace("\\", "/")


def build_ass_captions(words: list, clip_start: float, clip_end: float,
                       template: str = "classic",
                       highlight_colour: str = HIGHLIGHT_COLOUR) -> str:
    """
    Build ASS subtitle content with karaoke word-level highlighting.

    Pack B13: words are grouped into caption lines at phrase boundaries —
    a line ends at a word carrying sentence/phrase punctuation (. ! ? , ; :)
    once it has at least 3 words, with a hard cap of 7 words per line —
    instead of fixed 7-word chunks that split mid-phrase. Energy words
    (score_clips.ENERGY_WORDS) are rendered in a highlight colour via ASS
    override tags; the \\k karaoke timing is kept intact.

    Series 2: `template` / `highlight_colour` only change the header's Style
    line (and, for the "bold" template, upper-case the caption text). The
    defaults reproduce the pre-Series-2 output byte-for-byte.
    """
    header = build_ass_header(template, highlight_colour)
    clip_words = [w for w in words if w["start"] >= clip_start - 0.1 and w["end"] <= clip_end + 0.1]
    if not clip_words:
        return header

    # Phrase-aware grouping (min 3 / max 7 words per line)
    groups = []
    current = []
    for w in clip_words:
        current.append(w)
        token = w["word"].strip()
        ends_phrase = bool(token) and token[-1] in ".!?,;:"
        if len(current) >= 7 or (ends_phrase and len(current) >= 3):
            groups.append(current)
            current = []
    if current:
        if groups and len(current) < 3:
            groups[-1].extend(current)  # avoid a 1–2 word orphan line
        else:
            groups.append(current)

    uppercase = bool((CAPTION_TEMPLATES.get(template) or {}).get("uppercase"))

    lines = []
    for group in groups:
        line_start = group[0]["start"] - clip_start
        line_end = group[-1]["end"] - clip_start

        karaoke_parts = []
        for w in group:
            dur_cs = max(1, int((w["end"] - w["start"]) * 100))
            token = _clean_caption_word(w["word"])
            if uppercase:
                token = token.upper()
            lookup = w["word"].lower().strip(".,!?;:'\"()")
            if lookup in _CAPTION_ENERGY_WORDS:
                karaoke_parts.append(
                    f"{{\\k{dur_cs}\\c{highlight_colour}}}{token}{{\\c{BASE_COLOUR}}}"
                )
            else:
                karaoke_parts.append(f"{{\\k{dur_cs}}}{token}")

        text = " ".join(karaoke_parts)
        lines.append(f"Dialogue: 0,{seconds_to_ass(max(0, line_start))},{seconds_to_ass(line_end)},Default,,0,0,0,,{text}")

    return header + "\n".join(lines) + "\n"

# ─── Face Detection (MediaPipe) ───────────────────────────────────────────────

def detect_face_crop(video_path: str, start: float, duration: float, out_w=1080, out_h=1920) -> dict:
    """
    Sample frames across the whole clip segment and find the dominant face
    region (median face centre; Pack B11). Returns crop dict {x, y, w, h} in
    original video coordinates. Returns None if no face is found, or a face
    appears in fewer than half the sampled frames (triggers blur fallback).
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

    # Pack B11: sample across the WHOLE clip (was: first 30s only), ~every
    # 2s, with the step widened on long clips to bound the sample count.
    step = 2 if duration <= 120 else max(2, int(duration // 60))
    sample_times = [start + i for i in range(0, int(duration), step)]
    if not sample_times:
        sample_times = [start]
    face_xs, face_ys = [], []
    frames_read = 0
    frames_with_face = 0

    # Full-range model (model_selection=1): tuned for faces up to ~5 m away,
    # i.e. a speaker who is small in a wide tutorial / slide shot. The
    # short-range model (0) only reliably finds large, close-up faces, so a
    # talking-head video with slides routinely fell through to the blur
    # fallback even though a real face was on screen.
    try:
        mp_face = mp.solutions.face_detection
        with mp_face.FaceDetection(model_selection=1, min_detection_confidence=0.5) as detector:
            for t in sample_times:
                cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
                ret, frame = cap.read()
                if not ret or frame is None:
                    continue
                frames_read += 1
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                results = detector.process(rgb)
                if results.detections:
                    frames_with_face += 1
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

    # A face visible in only a minority of samples is not a reliable anchor
    # for the crop — fall back to the blurred background instead.
    if frames_read and frames_with_face * 2 < frames_read:
        print(f"[Render] Face in only {frames_with_face}/{frames_read} samples — blur fallback")
        return None

    # Median centre: robust to a few outlier detections, unlike the mean.
    import statistics
    avg_cx = statistics.median(face_xs)
    avg_cy = statistics.median(face_ys)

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
        # Blur-background fill: the blurred source fills the whole 9:16
        # frame, and the foreground shows the ENTIRE source frame letterboxed
        # inside it (scaled to the 1080 width, centred vertically), with the
        # blur visible above and below. The old filter scaled the foreground
        # to the full 1920 height instead (scale=-2:1080), which made it
        # 1920 px wide on a 1080 px canvas — FFmpeg's centred overlay then
        # cropped ~420 px off the left AND the right, so slide text and the
        # speaker at the frame edges were cut out of every fallback clip.
        vf = (
            f"[0:v]split=2[bg][fg];"
            f"[bg]scale=1080:1920:force_original_aspect_ratio=increase,"
            f"crop=1080:1920,boxblur=25:5[blurred];"
            f"[fg]scale=1080:-2[scaled];"
            f"[blurred][scaled]overlay=(W-w)/2:(H-h)/2,"
            f"ass={ass_filter_path}[outv]"
        )
        cmd += ["-filter_complex", vf, "-map", "[outv]", "-map", "0:a?"]

    cmd += [
        # Pack B12: loudness-normalise the audio in BOTH render paths
        # (this tail is shared by the -vf crop path and the filter_complex
        # blur path; -af applies to whichever audio stream is mapped).
        "-af", LOUDNORM_FILTER,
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

def render_all(video_path: str, clips_json: str, transcript_json: str, output_dir: str,
               caption_template: str = "classic", brand_color: str = None):
    # Series 2: resolve the brand colour once; an invalid value is warned
    # about and ignored so a typo can never break a render.
    highlight_colour = hex_to_ass_colour(brand_color) if brand_color else None
    if brand_color and highlight_colour is None:
        print(f"[Render][WARN] Ignoring invalid --brand-color {brand_color!r} (want #RRGGBB)")
    highlight_colour = highlight_colour or HIGHLIGHT_COLOUR
    if caption_template != "classic" or highlight_colour != HIGHLIGHT_COLOUR:
        print(f"[Render] Caption template: {caption_template} · highlight: {highlight_colour}")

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
        ass_content = build_ass_captions(words, start, end,
                                         template=caption_template,
                                         highlight_colour=highlight_colour)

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
            print(f"[Render] No face detected — using blurred-background fill (full frame letterboxed)")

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
    parser.add_argument("--caption-template", default="classic",
                        choices=["classic", "bold", "minimal"],
                        help="Caption style template (default: classic — the original look)")
    parser.add_argument("--brand-color", default=None,
                        help="Highlight (brand) colour for energy words, hex like #FF5733 "
                             "(default: the classic yellow)")
    args = parser.parse_args()
    render_all(args.video, args.clips, args.transcript, args.output_dir,
               caption_template=args.caption_template, brand_color=args.brand_color)
