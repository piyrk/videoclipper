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

# ─── Keyword caption emphasis (Series 8, opt-in, default OFF) ────────────────
# When enabled, ONE word per caption page — the strongest candidate — gets
# a scale-pop plus an accent colour. Candidates, strongest first:
#   100  numbers / percentages / money amounts (any token with a digit)
#    90  curated power words (below, English + Hinglish)
#    80  ALL-CAPS words from the transcript
#    70  Capitalised words mid-sentence (not after . ! ?)
#    60  emoji-concept words (below; the emoji itself is a separate toggle)
# The accent is the job's brand colour when one is set; otherwise this
# orange, chosen to stay distinct from the classic yellow karaoke fill.
EMPHASIS_COLOUR = "&H0000A5FF&"  # orange, &HAABBGGRR
EMPHASIS_POWER_WORDS = {
    "secret", "never", "always", "free", "stop", "mistake", "truth",
    "why", "how", "first", "best", "worst", "warning",
    # Hinglish equivalents (common spelling variants included)
    "kabhi", "hamesha", "galti", "sach", "rukho", "ruko",
}
EMPHASIS_EMOJI = {
    "money": "💰", "paisa": "💰", "paise": "💰", "rupaye": "💰",
    "fire": "🔥", "aag": "🔥",
    "time": "⏰", "waqt": "⏰",
    "growth": "📈",
    "warning": "⚠️", "khatra": "⚠️",
    "love": "❤️", "pyaar": "❤️",
    "idea": "💡",
    "check": "✅", "done": "✅", "sahi": "✅",
}


def _emphasis_strength(raw_word: str, prev_raw_word, is_first: bool) -> int:
    """How strongly one transcript word deserves caption emphasis (0 = no).
    Deterministic; see the Series 8 table above."""
    token = raw_word.strip()
    lookup = token.lower().strip(".,!?;:'\"()")
    if any(ch.isdigit() for ch in token):
        return 100
    if lookup in EMPHASIS_POWER_WORDS:
        return 90
    alpha = "".join(ch for ch in token if ch.isalpha())
    if len(alpha) >= 2 and alpha.isupper():
        return 80
    if (alpha and alpha[0].isupper() and not is_first
            and not (prev_raw_word or "").strip().rstrip("\"')").endswith((".", "!", "?"))):
        return 70
    if lookup in EMPHASIS_EMOJI:
        return 60
    return 0


def _pick_emphasis_index(group: list):
    """Index of the one word in a caption page to emphasise, or None.
    Strongest candidate wins; ties go to the earliest word."""
    best_idx, best_strength = None, 0
    for i, w in enumerate(group):
        prev = group[i - 1]["word"] if i else None
        strength = _emphasis_strength(w["word"], prev, i == 0)
        if strength > best_strength:
            best_idx, best_strength = i, strength
    return best_idx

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
                       highlight_colour: str = HIGHLIGHT_COLOUR,
                       emphasis: bool = False, emoji: bool = False,
                       emphasis_colour: str = None) -> str:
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

    Series 8: `emphasis` (opt-in, default off) scale-pops + accent-colours
    the single strongest keyword per caption page (see _pick_emphasis_index);
    `emoji` additionally appends a curated emoji after concept words and is
    only meaningful with emphasis on. Both off = byte-identical output.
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

        accent = emphasis_colour or EMPHASIS_COLOUR
        emphasis_idx = _pick_emphasis_index(group) if emphasis else None
        karaoke_parts = []
        for i, w in enumerate(group):
            dur_cs = max(1, int((w["end"] - w["start"]) * 100))
            token = _clean_caption_word(w["word"])
            if uppercase:
                token = token.upper()
            lookup = w["word"].lower().strip(".,!?;:'\"()")
            if i == emphasis_idx:
                # Series 8 scale-pop, timed to when the word is spoken:
                # \t times are relative to the caption line's start, so
                # offset by the word's position inside the line. Pop to
                # 132% in 80 ms, settle back to 100% over the next 150 ms.
                offset_ms = max(0, int(round((w["start"] - group[0]["start"]) * 1000)))
                pop = (f"\\fscx100\\fscy100"
                       f"\\t({offset_ms},{offset_ms + 80},\\fscx132\\fscy132)"
                       f"\\t({offset_ms + 80},{offset_ms + 230},\\fscx100\\fscy100)")
                suffix = ""
                if emoji and lookup in EMPHASIS_EMOJI:
                    suffix = f" {EMPHASIS_EMOJI[lookup]}"
                karaoke_parts.append(
                    f"{{\\k{dur_cs}\\c{accent}{pop}}}{token}{suffix}"
                    f"{{\\c{BASE_COLOUR}\\fscx100\\fscy100}}"
                )
            elif lookup in _CAPTION_ENERGY_WORDS:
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

    # cx/cy: the median face centre (Series 8 punch-in anchor). Internal
    # only — nothing serialises this dict.
    return {"x": crop_x, "y": crop_y, "w": crop_w, "h": crop_h,
            "vid_w": vid_w, "vid_h": vid_h, "cx": avg_cx, "cy": avg_cy}

