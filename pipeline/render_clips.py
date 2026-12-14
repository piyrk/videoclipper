#!/usr/bin/env python3
"""
render_clips.py — Smart 9:16 rendering with ASS karaoke captions + MediaPipe face tracking.
Outputs H.264 1080x1920 MP4s to ./final_clips/
"""
import argparse, json, os, queue, re, shutil, subprocess, sys, threading, time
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
    "time": "⏰", "waqt": "⏰", "hour": "⏰", "hours": "⏰",
    "minute": "⏰", "minutes": "⏰",
    "growth": "📈", "grow": "📈", "chart": "📈",
    "warning": "⚠️", "khatra": "⚠️",
    "love": "❤️", "pyaar": "❤️",
    "idea": "💡",
    "check": "✅", "done": "✅", "sahi": "✅",
    "learn": "📚", "study": "📚", "book": "📚", "padhai": "📚",
    "speak": "🎤", "voice": "🎤", "talk": "🎤", "bolo": "🎤",
    "brain": "🧠", "mind": "🧠", "dimaag": "🧠",
    "target": "🎯", "goal": "🎯",
    "rocket": "🚀", "launch": "🚀",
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
# margin_v 260 (Series 8 polish): the caption block's bottom sits 260 px
# above the frame bottom — clear of the bottom ~13% of the 1920 height
# where Shorts/Reels draw the title, channel row and buttons. (Before
# this, margins of 30–60 put captions right at the edge, under that UI;
# the user's first real test clip showed exactly that.)
CAPTION_TEMPLATES = {
    "classic": {"fontsize": 54, "bold": -1, "border_style": 1, "outline": 4,
                "shadow": 2, "margin_v": 260, "uppercase": False},
    "bold":    {"fontsize": 68, "bold": -1, "border_style": 3, "outline": 2,
                "shadow": 0, "margin_v": 260, "uppercase": True},
    "minimal": {"fontsize": 40, "bold": 0, "border_style": 1, "outline": 2,
                "shadow": 1, "margin_v": 260, "uppercase": False},
}

# The classic Style line, exactly as it appears in ASS_HEADER below. The
# parameterised header is built by swapping this one line, so every other
# byte of the header (and therefore the classic render) is unchanged.
_CLASSIC_STYLE_LINE = ("Style: Default,Arial Black,54,&H00FFFFFF,&H0000FFFF,"
                       "&H00000000,&HAA000000,-1,0,0,0,100,100,0,0,1,4,2,2,15,15,260,1")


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