# ─── Punch-in zooms (Series 8, opt-in, default OFF) ──────────────────────────
# Face-anchored zoom keyframes alternating 1.0 ↔ PUNCH_ZOOM, triggered at
# sentence starts and after pauses >= 0.6 s (from word timestamps — the
# scorer's reaction signal is a per-clip boolean with no timestamp, so it
# cannot place a zoom; sentence/pause triggers only). Minimum hold 1.2 s
# between changes; each transition eases over 0.25 s.
#
# Filter approach (chosen over zoompan, which jitters, and over segment
# renders + concat, which re-encodes joins and complicates audio): scale
# with eval=frame driven by a generated zoom expression z(t) (a sum of
# smoothstep ramps), then a fixed-size crop whose x/y expressions are
# written in terms of z(t) so the anchor point stays put. Note crop's
# in_w/in_h are config-time constants, NOT per-frame — the offsets must be
# expressed via z(t) itself (verified on a synthetic grid render).
# Captions are burned after this, in output space, so zooms never crop them.
PUNCH_ZOOM = 1.2
PUNCH_MIN_HOLD = 1.2
PUNCH_PAUSE = 0.6
PUNCH_EASE = 0.25


def punch_in_keyframes(words: list, clip_start: float, clip_end: float,
                       zoom: float = PUNCH_ZOOM) -> list:
    """[(t_rel, zoom), ...] starting at (0, 1.0); each later entry is a
    transition start. Returns just [(0.0, 1.0)] when nothing triggers."""
    clip_words = sorted(
        (w for w in words
         if w["start"] >= clip_start - 0.1 and w["end"] <= clip_end + 0.1),
        key=lambda w: w["start"])
    duration = clip_end - clip_start
    keyframes = [(0.0, 1.0)]
    level = 1.0
    for prev, w in zip(clip_words, clip_words[1:]):
        prev_token = prev["word"].strip().rstrip("\"')")
        sentence_start = prev_token.endswith((".", "!", "?"))
        pause = (w["start"] - prev["end"]) >= PUNCH_PAUSE
        if not (sentence_start or pause):
            continue
        t = w["start"] - clip_start
        # Min hold since the last change (clip start counts), and never
        # start a zoom that would barely land before the clip ends.
        if t - keyframes[-1][0] < PUNCH_MIN_HOLD or t > duration - 0.8:
            continue
        level = zoom if level == 1.0 else 1.0
        keyframes.append((round(t, 3), level))
    return keyframes


def _zoom_expr(keyframes: list):
    """FFmpeg expression for z(t), or None when there is no transition.
    Commas are escaped for filtergraph parsing."""
    if not keyframes or len(keyframes) < 2:
        return None
    expr = "1"
    for (t, z), (_, prev_z) in zip(keyframes[1:], keyframes):
        delta = z - prev_z
        u = f"min(max((t-{t:.3f})/{PUNCH_EASE}\\,0)\\,1)"
        expr += f"{delta:+.3f}*pow({u}\\,2)*(3-2*{u})"
    return expr


def probe_video_size(video_path: str):
    """(width, height) via ffprobe, or None. Only used by punch-in in
    blur-letterbox mode, where the foreground height must be known."""
    ffprobe = "ffprobe"
    if FFMPEG_BIN != "ffmpeg":
        candidate = Path(FFMPEG_BIN).with_name(
            Path(FFMPEG_BIN).name.replace("ffmpeg", "ffprobe"))
        if candidate.exists():
            ffprobe = str(candidate)
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height", "-of", "csv=p=0",
             str(video_path)],
            capture_output=True, text=True, timeout=30)
        w, h = result.stdout.strip().split(",")[:2]
        return int(w), int(h)
    except Exception:
        return None


def _video_filter(ass_rel_path: str, crop: dict = None,
                  punch_keyframes: list = None, anchor=(0.5, 0.5),
                  video_size=None):
    """(filter_string, is_filter_complex) for one clip render.

    With no punch keyframes this returns the exact pre-Series-8 filter
    strings, byte for byte. With keyframes, a scale(eval=frame)+crop
    stage zooms around `anchor` (fractions of the frame) before the ASS
    captions are burned in output space."""
    ass_filter_path = ass_rel_path.replace("\\", "/")
    zoom = _zoom_expr(punch_keyframes)
    ax = min(0.8, max(0.2, anchor[0]))
    ay = min(0.8, max(0.2, anchor[1]))

    if crop:
        if not zoom:
            return (f"crop={crop['w']}:{crop['h']}:{crop['x']}:{crop['y']},"
                    f"scale=1080:1920,"
                    f"ass={ass_filter_path}"), False
        return (f"crop={crop['w']}:{crop['h']}:{crop['x']}:{crop['y']},"
                f"scale=w='trunc(1080*({zoom})/2)*2'"
                f":h='trunc(1920*({zoom})/2)*2':eval=frame,"
                f"crop=1080:1920:x='(1080*({zoom})-1080)*{ax:.3f}'"
                f":y='(1920*({zoom})-1920)*{ay:.3f}',"
                f"ass={ass_filter_path}"), False

    # Blur-background fill (see render_clip history): blurred source fills
    # the 9:16 frame, the whole source frame letterboxed inside it.
    fg_stage = "scale=1080:-2"
    if zoom and video_size:
        vid_w, vid_h = video_size
        fg_h = max(2, int(round(1080 * vid_h / vid_w / 2)) * 2)
        crop_h = min(fg_h, 1920)
        # Zoom the foreground around its centre, cropping back to the
        # letterbox box; the blurred backdrop stays still.
        fg_stage = (
            f"scale=w='trunc(1080*({zoom})/2)*2'"
            f":h='trunc({fg_h}*({zoom})/2)*2':eval=frame,"
            f"crop=1080:{crop_h}:x='(1080*({zoom})-1080)*0.5'"
            f":y='({fg_h}*({zoom})-{crop_h})*0.5'"
        )
    return (
        f"[0:v]split=2[bg][fg];"
        f"[bg]scale=1080:1920:force_original_aspect_ratio=increase,"
        f"crop=1080:1920,boxblur=25:5[blurred];"
        f"[fg]{fg_stage}[scaled];"
        f"[blurred][scaled]overlay=(W-w)/2:(H-h)/2,"
        f"ass={ass_filter_path}[outv]"
    ), True

# ─── FFmpeg Rendering ─────────────────────────────────────────────────────────