def _relative_luminance(rgb) -> float:
    """WCAG relative luminance of an (r, g, b) 0–255 triple."""
    def _lin(c):
        c = c / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (_lin(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def pill_text_rgb(rgb) -> tuple:
    """Readable text colour on a pill of colour `rgb`: near-black ink
    (#1c2a21) or white, whichever has the higher WCAG contrast ratio.
    (Series 8 polish: a yellow brand colour made the CTA's white text
    nearly invisible on the user's first real test clip.)"""
    lum = _relative_luminance(rgb)
    ink = (0x1C, 0x2A, 0x21)
    ink_lum = _relative_luminance(ink)
    white_contrast = 1.05 / (lum + 0.05)
    ink_contrast = (lum + 0.05) / (ink_lum + 0.05)
    return ink if ink_contrast > white_contrast else (255, 255, 255)


def _ass_colour_rgb(value: str):
    """ASS '&HAABBGGRR&' → (r, g, b), or None if unparseable."""
    m = re.fullmatch(r"&H[0-9a-fA-F]{2}([0-9a-fA-F]{6})&?",
                     str(value or "").strip())
    if not m:
        return None
    bb, gg, rr = (int(m.group(1)[i:i + 2], 16) for i in (0, 2, 4))
    return (rr, gg, bb)


def _rgb_to_ass_colour(rgb) -> str:
    r, g, b = rgb
    return f"&H00{b:02X}{g:02X}{r:02X}&"


def build_ass_header(template: str = "classic",
                     highlight_colour: str = HIGHLIGHT_COLOUR,
                     overlay: bool = False,
                     cta_colour: str = "&H00577804&",
                     layout: str = "standard") -> str:
    """ASS_HEADER with the Style line parameterised by caption template and
    highlight (brand) colour. With the defaults it returns ASS_HEADER
    unchanged, byte for byte.

    Series 8 Step 3: `overlay` adds Hook/CTA styles for the hook-title
    and CTA-card events. ASS was chosen over drawtext because it composes
    with the caption file we already burn (one filter, safe escaping,
    fades/moves built in) and needs no font-file path. BorderStyle 3
    paints an opaque box whose colour is the OutlineColour in libass
    (verified empirically) and whose padding is the Outline width:
    Hook = white text on a 60%-opaque black pill in the upper safe zone
    (alignment 8, MarginV 250 — below platform chrome, far above the
    captions); CTA = text on a brand-colour pill (alignment 2,
    MarginV 520 — above the raised caption zone), with the text colour
    chosen by pill luminance (pill_text_rgb) so a light brand colour
    gets near-black text instead of unreadable white.

    Series 8 Step 5: layout="split" moves ONLY the caption margin —
    MarginV 800 puts the caption block's bottom at y=1120, just below
    the 960 seam — and the CTA style margin to match its raised
    anchor (see _overlay_events). Standard layout is unchanged."""
    t = CAPTION_TEMPLATES.get(template) or CAPTION_TEMPLATES["classic"]
    margin_v = 800 if layout == "split" else t['margin_v']
    style = (
        f"Style: Default,Arial Black,{t['fontsize']},&H00FFFFFF,"
        f"{highlight_colour.rstrip('&')},&H00000000,&HAA000000,{t['bold']},"
        f"0,0,0,100,100,0,0,{t['border_style']},{t['outline']},{t['shadow']},"
        f"2,15,15,{margin_v},1"
    )
    header = ASS_HEADER.replace(_CLASSIC_STYLE_LINE, style)
    if overlay:
        cta_text = _rgb_to_ass_colour(pill_text_rgb(
            _ass_colour_rgb(cta_colour) or (4, 120, 87))).rstrip("&")
        header = header.replace(
            "\n\n[Events]",
            "\nStyle: Hook,Arial Black,64,&H00FFFFFF,&H00FFFFFF,"
            "&H66000000,&H66000000,-1,0,0,0,100,100,0,0,3,16,0,8,60,60,250,1"
            f"\nStyle: CTA,Arial Black,56,{cta_text},{cta_text},"
            f"{cta_colour.rstrip('&')},{cta_colour.rstrip('&')},"
            "-1,0,0,0,100,100,0,0,3,18,0,2,60,60,"
            f"{1020 if layout == 'split' else 520},1"
            "\n\n[Events]")
    return header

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
Style: Default,Arial Black,54,&H00FFFFFF,&H0000FFFF,&H00000000,&HAA000000,-1,0,0,0,100,100,0,0,1,4,2,2,15,15,260,1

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


def _caption_groups(words: list, clip_start: float, clip_end: float) -> list:
    """Caption pages for a clip: phrase-aware grouping (min 3 / max 7
    words per line; see build_ass_captions). Single source of truth —
    the SFX planner reuses it so a pop lands on the same word the
    emphasis pop highlights."""
    clip_words = [w for w in words
                  if w["start"] >= clip_start - 0.1 and w["end"] <= clip_end + 0.1]
    groups, current = [], []
    for w in sorted(clip_words, key=lambda word: word["start"]):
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
    return groups


def emphasis_word_times(words: list, clip_start: float, clip_end: float) -> list:
    """Clip-relative start times of the emphasised keyword on each
    caption page (Series 8 SFX pop placement)."""
    times = []
    for group in _caption_groups(words, clip_start, clip_end):
        idx = _pick_emphasis_index(group)
        if idx is not None:
            times.append(round(group[idx]["start"] - clip_start, 3))
    return times


# ─── Hook overlay + CTA card (Series 8 Step 3, opt-in, default OFF) ─────────
HOOK_SECONDS = 2.5
CTA_SECONDS = 1.5
CTA_MAX_CHARS = 40


def _sanitise_overlay_text(text, max_chars: int) -> str:
    """One-line, ASS-safe overlay text: whitespace collapsed, override
    braces/backslashes neutralised, hard length cap."""
    cleaned = _clean_caption_word(" ".join(str(text or "").split()))
    return cleaned[:max_chars].strip()


def _wrap_overlay_text(text: str, fontsize: int, max_lines: int = 2) -> str:
    """Greedy word-wrap for the 1080-wide frame (60 px margins), joined
    with ASS \\N. Overflow beyond max_lines is ellipsised, never spilled."""
    max_chars = max(10, int(960 / (fontsize * 0.65)))
    lines, current = [], ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if len(candidate) <= max_chars or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
            if len(lines) == max_lines:
                break
    else:
        if current:
            lines.append(current)
        return "\\N".join(lines[:max_lines])
    # Ran out of lines with words left over: ellipsise the last line.
    last = lines[-1]
    if len(last) > max_chars - 1:
        last = last[:max_chars - 1].rstrip()
    lines[-1] = last + "…"
    return "\\N".join(lines)


def _overlay_events(hook_text, cta_text, duration: float,
                    layout: str = "standard") -> list:
    """ASS Dialogue lines (layer 1, above captions) for the hook overlay
    and CTA card. Empty list when neither is requested/usable.
    Split layout: the hook stays in the top zone; the CTA anchor rises
    to y=900 (bottom of the speaker half) so it stays above the
    seam-zone captions instead of covering the bottom footage."""
    events = []
    hook = _sanitise_overlay_text(hook_text, 120)
    if hook:
        fontsize = 64 if len(hook) <= 30 else (56 if len(hook) <= 44 else 50)
        wrapped = _wrap_overlay_text(hook, fontsize)
        hook_end = HOOK_SECONDS if duration >= 4.2 else max(0.8, duration * 0.6)
        shrink = f"\\fs{fontsize}" if fontsize != 64 else ""
        events.append(
            f"Dialogue: 1,{seconds_to_ass(0)},{seconds_to_ass(hook_end)},"
            f"Hook,,0,0,0,,{{\\an8\\move(540,190,540,250,0,300)"
            f"\\fad(150,400){shrink}}}{wrapped}")
    cta = _sanitise_overlay_text(cta_text, CTA_MAX_CHARS)
    if cta:
        cta_start = (max(0.0, duration - CTA_SECONDS) if duration >= 2.5
                     else duration * 0.55)
        wrapped = _wrap_overlay_text(cta, 56)
        cta_y = 900 if layout == "split" else 1400
        events.append(
            f"Dialogue: 1,{seconds_to_ass(cta_start)},"
            f"{seconds_to_ass(duration)},CTA,,0,0,0,,"
            f"{{\\an2\\move(540,{cta_y + 60},540,{cta_y},0,300)"
            f"\\fad(250,0)}}{wrapped}")
    return events


def build_ass_captions(words: list, clip_start: float, clip_end: float,
                       template: str = "classic",
                       highlight_colour: str = HIGHLIGHT_COLOUR,
                       emphasis: bool = False, emoji: bool = False,
                       emphasis_colour: str = None,
                       hook_text: str = None, cta_text: str = None,
                       cta_colour: str = "&H00577804&",
                       layout: str = "standard") -> str:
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
    `emoji` additionally appends ONE curated emoji per caption page, after
    the first concept word anywhere on the page — not only when that word
    is the emphasised one (a number outranks concept words, so "20 hours"
    emphasises 20 but still earns its clock emoji). Only meaningful with
    emphasis on. Both off = byte-identical output.

    Series 8 Step 3: `hook_text` / `cta_text` (opt-in, default None) add
    layer-1 overlay events — hook title in the upper safe zone for the
    first ~2.5 s, CTA pill above the captions for the last ~1.5 s.
    Neither set = byte-identical output.
    """
    duration = clip_end - clip_start
    overlay = _overlay_events(hook_text, cta_text, duration, layout=layout)
    header = build_ass_header(template, highlight_colour,
                              overlay=bool(overlay), cta_colour=cta_colour,
                              layout=layout)
    groups = _caption_groups(words, clip_start, clip_end)
    if not groups and not overlay:
        return header

    uppercase = bool((CAPTION_TEMPLATES.get(template) or {}).get("uppercase"))

    lines = []
    for page, group in enumerate(groups):
        line_start = group[0]["start"] - clip_start
        line_end = min(duration, group[-1]["end"] - clip_start)
        if page + 1 < len(groups):
            line_end = min(line_end, groups[page+1][0]["start"] - clip_start)
        if int(line_end*100) <= int(max(0, line_start)*100):
            continue

        accent = emphasis_colour or EMPHASIS_COLOUR
        emphasis_idx = _pick_emphasis_index(group) if emphasis else None
        emoji_idx = None
        if emphasis and emoji:
            for i, w in enumerate(group):
                if w["word"].lower().strip(".,!?;:'\"()") in EMPHASIS_EMOJI:
                    emoji_idx = i
                    break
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
                suffix = f" {EMPHASIS_EMOJI[lookup]}" if i == emoji_idx else ""
                karaoke_parts.append(
                    f"{{\\k{dur_cs}\\c{accent}{pop}}}{token}{suffix}"
                    f"{{\\c{BASE_COLOUR}\\fscx100\\fscy100}}"
                )
            elif lookup in _CAPTION_ENERGY_WORDS:
                suffix = f" {EMPHASIS_EMOJI[lookup]}" if i == emoji_idx else ""
                karaoke_parts.append(
                    f"{{\\k{dur_cs}\\c{highlight_colour}}}{token}{suffix}{{\\c{BASE_COLOUR}}}"
                )
            else:
                suffix = f" {EMPHASIS_EMOJI[lookup]}" if i == emoji_idx else ""
                karaoke_parts.append(f"{{\\k{dur_cs}}}{token}{suffix}")

        text = " ".join(karaoke_parts)
        lines.append(f"Dialogue: 0,{seconds_to_ass(max(0, line_start))},{seconds_to_ass(line_end)},Default,,0,0,0,,{text}")

    return header + "\n".join(lines + overlay) + "\n"

# ─── Face Detection (MediaPipe) ───────────────────────────────────────────────

_mediapipe_warned = False


def _warn_mediapipe_solutions_once():
    global _mediapipe_warned
    if _mediapipe_warned:
        return
    _mediapipe_warned = True
    print("[Render][WARN] mediapipe legacy solutions API unavailable "
          "(removed in newer mediapipe) — using OpenCV Haar face "
          "detection instead. For MediaPipe face tracking: "
          'pip install "mediapipe==0.10.21"')


def detect_face_crop(video_path: str, start: float, duration: float, out_w=1080, out_h=1920, auto=True, safety=None) -> dict:
    """
    Sample frames across the whole clip segment and find the dominant face
    region (median face centre; Pack B11). Returns crop dict {x, y, w, h} in
    original video coordinates. Returns None if no face is found, or a face
    appears in fewer than half the sampled frames (triggers blur fallback).
    """
    try:
        import cv2
    except Exception as e:
        print(f"[Render][WARN] OpenCV import issue: {e} — no face "
              f"detection, centre/blur fallback")
        return None
    # Legacy mp.solutions was removed from newer mediapipe releases
    # (user's laptop, 2026-12-11: "module 'mediapipe' has no attribute
    # 'solutions'"). Try both import paths; if neither exists, fall
    # back to OpenCV Haar below instead of silently losing face
    # tracking. Pin for the legacy API: mediapipe==0.10.21.
    mp_face = None
    try:
        import mediapipe as mp
        mp_face = getattr(getattr(mp, "solutions", None),
                          "face_detection", None)
        if mp_face is None:
            from mediapipe.python.solutions import face_detection as mp_face
    except Exception:
        mp_face = None
    if mp_face is None:
        _warn_mediapipe_solutions_once()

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
    face_xs, face_ys, boxes = [], [], []

    def record(x, y, w, h, frame):
        # Preserve headroom and check the whole sampled movement envelope.
        if safety is not None:
            safety["faces"] = True
        boxes.append((max(0, x-.75*w), max(0, y-.9*h),
                      min(vid_w, x+.75*w), min(vid_h, y+.7*h)))
        if auto and vid_w > vid_h:
            if w < .14*vid_w or abs(x/vid_w-.5) > .31:
                return True
            # Repeated small glyph components outside the speaker region.
            gray = cv2.cvtColor(cv2.resize(frame, (640, 360)), cv2.COLOR_BGR2GRAY)
            edges = cv2.Canny(gray, 80, 180)
            edges[:, max(0,int((x-w)*640/vid_w)):int((x+w)*640/vid_w)] = 0
            stats = cv2.connectedComponentsWithStats(edges)[2]
            return sum(2 <= a <= 28 and 5 <= b <= 32 for _,_,a,b,_ in stats) >= 18
        return False
    frames_read = 0
    frames_with_face = 0

    # Full-range model (model_selection=1): tuned for faces up to ~5 m away,
    # i.e. a speaker who is small in a wide tutorial / slide shot. The
    # short-range model (0) only reliably finds large, close-up faces, so a
    # talking-head video with slides routinely fell through to the blur
    # fallback even though a real face was on screen.
    try:
        if mp_face is not None:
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
                            if record(cx, cy, bbox.width*vid_w, bbox.height*vid_h, frame):
                                return None
                            face_xs.append(cx)
                            face_ys.append(cy)
        else:
            # Haar cascade fallback (ships with opencv-python): less
            # accurate than MediaPipe, far better than centre crop.
            cascade = cv2.CascadeClassifier(
                cv2.data.haarcascades
                + "haarcascade_frontalface_default.xml")
            if cascade.empty():
                print("[Render][WARN] Haar cascade unavailable — "
                      "centre/blur fallback")
            else:
                for t in sample_times:
                    cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
                    ret, frame = cap.read()
                    if not ret or frame is None:
                        continue
                    frames_read += 1
                    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                    faces = cascade.detectMultiScale(gray, 1.1, 5)
                    if len(faces):
                        frames_with_face += 1
                        for x, y, fw, fh in faces:
                            if record(x+fw/2, y+fh/2, fw, fh, frame):
                                return None
                            face_xs.append(x + fw / 2)
                            face_ys.append(y + fh / 2)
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

    # Crop aspect follows the requested output box: 1080x1920 for the
    # standard layout, 1080x960 for the split-screen speaker half.
    if vid_w / vid_h > out_w / out_h:
        crop_h = vid_h
        crop_w = int(vid_h * out_w / out_h)
    else:
        crop_w = vid_w
        crop_h = int(vid_w * out_h / out_w)

    crop_x = int(avg_cx - crop_w / 2)
    crop_y = int(avg_cy - crop_h / 2)
    crop_y = max(0, crop_y - int(crop_h * 0.1))

    crop_x = max(0, min(crop_x, vid_w - crop_w))
    crop_y = max(0, min(crop_y, vid_h - crop_h))

    for left, top, right, bottom in boxes:
        if (left < crop_x or top < crop_y or right > crop_x+crop_w
                or bottom > crop_y+crop_h):
            return None

    # cx/cy: the median face centre (Series 8 punch-in anchor). Internal
    # only — nothing serialises this dict.
    return {"x": crop_x, "y": crop_y, "w": crop_w, "h": crop_h,
            "vid_w": vid_w, "vid_h": vid_h, "cx": avg_cx, "cy": avg_cy}

# ─── Punch-in zooms (Series 8, opt-in, default OFF) ──────────────────────────
# Face-anchored zoom keyframes alternating 1.0 ↔ PUNCH_ZOOM, triggered at
# sentence starts and after pauses >= 0.6 s (from word timestamps — the
# scorer's reaction signal is a per-clip boolean with no timestamp, so it
# cannot place a zoom; sentence/pause triggers only). Series 8 polish
# (user asked for a smoother zoom after his first real test clip):
# gentler depth (1.15), longer minimum hold (1.6 s) so it breathes
# instead of pumping, and each transition eases over 0.5 s with a
# smootherstep curve — a slow pro-editor push, not a punch.
#
# Filter approach (chosen over zoompan, which jitters, and over segment
# renders + concat, which re-encodes joins and complicates audio): scale
# with eval=frame driven by a generated zoom expression z(t) (a sum of
# smootherstep ramps), then a fixed-size crop whose x/y expressions are
# written in terms of z(t) so the anchor point stays put. Note crop's
# in_w/in_h are config-time constants, NOT per-frame — the offsets must be
# expressed via z(t) itself (verified on a synthetic grid render).
# Captions are burned after this, in output space, so zooms never crop them.
PUNCH_ZOOM = 1.15
PUNCH_MIN_HOLD = 1.6
PUNCH_PAUSE = 0.6
PUNCH_EASE = 0.5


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
        # smootherstep: u^3 * (u * (6u - 15) + 10) — zero 1st AND 2nd
        # derivative at both ends, so the push starts/stops imperceptibly.
        expr += f"{delta:+.3f}*pow({u}\\,3)*({u}*(6*{u}-15)+10)"
    return expr


def probe_video_codec(video_path: str):
    """Video codec name (e.g. "h264", "av1") via ffprobe, or None."""
    ffprobe = "ffprobe"
    if FFMPEG_BIN != "ffmpeg":
        candidate = Path(FFMPEG_BIN).with_name(
            Path(FFMPEG_BIN).name.replace("ffmpeg", "ffprobe"))
        if candidate.exists():
            ffprobe = str(candidate)
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name", "-of", "csv=p=0",
             str(video_path)],
            capture_output=True, text=True, timeout=30)
        return result.stdout.strip().splitlines()[0] or None
    except Exception:
        return None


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


# ─── SFX layer (Series 8 Step 2, opt-in, default OFF) ───────────────────────
# Sounds are synthesized by make_sfx.py into pipeline/sfx/ (pure Python,
# deterministic, no third-party audio). Placement is deterministic and
# reuses the exact computations that drive the visuals, so sound and
# picture always agree:
#   riser   at clip start (the hook moment) — always, when sfx is on
#   whoosh  at each punch-in zoom transition (only with punch_in on;
#           starts 0.1 s early so the sweep peaks as the zoom lands)
#   pop     at each emphasised keyword's spoken time (only with
#           caption_emphasis on)
#   ding    at the CTA card entrance (only with cta_card on)
# With neither punch-in nor emphasis, sfx is just riser (+ ding with
# CTA). Caps keep it seasoning, never spam: <= 12 events per clip,
# >= 0.35 s apart; when candidates collide the priority order is
# riser > ding > whoosh > pop.
SFX_DIR = Path(__file__).resolve().parent / "sfx"
SFX_GAIN = 0.126  # -18 dB under the loudness-normalised speech
SFX_MAX_EVENTS = 12
SFX_MIN_SPACING = 0.35


def plan_sfx_events(words: list, clip_start: float, clip_end: float,
                    punch_keyframes: list = None,
                    emphasis: bool = False, cta: bool = False) -> list:
    """[(sound_name, t_rel), ...] sorted by time. See the table above."""
    duration = clip_end - clip_start
    candidates = [(0, "riser", 0.0)]
    if cta:
        candidates.append((1, "ding",
                           round(max(0.0, duration - CTA_SECONDS)
                                 if duration >= 2.5 else duration * 0.55, 3)))
    for t, _z in (punch_keyframes or [])[1:]:
        candidates.append((2, "whoosh", round(max(0.0, t - 0.1), 3)))
    if emphasis:
        for t in emphasis_word_times(words, clip_start, clip_end):
            candidates.append((3, "pop", t))
    accepted = []
    for _priority, name, t in sorted(candidates):
        if len(accepted) >= SFX_MAX_EVENTS:
            break
        if all(abs(t - kept_t) >= SFX_MIN_SPACING
               for _n, kept_t in accepted):
            accepted.append((name, t))
    return sorted(accepted, key=lambda e: e[1])


def probe_has_audio(video_path: str) -> bool:
    """True when the source has an audio stream (SFX mixing needs one
    to mix under; without it the renderer skips SFX with a warning)."""
    ffprobe = "ffprobe"
    if FFMPEG_BIN != "ffmpeg":
        candidate = Path(FFMPEG_BIN).with_name(
            Path(FFMPEG_BIN).name.replace("ffmpeg", "ffprobe"))
        if candidate.exists():
            ffprobe = str(candidate)
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "a",
             "-show_entries", "stream=index", "-of", "csv=p=0",
             str(video_path)],
            capture_output=True, text=True, timeout=30)
        return bool(result.stdout.strip())
    except Exception:
        return False


# ─── B-roll overlays + split-screen (Series 8 Step 5, opt-in) ───────────────
# The renderer receives a PLAN (local file paths + clip-relative
# timings) prepared before the render by pipeline/broll.py — it never
# touches the network itself.
#
# Standard layout + b-roll: a window overlay in the upper area —
# content 994x559 (92% of the 1080 width, 16:9) at x=43, y=460 when
# the hook overlay is on (below the hook pill zone, which ends
# ~y=430) or y=300 when it is off; a 4 px brand-colour border via
# pad; fade in/out 0.3 s; a slight Ken Burns zoom (1.03→1.10) across
# the ~2.5 s moment. Captions (bottom zone), CTA (y=1400) and the
# progress bar (top edge) are never covered. B-roll is muted —
# speaker audio continues.
#
# Split layout: speaker top half 1080x960 (face-tracked crop, else
# centre crop; punch-in zooms this half only), bottom half 1080x960
# cycling the fetched b-roll clips (equal segments, looped inputs),
# or a blurred zoomed source when no footage is available. In split
# layout the b-roll fills the bottom half INSTEAD of window overlays.
# Captions sit just below the seam (ASS MarginV 800), CTA anchor
# y=900, hook pill stays in the top zone, progress bar top edge.
BROLL_W, BROLL_H = 994, 559
BROLL_X = 43
BROLL_Y_HOOK, BROLL_Y_PLAIN = 460, 300


def zoom_crop_rect(w: int, h: int, z: float, ax: float, ay: float):
    """(scaled_w, scaled_h, crop_x, crop_y) for one punch-in frame.

    Python mirror of _zoom_stage's expressions, kept so the crop maths
    can be unit-tested at anchor/zoom extremes. Offsets are clamped
    even and in-bounds for every z in [1, PUNCH_ZOOM]: the scaled
    size is trunc(w*z/2)*2 (up to 2 px under w*z), so an unclamped
    (w*z-w)*ax offset can point the crop window past the scaled
    frame's edge near z=1 / extreme anchors — some FFmpeg builds
    stall instead of erroring on that (2026-12-11 stall #2, freeze
    clustered at the first punch transition)."""
    import math
    ax = min(0.8, max(0.2, ax))
    ay = min(0.8, max(0.2, ay))
    scaled_w = int(w * z // 2) * 2
    scaled_h = int(h * z // 2) * 2
    max_x = max(0, scaled_w - w)
    max_y = max(0, scaled_h - h)
    x = int(math.trunc((w * z - w) * ax / 2) * 2)
    y = int(math.trunc((h * z - h) * ay / 2) * 2)
    return scaled_w, scaled_h, min(max(x, 0), max_x), min(max(y, 0), max_y)


def _windows_zoom(w, h, zoom, ax, ay):
    expr = re.sub(r"\bt\b", "(on/30)", zoom)
    return (f"fps=30,scale={w}:{h},zoompan=z='{expr}':"
            f"x='(iw-iw/zoom)*{ax}':y='(ih-ih/zoom)*{ay}':"
            f"d=1:s={w}x{h}:fps=30,setsar=1")


def _zoom_stage(w: int, h: int, zoom: str, ax: float, ay: float) -> str:
    """scale(eval=frame)+crop zoom stage for a w×h box (see punch-in
    notes above _video_filter). Crop offsets are even and clamped
    in-bounds in-expression (see zoom_crop_rect); commas inside
    min()/max() are escaped for filtergraph parsing."""
    ax = min(0.8, max(0.2, ax))
    ay = min(0.8, max(0.2, ay))
    return (f"scale=w='trunc({w}*({zoom})/2)*2'"
            f":h='trunc({h}*({zoom})/2)*2':eval=frame,"
            f"crop={w}:{h}"
            f":x='min(max(trunc(({w}*({zoom})-{w})*{ax:.3f}/2)*2\\,0)"
            f"\\,trunc({w}*({zoom})/2)*2-{w})'"
            f":y='min(max(trunc(({h}*({zoom})-{h})*{ay:.3f}/2)*2\\,0)"
            f"\\,trunc({h}*({zoom})/2)*2-{h})'")


def _general_video_filter(ass_rel_path, crop, punch_keyframes, anchor,
                          video_size, progress, bar_input,
                          layout, broll_events, split_inputs,
                          duration, brand_hex, hook_overlay):
    """Filter_complex graph for split layout and/or b-roll overlays.
    Always ends in [outv]; captions are burned into the base before
    b-roll windows / progress bar are overlaid (their zones never
    overlap the caption zone)."""
    ass_filter_path = ass_rel_path.replace(chr(92), "/")
    if len(ass_filter_path) > 1 and ass_filter_path[1] == ":":
        ass_filter_path = "'" + ass_filter_path.replace(":", chr(92) + ":") + "'"
    zoom = _zoom_expr(punch_keyframes)
    ax = min(0.8, max(0.2, anchor[0]))
    ay = min(0.8, max(0.2, anchor[1]))
    parts = []

    if layout == "split":
        # Speaker half (1080x960).
        if crop:
            speaker = (f"crop={crop['w']}:{crop['h']}:"
                       f"{crop['x']}:{crop['y']},scale=1080:960")
        else:
            speaker = ("scale=1080:960:force_original_aspect_ratio=decrease,"
                       "pad=1080:960:(ow-iw)/2:(oh-ih)/2")
        if zoom:
            speaker += "," + _zoom_stage(1080, 960, zoom, ax, ay)
        speaker += ",setpts=PTS-STARTPTS,fps=30,setsar=1,format=yuv420p"
        if split_inputs:
            parts.append(f"[0:v]{speaker}[top]")
            seg = (duration or 4.0 * len(split_inputs)) / len(split_inputs)
            labels = []
            for i, idx in enumerate(split_inputs):
                # Inputs are -stream_loop -1 (render_clip), so a short
                # stock clip loops to fill its segment.
                parts.append(
                    f"[{idx}:v]trim=duration={seg + 0.1:.3f},"
                    f"setpts=PTS-STARTPTS,fps=30,"
                    f"scale=1080:960:force_original_aspect_ratio=increase,"
                    f"crop=1080:960,setsar=1,format=yuv420p[seg{i}]")
                labels.append(f"[seg{i}]")
            if len(labels) == 1:
                parts.append(f"{labels[0]}null[bottom]")
            else:
                parts.append(
                    f"{''.join(labels)}concat=n={len(labels)}:v=1:a=0[bottom]")
        else:
            # Blur fallback: blurred, darkened zoom of the source.
            parts.append("[0:v]split=2[sp][bt]")
            parts.append(f"[sp]{speaker}[top]")
            parts.append(
                "[bt]scale=1080:960:force_original_aspect_ratio=increase,"
                "crop=1080:960,boxblur=25:5,eq=brightness=-0.08,"
                "setpts=PTS-STARTPTS,fps=30,setsar=1,format=yuv420p[bottom]")
        # shortest=1: vstack must never wait forever on a branch that
        # stopped producing frames (2026-12-11 stall hardening).
        parts.append(
            f"[top][bottom]vstack=inputs=2:shortest=1,"
            f"ass={ass_filter_path}[base]")
    else:
        # Standard base (same framing as _video_filter's paths),
        # retargeted to [base] so b-roll windows can overlay it.
        if crop:
            chain = (f"crop={crop['w']}:{crop['h']}:"
                     f"{crop['x']}:{crop['y']},scale=1080:1920")
            if zoom:
                chain += "," + _zoom_stage(1080, 1920, zoom, ax, ay)
            parts.append(f"[0:v]{chain},ass={ass_filter_path}[base]")
        else:
            fg_stage = "scale=1080:-2"
            if zoom and video_size:
                vid_w, vid_h = video_size
                fg_h = max(2, int(round(1080 * vid_h / vid_w / 2)) * 2)
                crop_h = min(fg_h, 1920)
                fg_stage = (
                    f"scale=w='trunc(1080*({zoom})/2)*2'"
                    f":h='trunc({fg_h}*({zoom})/2)*2':eval=frame,"
                    f"crop=1080:{crop_h}"
                    f":x='min(max(trunc((1080*({zoom})-1080)*0.5/2)*2\\,0)"
                    f"\\,trunc(1080*({zoom})/2)*2-1080)'"
                    f":y='min(max(trunc(({fg_h}*({zoom})-{crop_h})*0.5/2)*2\\,0)"
                    f"\\,trunc({fg_h}*({zoom})/2)*2-{crop_h})'")
                if os.name == "nt":
                    fg_stage = _windows_zoom(1080, fg_h, zoom, 0.5, 0.5) + f",crop=1080:{crop_h}"
            parts.append("[0:v]split=2[bg][fg]")
            parts.append(
                "[bg]scale=1080:1920:force_original_aspect_ratio=increase,"
                "crop=1080:1920,boxblur=25:5[blurred]")
            parts.append(f"[fg]{fg_stage}[scaled]")
            parts.append(
                f"[blurred][scaled]overlay=(W-w)/2:(H-h)/2,"
                f"ass={ass_filter_path}[base]")

    current = "base"
    if layout != "split":
        y = BROLL_Y_HOOK if hook_overlay else BROLL_Y_PLAIN
        for i, ev in enumerate(broll_events or []):
            start, dur = float(ev["start"]), float(ev["duration"])
            u = (f"min(max((t-{start:.3f})/{dur:.3f}\\,0)\\,1)")
            parts.append(
                f"[{ev['input_idx']}:v]trim=duration={dur:.3f},"
                f"setpts=PTS-STARTPTS+{start:.3f}/TB,fps=30,"
                f"scale={BROLL_W}:{BROLL_H}:"
                f"force_original_aspect_ratio=increase,"
                f"crop={BROLL_W}:{BROLL_H},"
                # Ken Burns: slow 1.03 -> 1.10 push across the moment.
                f"scale=w='trunc({BROLL_W}*(1.03+0.07*{u})/2)*2'"
                f":h='trunc({BROLL_H}*(1.03+0.07*{u})/2)*2':eval=frame,"
                f"crop={BROLL_W}:{BROLL_H},"
                f"pad={BROLL_W + 8}:{BROLL_H + 8}:4:4:color=0x{brand_hex},"
                f"format=yuva420p,"
                f"fade=t=in:st={start:.3f}:d=0.3:alpha=1,"
                f"fade=t=out:st={start + max(0.0, dur - 0.3):.3f}"
                f":d=0.3:alpha=1[broll{i}]")
            nxt = f"withbroll{i}"
            parts.append(
                f"[{current}][broll{i}]overlay={BROLL_X - 4}:{y - 4}"
                f":enable='between(t,{start:.3f},{start + dur:.3f})'"
                f":eof_action=pass[{nxt}]")
            current = nxt

    if progress:
        colour, prog_duration = progress
        parts.append(
            f"[{bar_input}:v]scale=w='max(2,trunc(1080*"
            f"min(t/{prog_duration:.3f}\\,1)))':h=8:eval=frame[pbar]")
        parts.append(f"[{current}][pbar]overlay=0:0[outv]")
    else:
        parts.append(f"[{current}]null[outv]")
    return ";".join(parts), True


def _video_filter(ass_rel_path: str, crop: dict = None,
                  punch_keyframes: list = None, anchor=(0.5, 0.5),
                  video_size=None, progress=None, bar_input: int = 1,
                  layout: str = "standard", broll_events: list = None,
                  split_inputs: list = None, duration: float = None,
                  brand_hex: str = "047857", hook_overlay: bool = False):
    """(filter_string, is_filter_complex) for one clip render.

    With no punch keyframes and no progress bar this returns the exact
    pre-Series-8 filter strings, byte for byte. With keyframes, a
    scale(eval=frame)+crop stage zooms around `anchor` (fractions of
    the frame) before the ASS captions are burned in output space.

    Series 8 Step 3 progress bar: `progress` is (colour_hex_rrggbb,
    duration); the bar is a lavfi colour strip (input `bar_input`,
    added by render_clip) scaled per-frame and overlaid at the top
    edge. drawbox was rejected empirically: its `t` is NOT time, so
    w='1080*t/DUR' renders full-width from frame one.

    Series 8 Step 5: split layout and/or b-roll window overlays go
    through _general_video_filter; standard layout with no b-roll
    keeps the exact strings below."""
    if layout == "split" or broll_events:
        return _general_video_filter(
            ass_rel_path, crop, punch_keyframes, anchor, video_size,
            progress, bar_input, layout, broll_events, split_inputs,
            duration, brand_hex, hook_overlay)
    if progress:
        colour, duration = progress
        bar = (f"[{bar_input}:v]scale=w='max(2,trunc(1080*"
               f"min(t/{duration:.3f}\\,1)))':h=8:eval=frame[pbar]")
        base, _ = _video_filter(ass_rel_path, crop, punch_keyframes,
                                anchor, video_size)
        if base.startswith("[0:v]"):
            # Blur path: retarget its [outv] to [base], overlay the bar.
            return (base.replace("[outv]", "[base]") + f";{bar};"
                    f"[base][pbar]overlay=0:0[outv]"), True
        return (f"[0:v]{base}[base];{bar};"
                f"[base][pbar]overlay=0:0[outv]"), True
    ass_filter_path = ass_rel_path.replace(chr(92), "/")
    if len(ass_filter_path) > 1 and ass_filter_path[1] == ":":
        ass_filter_path = "'" + ass_filter_path.replace(":", chr(92) + ":") + "'"
    zoom = _zoom_expr(punch_keyframes)
    ax = min(0.8, max(0.2, anchor[0]))
    ay = min(0.8, max(0.2, anchor[1]))

    if crop:
        if not zoom:
            return (f"crop={crop['w']}:{crop['h']}:{crop['x']}:{crop['y']},"
                    f"scale=1080:1920,"
                    f"ass={ass_filter_path}"), False
        if os.name == "nt":
            # Fixed-size zoom avoids reconfiguring the Windows scale filter
            # at every transition. One output per 30 fps input frame.
            return (f"crop={crop['w']}:{crop['h']}:{crop['x']}:{crop['y']},"
                    f"{_windows_zoom(1080, 1920, zoom, ax, ay)},ass={ass_filter_path}"), False
        # Single scale straight from the face crop to the zoomed size
        # (guarded offsets as in _zoom_stage).
        return (f"crop={crop['w']}:{crop['h']}:{crop['x']}:{crop['y']},"
                f"scale=w='trunc(1080*({zoom})/2)*2'"
                f":h='trunc(1920*({zoom})/2)*2':eval=frame,"
                f"crop=1080:1920"
                f":x='min(max(trunc((1080*({zoom})-1080)*{ax:.3f}/2)*2\\,0)"
                f"\\,trunc(1080*({zoom})/2)*2-1080)'"
                f":y='min(max(trunc((1920*({zoom})-1920)*{ay:.3f}/2)*2\\,0)"
                f"\\,trunc(1920*({zoom})/2)*2-1920)',"
                f"setsar=1,ass={ass_filter_path}"), False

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
            f"crop=1080:{crop_h}"
            f":x='min(max(trunc((1080*({zoom})-1080)*0.5/2)*2\\,0)"
            f"\\,trunc(1080*({zoom})/2)*2-1080)'"
            f":y='min(max(trunc(({fg_h}*({zoom})-{crop_h})*0.5/2)*2\\,0)"
            f"\\,trunc({fg_h}*({zoom})/2)*2-{crop_h})'"
        )
        if os.name == "nt":
            fg_stage = _windows_zoom(1080, fg_h, zoom, 0.5, 0.5) + f",crop=1080:{crop_h}"
    return (
        f"[0:v]split=2[bg][fg];"
        f"[bg]scale=1080:1920:force_original_aspect_ratio=increase,"
        f"crop=1080:1920,boxblur=25:5[blurred];"
        f"[fg]{fg_stage}[scaled];"
        f"[blurred][scaled]overlay=(W-w)/2:(H-h)/2,"
        f"ass={ass_filter_path}[outv]"
    ), True

# ─── Clip-end trailing trim (Series 8 polish) ───────────────────────────────
# The user's first real test clip ran ~8 s into the TEDx credits with a
# stuck misheard caption over applause. When the scored end extends well
# beyond the last spoken word, that tail is silence/applause/credits —
# cap the render at last-word-end + a short tail. Speech is never cut:
# the cap only fires when the gap itself is > 1.5 s.
TRAILING_GAP = 1.5
TRAILING_TAIL = 0.5


def effective_clip_end(words: list, clip_start: float, clip_end: float) -> float:
    """Render end for a scored clip: clip_end unchanged unless it extends
    > TRAILING_GAP beyond the last in-clip word's end, in which case
    last-word-end + TRAILING_TAIL. No in-clip words → unchanged."""
    ends = [w["end"] for w in words
            if w["start"] >= clip_start - 0.1 and w["end"] <= clip_end + 0.1]
    if not ends:
        return clip_end
    last_end = max(ends)
    if clip_end - last_end > TRAILING_GAP:
        return min(clip_end, last_end + TRAILING_TAIL)
    return clip_end


# ─── FFmpeg watchdog ─────────────────────────────────────────────────────────
# 2026-12-11 incident: on the user's Windows laptop every selected
# candidate's FFmpeg stalled mid-encode (frame=299 / time=11.64s frozen
# while elapsed kept climbing) and then exited nonzero ~60 s in, with
# only progress lines in stderr — no error message at all. The same
# graph renders fine in the sandbox (H.264 and AV1 sources), so the
# culprit is machine/source-specific and unprovable from here. What the
# renderer CAN do: notice a stall quickly instead of burning minutes
# per candidate, say exactly where it stalled, and let render_all's
# retry ladder try a simpler graph.
def _ffmpeg_stall_seconds() -> float:
    try:
        return max(5.0, float(os.environ.get(
            "CLIPPER_FFMPEG_STALL_SECONDS", "75")))
    except ValueError:
        return 75.0


def _run_ffmpeg(cmd: list, clip_duration: float,
                stall_after: float = None):
    """Run FFmpeg with a stall watchdog.

    Returns (returncode, output_text, stall_message_or_None).
    A stall = the encoded frame count not advancing for
    CLIPPER_FFMPEG_STALL_SECONDS (default 75 s; a healthy render on a
    slow laptop still advances frames continuously, just slowly).
    An absolute cap (clip_duration*25 + 300 s, min 900 s) bounds the
    pathological cases the frame counter can't see."""
    if stall_after is None:
        stall_after = _ffmpeg_stall_seconds()
    absolute_cap = max(900.0, clip_duration * 25 + 300)
    try:
        absolute_cap = float(os.environ.get(
            "CLIPPER_FFMPEG_TIMEOUT_SECONDS", absolute_cap))
    except ValueError:
        pass
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1)
    lines: "queue.Queue" = queue.Queue()

    def _reader():
        try:
            for line in proc.stdout:
                lines.put(line)
        except Exception:
            pass
        finally:
            lines.put(None)

    threading.Thread(target=_reader, daemon=True).start()
    output_parts = []
    output_chars = 0
    last_frame = -1
    started = last_progress = time.time()
    stall_message = None
    while True:
        try:
            line = lines.get(timeout=1.0)
        except queue.Empty:
            line = ""
        if line is None:
            break
        if line:
            output_parts.append(line)
            output_chars += len(line)
            if output_chars > 400_000:  # keep the tail; progress is chatty
                joined = "".join(output_parts)[-200_000:]
                output_parts = [joined]
                output_chars = len(joined)
            m = re.search(r"frame=\s*(\d+)", line)
            if m and int(m.group(1)) > last_frame:
                last_frame = int(m.group(1))
                last_progress = time.time()
        now = time.time()
        if now - last_progress > stall_after and now - started > stall_after:
            stall_message = (
                f"FFmpeg stalled: no new frame for {stall_after:.0f}s "
                f"(stuck at frame {max(last_frame, 0)}); killed it")
            proc.kill()
            break
        if now - started > absolute_cap:
            stall_message = (
                f"FFmpeg exceeded the {absolute_cap:.0f}s render cap "
                f"(at frame {max(last_frame, 0)}); killed it")
            proc.kill()
            break
    try:
        returncode = proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        returncode = proc.wait()
    # Drain whatever the reader collected after the kill/EOF.
    while True:
        try:
            line = lines.get_nowait()
        except queue.Empty:
            break
        if line:
            output_parts.append(line)
    return returncode, "".join(output_parts), stall_message


# Source codecs that get a pre-transcode to an H.264 intermediate
# before the main render. Downloads made before the H.264-preference
# fix can be AV1-in-MP4; some Windows FFmpeg builds hang/crash
# decoding AV1/VP9 inside a complex filtergraph while handling a
# plain transcode fine. Only these codecs pay the extra pass.
TRANSCODE_CODECS = {"av1", "vp9"}


def _ffprobe_bin() -> str:
    if FFMPEG_BIN != "ffmpeg":
        candidate = Path(FFMPEG_BIN).with_name(
            Path(FFMPEG_BIN).name.replace("ffmpeg", "ffprobe"))
        if candidate.exists():
            return str(candidate)
    return "ffprobe"


def probe_stream_info(path: str) -> dict:
    """ffprobe stream/format info as a dict ({} on any failure)."""
    try:
        result = subprocess.run(
            [_ffprobe_bin(), "-v", "error", "-show_entries",
             "stream=codec_type,codec_name,duration,avg_frame_rate,"
             "r_frame_rate,nb_frames:format=duration",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=60)
        return json.loads(result.stdout or "{}")
    except Exception:
        return {}


def _stream_duration(info: dict, codec_type: str):
    for stream in info.get("streams") or []:
        if stream.get("codec_type") == codec_type:
            try:
                return float(stream["duration"])
            except (KeyError, TypeError, ValueError):
                return None
    return None


def probe_video_pts_stats(path: str):
    """(packet_count, last_pts, max_pts_gap) for the video stream, or
    None. A big pts gap = the decoder dropped a chunk of frames and
    preserved timestamps (corrupt AV1 segment): the file's duration
    still looks right, but complex filtergraphs stall at the gap
    while audio keeps encoding — the 2026-12-11 live failure, where
    every retry froze at output ~12 s. Container/video duration
    alone cannot see this; packet pts can."""
    try:
        result = subprocess.run(
            [_ffprobe_bin(), "-v", "error", "-select_streams", "v:0",
             "-show_entries", "packet=pts_time", "-of", "csv=p=0",
             str(path)],
            capture_output=True, text=True, timeout=120)
        pts = sorted(float(line) for line in result.stdout.splitlines()
                     if line.strip() and line.strip() != "N/A")
    except Exception:
        return None
    if not pts:
        return None
    max_gap = max((b - a for a, b in zip(pts, pts[1:])), default=0.0)
    return len(pts), pts[-1], max_gap


def decode_validate(path: str, expected_duration: float, fps: float):
    """(ok, frames, decoded_seconds, reason): fully decode the video
    stream to null and check it actually yields the expected frames.

    Packet-pts validation cannot see a stream whose packets are all
    present but whose frames hang/crash a decoder mid-stream
    (2026-12-11 stall #2: intermediate validated ok on pts, every
    render graph then froze ~4.5 s in). A plain decode is the
    cheapest graph that proves the frames themselves are sound.
    Watchdog-guarded (20 s stall) so validation itself can't hang."""
    # Default verbosity so frame=/time= progress lines are available.
    cmd = [FFMPEG_BIN, "-hide_banner", "-err_detect", "ignore_err",
           "-fflags", "+discardcorrupt", "-i", str(path),
           "-map", "0:v:0", "-f", "null", "-"]
    returncode, output, stall = _run_ffmpeg(
        cmd, expected_duration, stall_after=20.0)
    frames = [int(m) for m in re.findall(r"frame=\s*(\d+)", output)]
    times = []
    for m in re.findall(r"time=(\d+):(\d+):([\d.]+)", output):
        times.append(int(m[0]) * 3600 + int(m[1]) * 60 + float(m[2]))
    n_frames = max(frames) if frames else 0
    decoded = max(times) if times else 0.0
    if stall:
        return False, n_frames, decoded, f"decode stalled ({stall})"
    if returncode != 0:
        return False, n_frames, decoded, f"decode rc={returncode}"
    if decoded < expected_duration - 0.5:
        return False, n_frames, decoded, (
            f"decode short: {decoded:.2f}s < {expected_duration:.2f}s")
    if fps and n_frames < 0.9 * expected_duration * fps:
        return False, n_frames, decoded, (
            f"decode frames short: {n_frames} < "
            f"{0.9 * expected_duration * fps:.0f} expected")
    return True, n_frames, decoded, "ok"


def validate_intermediate(path: str, expected_duration: float):
    """(ok, info, reason) for an H.264 intermediate. ok requires an
    h264 video stream whose own duration covers the clip (audio/
    container duration does NOT count — a truncated video stream
    under full-length audio is exactly what stalls renders) and no
    video pts gap > 0.5 s."""
    info = {"video_duration": None, "audio_duration": None,
            "max_pts_gap": None, "packets": None, "fps": None,
            "decoded_frames": None, "decoded_seconds": None}
    p = Path(path)
    if not p.exists() or p.stat().st_size == 0:
        return False, info, "file missing/empty"
    probe = probe_stream_info(path)
    video = next((st for st in probe.get("streams") or []
                  if st.get("codec_type") == "video"), None)
    if video is None:
        return False, info, "no video stream"
    if video.get("codec_name") != "h264":
        return False, info, f"video codec is {video.get('codec_name')}"
    info["video_duration"] = _stream_duration(probe, "video")
    info["audio_duration"] = _stream_duration(probe, "audio")
    stats = probe_video_pts_stats(path)
    if stats:
        info["packets"], last_pts, info["max_pts_gap"] = stats
        if info["video_duration"] is None:
            info["video_duration"] = last_pts
    if info["video_duration"] is None:
        return False, info, "video duration unprobeable"
    if info["video_duration"] < expected_duration - 0.5:
        return False, info, (
            f"video stream truncated: {info['video_duration']:.2f}s "
            f"< {expected_duration:.2f}s clip")
    if info["max_pts_gap"] is not None and info["max_pts_gap"] > 0.5:
        return False, info, (
            f"video pts gap {info['max_pts_gap']:.2f}s "
            f"(decoder dropped frames)")
    for key in ("avg_frame_rate", "r_frame_rate"):
        try:
            num, den = str(video.get(key, "")).split("/")
            fps = float(num) / float(den)
            if 1 < fps <= 240:
                info["fps"] = fps
                break
        except (ValueError, ZeroDivisionError):
            continue
    # Full decode proof (stall #2): pts can look perfect while the
    # frames themselves hang a decoder mid-stream.
    ok_d, n_frames, decoded, reason_d = decode_validate(
        path, expected_duration, info["fps"] or 30.0)
    info["decoded_frames"] = n_frames
    info["decoded_seconds"] = round(decoded, 2)
    if not ok_d:
        return False, info, reason_d
    return True, info, "ok"


def _probe_fps(path: str) -> float:
    """Source frame rate clamped to 24–60 (30 default) for the
    fps-fill transcode."""
    info = probe_stream_info(path)
    for stream in info.get("streams") or []:
        if stream.get("codec_type") != "video":
            continue
        for key in ("avg_frame_rate", "r_frame_rate"):
            try:
                num, den = str(stream.get(key, "")).split("/")
                fps = float(num) / float(den)
                if 1 < fps <= 240:
                    return min(60.0, max(24.0, round(fps)))
            except (ValueError, ZeroDivisionError):
                continue
    return 30.0


def transcode_segment(video_path: str, start: float, duration: float,
                      out_path: str):
    """Transcode one source segment to an H.264/AAC intermediate.

    Returns (status, usable_video_duration):
      "ok"      — validated intermediate at out_path, full length
      "partial" — best intermediate is gap-free but shorter than the
                  clip (>= 3 s); caller clamps the clip to it rather
                  than stalling/failing on the original
      "failed"  — nothing usable; caller falls back to the original

    Every strategy's output is probed (video-stream duration + pts
    gaps) before it is trusted: the 2026-12-11 live failure was an
    AV1 segment whose plain transcode exited 0 with a ~12 s hole in
    the video stream, and every render graph then froze at the hole.
    The fps filter forces CFR output, duplicating the last frame
    across decoder-dropped spans so no hole survives."""
    fps = _probe_fps(video_path)
    encode = ["-map", "0:v:0", "-map", "0:a?",
              "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
              "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
              "-avoid_negative_ts", "make_zero"]
    robust_in = ["-err_detect", "ignore_err",
                 "-fflags", "+discardcorrupt+genpts"]
    pre = min(15.0, start)
    strategies = [
        ("input-seek+fps-fill",
         [FFMPEG_BIN, "-y", *robust_in, "-ss", str(start),
          "-i", str(video_path), "-t", str(duration),
          "-vf", f"fps={fps:g}", *encode]),
        ("hybrid-seek+fps-fill",
         [FFMPEG_BIN, "-y", *robust_in, "-ss", str(start - pre),
          "-i", str(video_path), "-ss", str(pre), "-t", str(duration),
          "-vf", f"fps={fps:g}", *encode]),
        ("input-seek plain",
         [FFMPEG_BIN, "-y", "-ss", str(start), "-i", str(video_path),
          "-t", str(duration), *encode]),
    ]
    best = None  # (video_duration, tmp_path, info)
    for name, cmd in strategies:
        tmp_path = f"{out_path}.try.mp4"
        returncode, output, stall = _run_ffmpeg(
            [*cmd, tmp_path], duration)
        ok, info, reason = validate_intermediate(tmp_path, duration)
        print(f"[Render] Intermediate transcode ({name}): "
              f"rc={returncode}"
              f"{' stall=' + stall if stall else ''} "
              f"video={info['video_duration']}s "
              f"audio={info['audio_duration']}s "
              f"packets={info['packets']} "
              f"max_pts_gap={info['max_pts_gap']}s "
              f"decoded={info.get('decoded_frames')}f/"
              f"{info.get('decoded_seconds')}s -> {reason}")
        if ok and returncode == 0:
            os.replace(tmp_path, out_path)
            return "ok", info["video_duration"]
        # Keep the longest gap-free attempt as a partial fallback —
        # only when it failed purely on length. A decode-stalling or
        # gapped file must never become the partial source.
        if reason.startswith("video stream truncated") \
                and info["video_duration"] \
                and (info["max_pts_gap"] or 0) <= 0.5 \
                and (best is None
                     or info["video_duration"] > best[0]):
            if best:
                Path(best[1]).unlink(missing_ok=True)
            keep = f"{out_path}.best.mp4"
            os.replace(tmp_path, keep)
            best = (info["video_duration"], keep, info)
        else:
            Path(tmp_path).unlink(missing_ok=True)
            if output.strip():
                print(f"[Render] Transcode ({name}) output tail:\n"
                      f"{output[-500:]}")
    if best and best[0] >= 3.0:
        os.replace(best[1], out_path)
        print(f"[Render][WARN] H.264 intermediate is partial: "
              f"{best[0]:.2f}s of video for a {duration:.2f}s clip — "
              f"rendering the shorter clip instead of stalling on "
              f"the original")
        return "partial", best[0]
    if best:
        Path(best[1]).unlink(missing_ok=True)
    print("[Render][WARN] H.264 intermediate transcode failed every "
          "strategy — rendering from the original source instead "
          "(may stall if its decoder is the problem)")
    return "failed", None


# ─── FFmpeg Rendering ─────────────────────────────────────────────────────────

def render_clip(video_path: str, ass_rel_path: str, output_path: str,
                clip_start: float, clip_duration: float,
                crop: dict = None, punch_keyframes: list = None,
                anchor=(0.5, 0.5), video_size=None,
                sfx_events: list = None, progress=None,
                layout: str = "standard", broll_moments: list = None,
                split_files: list = None, brand_hex: str = "047857",
                hook_overlay: bool = False):
    """Render a single clip to 1080x1920 MP4 with ASS captions.
    Series 8: `punch_keyframes` (from punch_in_keyframes) adds face-anchored
    punch-in zooms; `progress` is (colour_hex, duration) for the top
    progress bar; `sfx_events` is plan_sfx_events output. All None
    renders exactly as before, byte for byte.

    SFX mixing: speech is loudnorm'd FIRST (so normalisation measures
    speech alone and its -14 LUFS target is untouched), then SFX are
    delayed to their moments and mixed in at SFX_GAIN (-18 dB) with
    amix normalize=0, and an alimiter ceiling (0.89) guarantees no
    clipping. The speech branch is pinned to 48 kHz stereo only in
    this path (loudnorm internally upsamples; amix needs matching
    formats).

    Series 8 Step 5: `broll_moments` (standard layout window overlays)
    and `split_files` (split layout bottom-half footage) are local
    files from the pre-render plan — this function does no network.
    In split layout the footage fills the bottom half instead of
    window overlays. All None/standard renders exactly as before."""

    sfx_events = sfx_events or []
    broll_moments = broll_moments or []
    split_files = split_files or []
    cmd = [
        FFMPEG_BIN, "-y",
        # Tolerate corrupt packets in the source instead of dying /
        # stalling on them (2026-12-11 AV1 incident).
        "-err_detect", "ignore_err",
        "-fflags", "+discardcorrupt",
        "-ss", str(clip_start),
        "-i", video_path,
    ]
    next_input = 1
    bar_input = None
    if progress:
        bar_input = next_input
        next_input += 1
        cmd += ["-f", "lavfi", "-i",
                f"color=c=0x{progress[0]}:s=1080x8:r=30"
                f":d={clip_duration:.3f}"]
    # B-roll inputs come after the progress strip, before SFX, so the
    # filtergraph indices stay deterministic. Split footage loops so a
    # short stock clip can fill its segment; window overlays play once.
    broll_events = []
    split_inputs = []
    if layout == "split":
        for path in split_files:
            split_inputs.append(next_input)
            next_input += 1
            # -t bounds the looped input to the clip length: an
            # unbounded -stream_loop -1 input can starve/deadlock
            # filtergraph sync when another branch ends first.
            cmd += ["-stream_loop", "-1", "-t", f"{clip_duration:.3f}",
                    "-i", str(path)]
    else:
        for moment in broll_moments:
            broll_events.append({**moment, "input_idx": next_input})
            next_input += 1
            cmd += ["-t", f"{float(moment['duration']):.3f}",
                    "-i", str(moment["path"])]
    sfx_inputs = []
    for name, _t in sfx_events:
        sfx_inputs.append(next_input)
        next_input += 1
        cmd += ["-i", str(SFX_DIR / f"{name}.wav")]
    cmd += ["-t", str(clip_duration)]

    # Blur-background fill: the blurred source fills the whole 9:16
    # frame, and the foreground shows the ENTIRE source frame letterboxed
    # inside it (scaled to the 1080 width, centred vertically), with the
    # blur visible above and below. The old filter scaled the foreground
    # to the full 1920 height instead (scale=-2:1080), which made it
    # 1920 px wide on a 1080 px canvas — FFmpeg's centred overlay then
    # cropped ~420 px off the left AND the right, so slide text and the
    # speaker at the frame edges were cut out of every fallback clip.
    vf, is_complex = _video_filter(
        ass_rel_path, crop, punch_keyframes, anchor, video_size,
        progress=progress, bar_input=bar_input or 1, layout=layout,
        broll_events=broll_events, split_inputs=split_inputs,
        duration=clip_duration, brand_hex=brand_hex,
        hook_overlay=hook_overlay)
    if sfx_events:
        # Audio graph appended to the video graph (forcing
        # filter_complex even on the crop path).
        if not is_complex:
            vf = f"[0:v]{vf}[outv]"
        audio = (f"[0:a]{LOUDNORM_FILTER},aresample=48000,"
                 f"aformat=sample_fmts=fltp:channel_layouts=stereo[speech]")
        labels = ["[speech]"]
        for i, ((_name, t), input_idx) in enumerate(
                zip(sfx_events, sfx_inputs)):
            delay_ms = int(round(t * 1000))
            # apad+atrim bounds every SFX branch to the clip length so
            # amix never waits on a short/delayed input's EOF.
            audio += (f";[{input_idx}:a]aresample=48000,"
                      f"pan=stereo|c0=c0|c1=c0,"
                      f"adelay={delay_ms}:all=1,volume={SFX_GAIN},"
                      f"apad,atrim=0:{clip_duration:.3f}[sfx{i}]")
            labels.append(f"[sfx{i}]")
        audio += (f";{''.join(labels)}amix=inputs={len(labels)}"
                  f":duration=first:dropout_transition=0:normalize=0,"
                  f"alimiter=limit=0.89[aout]")
        cmd += ["-filter_complex", f"{vf};{audio}",
                "-map", "[outv]", "-map", "[aout]"]
    elif is_complex:
        cmd += ["-filter_complex", vf, "-map", "[outv]", "-map", "0:a?"]
    else:
        if punch_keyframes and len(punch_keyframes) > 1:
            cmd += ["-filter_threads", "1"]
        cmd += ["-vf", vf]

    if not sfx_events:
        cmd += [
            # Pack B12: loudness-normalise the audio in BOTH render paths
            # (this tail is shared by the -vf crop path and the filter_complex
            # blur path; -af applies to whichever audio stream is mapped).
            # With SFX the loudnorm lives inside the audio graph instead.
            "-af", LOUDNORM_FILTER,
        ]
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
    returncode, output, stall = _run_ffmpeg(cmd, clip_duration)
    if returncode != 0:
        print(f"[Render][ERROR] FFmpeg failed"
              f"{': ' + stall if stall else ''}:\n{output[-1000:]}")
        return False
    print(f"[Render] ✓ Saved → {output_path}")
    return True


# ─── Main ─────────────────────────────────────────────────────────────────────

def render_all(video_path: str, clips_json: str, transcript_json: str, output_dir: str,
               caption_template: str = "classic", brand_color: str = None,
               punch_in: bool = False, caption_emphasis: bool = False,
               caption_emoji: bool = False, sfx: bool = False,
               hook_overlay: bool = False, progress_bar: bool = False,
               cta_card: bool = False, cta_text: str = "Follow for more",
               broll: bool = False, layout: str = "standard",
               broll_plan=None):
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
    if punch_in or caption_emphasis or sfx or hook_overlay \
            or progress_bar or cta_card or broll or layout == "split":
        print(f"[Render] Interactive: punch-in={punch_in} "
              f"caption-emphasis={caption_emphasis} emoji={caption_emoji} "
              f"sfx={sfx} hook-overlay={hook_overlay} "
              f"progress-bar={progress_bar} cta-card={cta_card} "
              f"broll={broll} layout={layout}")
    # Series 8 Step 5: the b-roll plan (local paths + timings) is
    # prepared BEFORE the render by pipeline/broll.py — the renderer
    # itself never touches the network. --broll without a plan (or
    # with an unreadable one) renders without footage, with a warning.
    plan_clips = []
    if broll_plan:
        try:
            plan_data = (json.loads(Path(broll_plan).read_text(
                encoding="utf-8")) if isinstance(broll_plan, (str, Path))
                else broll_plan)
            plan_clips = plan_data.get("clips") or []
        except Exception as exc:
            print(f"[Render][WARN] Could not read b-roll plan "
                  f"({exc}) — rendering without b-roll")
    elif broll:
        print("[Render][WARN] --broll without --broll-plan — the "
              "renderer does no fetching; rendering without b-roll")
    # Log the source codec: an AV1/VP9 source is the first suspect when
    # FFmpeg fails on a machine whose build lacks that decoder.
    _codec = probe_video_codec(str(video_path))
    if _codec:
        print(f"[Render] Source video codec: {_codec}")
    video_size = probe_video_size(str(video_path)) if punch_in else None
    if punch_in and not video_size:
        print("[Render][WARN] Could not probe source size — punch-in will "
              "apply to face-tracked clips only")
    # Series 8 Step 2/3 colours: progress bar + CTA pill use the brand
    # colour when set, else emerald #047857.
    brand_hex = None
    if brand_color:
        m = re.fullmatch(r"#?([0-9a-fA-F]{6})", str(brand_color).strip())
        brand_hex = m.group(1).lower() if m else None
    progress_colour = brand_hex or "047857"
    cta_colour = hex_to_ass_colour(brand_color) or "&H00577804&"
    if sfx and not probe_has_audio(str(video_path)):
        print("[Render][WARN] Source has no audio stream — SFX skipped")
        sfx = False
    if sfx:
        missing = [n for n in ("whoosh", "pop", "riser", "ding")
                   if not (SFX_DIR / f"{n}.wav").exists()]
        if missing:
            print(f"[Render][WARN] SFX pack incomplete {missing} — "
                  f"run pipeline/make_sfx.py; SFX skipped")
            sfx = False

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
        end = effective_clip_end(words, start, clip["end"])
        if end < clip["end"]:
            print(f"[Render] Clip {idx}: trailing trim "
                  f"{clip['end']:.1f}s → {end:.1f}s "
                  f"(scored end ran past the last spoken word)")
        duration = end - start
        score = clip.get("score", 0)
        score_str = str(int(score * 100))

        print(f"\n[Render] ── Clip {idx}/{len(clips)} | {start:.1f}s–{end:.1f}s | score={score:.3f}")

        # Build ASS captions for this clip (time-shifted to 0). The hook
        # overlay shows the clip's hook title (scored clips carry
        # hook_text; review/trim single-clip JSONs carry title).
        hook_title = clip.get("hook_text") or clip.get("title") or ""
        if hook_overlay and not hook_title.strip():
            print(f"[Render][WARN] Clip {idx} has no hook title — "
                  f"hook overlay skipped for it")

        def make_ass(emoji_on, layout_use, captions_on=True):
            return build_ass_captions(
                words if captions_on else [], start, end,
                template=caption_template,
                highlight_colour=highlight_colour,
                emphasis=caption_emphasis,
                emoji=emoji_on,
                emphasis_colour=emphasis_colour,
                hook_text=hook_title if (hook_overlay and captions_on)
                else None,
                cta_text=cta_text if (cta_card and captions_on) else None,
                cta_colour=cta_colour, layout=layout_use)

        # AV1/VP9 sources: pre-transcode this segment to an H.264
        # intermediate so the complex graph never decodes AV1/VP9
        # (2026-12-11 stall hardening; opt out with
        # CLIPPER_NO_CODEC_TRANSCODE=1). Captions/punch/SFX timing
        # stays in absolute source time; only the render seek and
        # face detection switch to the intermediate's 0-based time.
        render_source, render_start, intermediate = str(video_path), start, None
        tracking_mode_note = ""
        if _codec in TRANSCODE_CODECS and not os.environ.get(
                "CLIPPER_NO_CODEC_TRANSCODE"):
            intermediate = output_dir / f"_source_h264_clip{idx}.mp4"
            print(f"[Render] Source is {_codec} — transcoding segment "
                  f"to an H.264 intermediate first")
            _tc_status, _tc_usable = transcode_segment(
                str(video_path), start, duration, str(intermediate))
            if _tc_status in ("ok", "partial"):
                render_source, render_start = str(intermediate), 0.0
                if _tc_status == "partial" and _tc_usable \
                        and _tc_usable < duration:
                    # Source video itself is damaged past this point;
                    # a shorter finished clip beats a stalled render.
                    # make_ass/punch/SFX below all read the clamped
                    # end/duration.
                    end = start + _tc_usable
                    duration = _tc_usable
                    tracking_mode_note = " (partial source)"
            else:
                intermediate = None

        # Detect face crop (split layout crops for the 1080x960
        # speaker half; no face there means a centre crop, not blur)
        print(f"[Render] Checking for face tracking...")
        safety = {}
        if layout == "split":
            crop = detect_face_crop(render_source, render_start, duration,
                                    out_w=1080, out_h=960, safety=safety)
            tracking_mode = ("Split Screen (Face Tracked)" if crop
                             else "Split Screen (Full Frame)")
        else:
            crop = None if layout == "full" else detect_face_crop(
                render_source, render_start, duration, auto=layout != "face", safety=safety)
            tracking_mode = "MediaPipe Face Tracked" if crop else "Blurred Background Fill (1080x1920)"
        tracking_mode += tracking_mode_note
        if crop:
            print(f"[Render] Face found at x={crop['x']}, y={crop['y']} — smart crop enabled")
        elif layout == "split":
            print(f"[Render] No face detected — Split Screen (Full Frame)")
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
            if intermediate:
                intermediate.unlink(missing_ok=True)
            continue

        # Series 8 punch-in: keyframes from sentence/pause triggers,
        # anchored on the tracked face centre when face tracking is on
        # (frame centre in blur mode — handled inside _video_filter).
        punch_keyframes = (punch_in_keyframes(words, start, end)
                           if punch_in and layout != "full" and (crop or not safety) else None)
        anchor = (0.5, 0.5)
        if crop and crop.get("cx") is not None:
            anchor = ((crop["cx"] - crop["x"]) / crop["w"],
                      (crop["cy"] - crop["y"]) / crop["h"])
        if punch_keyframes and len(punch_keyframes) > 1:
            print(f"[Render] Punch-in zooms: {len(punch_keyframes) - 1} "
                  f"transition(s) at "
                  f"{[t for t, _ in punch_keyframes[1:]]}s")
        sfx_events = (plan_sfx_events(
            words, start, end,
            punch_keyframes=punch_keyframes if punch_in else None,
            emphasis=caption_emphasis, cta=cta_card) if sfx else None)
        if sfx_events:
            print(f"[Render] SFX: {sfx_events}")
        # This clip's slice of the b-roll plan (aligned by position).
        # Moments are clamped to the rendered duration (the trailing
        # trim may have shortened it) and missing files are dropped —
        # a stale plan can never break a render.
        clip_plan = plan_clips[idx - 1] if idx - 1 < len(plan_clips) else {}
        broll_moments, split_files = [], []
        if broll:
            for moment in clip_plan.get("moments") or []:
                m_start = float(moment.get("start") or 0)
                m_dur = min(float(moment.get("duration") or 0),
                            duration - m_start)
                if m_dur < 0.3 or not Path(moment.get("path") or "").exists():
                    continue
                broll_moments.append({**moment, "start": m_start,
                                      "duration": round(m_dur, 3)})
            split_files = [p for p in clip_plan.get("split_files") or []
                           if Path(p).exists()]
            if layout == "split" and not split_files:
                split_files = list(dict.fromkeys(
                    m["path"] for m in broll_moments))
            if broll_moments or split_files:
                print(f"[Render] B-roll: {len(broll_moments)} moment(s), "
                      f"{len(split_files)} split file(s)")

        # Retry ladder (2026-12-11, extended after stall #2): a
        # machine-specific FFmpeg stall/crash in one part of the
        # graph must not lose the whole job. Each retry removes one
        # suspect, least visual loss first: caption emoji (libass
        # font fallback), SFX+progress inputs, punch-in zooms
        # (scale eval=frame — stall #2 froze at the first punch
        # transition on the user's build), captions/hook/CTA (the
        # whole ASS burn), then the split graph itself, and finally
        # a bare standard render. Every retry is logged; the
        # summary's tracking_mode says when a fallback produced it.
        temp_dir = Path("./temp_work")
        temp_dir.mkdir(parents=True, exist_ok=True)
        ass_file = temp_dir / f"_temp_clip{idx}.ass"
        punch_on = bool(punch_keyframes and len(punch_keyframes) > 1)
        # (label, emoji, sfx, progress, layout, crop, punch, captions)
        attempts = [("as requested", caption_emoji, sfx_events,
                     progress_bar, layout, crop, punch_on, True)]
        if caption_emoji:
            attempts.append(("without caption emoji", False, sfx_events,
                             progress_bar, layout, crop, punch_on, True))
        if sfx_events or progress_bar:
            attempts.append(("without SFX/progress inputs", False, None,
                             False, layout, crop, punch_on, True))
        if punch_on:
            attempts.append(("without punch-in zooms", False, None,
                             False, layout, crop, False, True))
        attempts.append(("without captions/hook", False, None, False,
                         layout, crop, False, False))
        if layout == "split":
            attempts.append(("standard-layout fallback", False, None,
                             False, "standard", None, False, True))
        attempts.append(("bare minimum render", False, None, False,
                         "standard", None, False, False))
        # Dedupe identical configs (e.g. no captions requested at all
        # upstream still yields distinct labels only when they differ).
        _seen, _deduped = set(), []
        for _att in attempts:
            _cfg = _att[1:]
            # sfx_events list is unhashable; key on its presence.
            _key = (_cfg[0], _cfg[1] is not None, _cfg[2], _cfg[3],
                    _cfg[4] is not None, _cfg[5], _cfg[6])
            if _key in _seen:
                continue
            _seen.add(_key)
            _deduped.append(_att)
        attempts = _deduped
        ok = False
        for attempt_no, (label, emoji_on, sfx_use, progress_use,
                         layout_use, crop_use, punch_use,
                         captions_use) in enumerate(attempts):
            if attempt_no:
                print(f"[Render][WARN] Clip {idx} retry "
                      f"{attempt_no}: {label}")
                out_path.unlink(missing_ok=True)
            with open(ass_file, "w", encoding="utf-8") as f:
                f.write(make_ass(emoji_on, layout_use, captions_use))
            ok = render_clip(render_source,
                             str(ass_file).replace("\\", "/"),
                             str(out_path), render_start, duration,
                             crop_use,
                             punch_keyframes=punch_keyframes
                             if punch_use else None,
                             anchor=anchor, video_size=video_size,
                             sfx_events=sfx_use,
                             progress=(progress_colour, duration)
                             if progress_use else None,
                             layout=layout_use,
                             broll_moments=broll_moments,
                             split_files=split_files,
                             brand_hex=progress_colour,
                             hook_overlay=hook_overlay)
            if ok:
                if attempt_no:
                    tracking_mode += f" (fallback: {label})"
                break

        # Clean up temp ASS + intermediate
        try:
            ass_file.unlink()
        except Exception:
            pass
        if intermediate:
            intermediate.unlink(missing_ok=True)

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
    parser.add_argument("--sfx", action="store_true",
                        help="Series 8: synthesized sound effects (riser/whoosh/"
                             "pop/ding) mixed under speech (default: off)")
    parser.add_argument("--hook-overlay", action="store_true",
                        help="Series 8: hook title pill in the upper safe zone "
                             "for the first ~2.5s (default: off)")
    parser.add_argument("--progress-bar", action="store_true",
                        help="Series 8: thin progress bar along the top edge "
                             "(default: off)")
    parser.add_argument("--cta-card", action="store_true",
                        help="Series 8: call-to-action pill above the captions "
                             "for the last ~1.5s (default: off)")
    parser.add_argument("--cta-text", default="Follow for more",
                        help="CTA card text (max 40 chars; only with --cta-card)")
    parser.add_argument("--broll", action="store_true",
                        help="Series 8: b-roll stock overlays from a "
                             "pre-fetched plan (default: off)")
    parser.add_argument("--layout", default="standard",
                        choices=["standard", "face", "full", "split"],
                        help="Series 8: standard 9:16 or split-screen "
                             "(speaker top, b-roll/blur bottom)")
    parser.add_argument("--broll-plan", default=None,
                        help="B-roll plan JSON from pipeline/broll.py "
                             "(local paths + timings; only with --broll)")
    args = parser.parse_args()
    render_all(args.video, args.clips, args.transcript, args.output_dir,
               caption_template=args.caption_template, brand_color=args.brand_color,
               punch_in=args.punch_in, caption_emphasis=args.caption_emphasis,
               caption_emoji=args.caption_emoji, sfx=args.sfx,
               hook_overlay=args.hook_overlay, progress_bar=args.progress_bar,
               cta_card=args.cta_card, cta_text=args.cta_text,
               broll=args.broll, layout=args.layout,
               broll_plan=args.broll_plan)