def render_clip(video_path: str, ass_rel_path: str, output_path: str,
                clip_start: float, clip_duration: float,
                crop: dict = None, punch_keyframes: list = None,
                anchor=(0.5, 0.5), video_size=None):
    """Render a single clip to 1080x1920 MP4 with ASS captions.
    Series 8: `punch_keyframes` (from punch_in_keyframes) adds face-anchored
    punch-in zooms; None/empty renders exactly as before."""

    cmd = [
        FFMPEG_BIN, "-y",
        "-ss", str(clip_start),
        "-i", video_path,
        "-t", str(clip_duration),
    ]

    # Blur-background fill: the blurred source fills the whole 9:16
    # frame, and the foreground shows the ENTIRE source frame letterboxed
    # inside it (scaled to the 1080 width, centred vertically), with the
    # blur visible above and below. The old filter scaled the foreground
    # to the full 1920 height instead (scale=-2:1080), which made it
    # 1920 px wide on a 1080 px canvas — FFmpeg's centred overlay then
    # cropped ~420 px off the left AND the right, so slide text and the
    # speaker at the frame edges were cut out of every fallback clip.
    vf, is_complex = _video_filter(ass_rel_path, crop, punch_keyframes,
                                   anchor, video_size)
    if is_complex:
        cmd += ["-filter_complex", vf, "-map", "[outv]", "-map", "0:a?"]
    else:
        cmd += ["-vf", vf]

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
               caption_template: str = "classic", brand_color: str = None,
               punch_in: bool = False, caption_emphasis: bool = False,
               caption_emoji: bool = False):
    # Series 2: resolve the brand colour once; an invalid value is warned
    # about and ignored so a typo can never break a render.
    highlight_colour = hex_to_ass_colour(brand_color) if brand_color else None
    if brand_color and highlight_colour is None:
        print(f"[Render][WARN] Ignoring invalid --brand-color {brand_color!r} (want #RRGGBB)")
    highlight_colour = highlight_colour or HIGHLIGHT_COLOUR
    if caption_template != "classic" or highlight_colour != HIGHLIGHT_COLOUR:
        print(f"[Render] Caption template: {caption_template} · highlight: {highlight_colour}")
    # Series 8 interactive options — all opt-in, all default off. The
    # emphasis accent is the brand colour when one was set, else the
    # built-in orange (distinct from the classic yellow karaoke fill).
    emphasis_colour = highlight_colour if brand_color else EMPHASIS_COLOUR
    if punch_in or caption_emphasis:
        print(f"[Render] Interactive: punch-in={punch_in} "
              f"caption-emphasis={caption_emphasis} emoji={caption_emoji}")
    video_size = probe_video_size(str(video_path)) if punch_in else None
    if punch_in and not video_size:
        print("[Render][WARN] Could not probe source size — punch-in will "
              "apply to face-tracked clips only")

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
                                         highlight_colour=highlight_colour,
                                         emphasis=caption_emphasis,
                                         emoji=caption_emoji,
                                         emphasis_colour=emphasis_colour)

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

        # Series 8 punch-in: keyframes from sentence/pause triggers,
        # anchored on the tracked face centre when face tracking is on
        # (frame centre in blur mode — handled inside _video_filter).
        punch_keyframes = (punch_in_keyframes(words, start, end)
                           if punch_in else None)
        anchor = (0.5, 0.5)
        if crop and crop.get("cx") is not None:
            anchor = ((crop["cx"] - crop["x"]) / crop["w"],
                      (crop["cy"] - crop["y"]) / crop["h"])
        if punch_keyframes and len(punch_keyframes) > 1:
            print(f"[Render] Punch-in zooms: {len(punch_keyframes) - 1} "
                  f"transition(s) at "
                  f"{[t for t, _ in punch_keyframes[1:]]}s")
        ok = render_clip(str(video_path), str(ass_file).replace("\\", "/"),
                         str(out_path), start, duration, crop,
                         punch_keyframes=punch_keyframes, anchor=anchor,
                         video_size=video_size)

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
    parser.add_argument("--punch-in", action="store_true",
                        help="Series 8: face-anchored punch-in zooms on sentence/"
                             "pause triggers (default: off)")
    parser.add_argument("--caption-emphasis", action="store_true",
                        help="Series 8: scale-pop + accent colour on the strongest "
                             "keyword per caption page (default: off)")
    parser.add_argument("--caption-emoji", action="store_true",
                        help="Series 8: append a curated emoji after concept words "
                             "(only with --caption-emphasis; default: off)")
    args = parser.parse_args()
    render_all(args.video, args.clips, args.transcript, args.output_dir,
               caption_template=args.caption_template, brand_color=args.brand_color,
               punch_in=args.punch_in, caption_emphasis=args.caption_emphasis,
               caption_emoji=args.caption_emoji)
