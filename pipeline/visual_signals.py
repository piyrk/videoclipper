#!/usr/bin/env python3
"""
visual_signals.py — Series 6 visual signals for scored clip candidates.

Two signals, both strictly best-effort (any failure → None, never fatal):

1. Scene-cut density — ffmpeg's scene-change detector over the source
   video gives cut timestamps; per candidate we report cuts/minute.
   The cut list is cached next to the transcript cache and recomputed
   only when the source file changes (size/mtime/threshold mismatch).

2. Face-expression energy — MediaPipe FaceMesh landmarks on sampled
   frames (<= 2 fps, only inside candidate ranges, frames downscaled to
   width 480, a global cap of 600 sampled frames per video). Per frame
   we measure simple mouth/brow GEOMETRY; per candidate those measures
   aggregate into one 0-100 "expression energy" number.

HONESTY NOTE: the expression score is a heuristic over landmark
geometry (mouth width, mouth-corner lift, mouth openness and how much
they vary). It is NOT emotion recognition — it cannot tell a smile
from a grimace — it only says "the face moved expressively". The UI
labels it accordingly ("Expressive").

Used by score_clips.py behind its --visual-signals flag; without the
flag nothing in this module runs and scorer output is unchanged.
"""
import json, math, re, statistics, subprocess
from pathlib import Path

# ── Scene cuts (ffmpeg) ─────────────────────────────────────────────────────
SCENE_THRESHOLD = 0.4

# metadata=print emits, per selected frame:
#   [Parsed_metadata_1 @ 0x...] frame:0    pts:8128    pts_time:8.45
#   [Parsed_metadata_1 @ 0x...] lavfi.scene_score=0.523000
_PTS_TIME_RE = re.compile(r"pts_time[:=](\d+(?:\.\d+)?)")
_SCENE_SCORE_RE = re.compile(r"lavfi\.scene_score=(\d+(?:\.\d+)?)")


def parse_scene_cut_times(text: str, threshold: float = SCENE_THRESHOLD) -> list:
    """Cut timestamps from ffmpeg metadata=print output.

    Pairs each frame's pts_time with the lavfi.scene_score printed for
    the same frame and keeps frames whose score is >= `threshold` (the
    select filter normally pre-filters; this keeps the parser correct
    on unfiltered output too). Junk lines are ignored.
    """
    cuts = []
    pending_time = None
    for line in (text or "").splitlines():
        m = _PTS_TIME_RE.search(line)
        if m:
            pending_time = float(m.group(1))
            continue
        m = _SCENE_SCORE_RE.search(line)
        if m and pending_time is not None:
            if float(m.group(1)) >= threshold:
                cuts.append(pending_time)
            pending_time = None
    return cuts


def detect_scene_cuts(video_path, threshold: float = SCENE_THRESHOLD,
                      timeout: int = 1800):
    """Scene-cut timestamps for a video, via ffmpeg, or None.

    One full decode at width 480 (scene detection does not need full
    resolution, and the downscale keeps long videos tractable — it is
    still O(duration), so very long videos take minutes; the caller
    caches the result). Any ffmpeg failure/timeout → None.
    """
    cmd = [
        "ffmpeg", "-hide_banner", "-nostats", "-an",
        "-i", str(video_path),
        "-vf", (f"scale=480:-2,select='gt(scene\\,{threshold})',"
                "metadata=print"),
        "-f", "null", "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              timeout=timeout)
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    return parse_scene_cut_times(proc.stderr or "", threshold)


def load_cuts_cache(cache_path, video_path, threshold: float = SCENE_THRESHOLD):
    """The cached cut list when it provably belongs to this source file
    (same path, size, mtime and threshold); None otherwise."""
    try:
        data = json.loads(Path(cache_path).read_text(encoding="utf-8"))
        stat = Path(video_path).stat()
    except Exception:
        return None
    if (data.get("source") == str(video_path)
            and data.get("size") == stat.st_size
            and abs(float(data.get("mtime") or 0) - stat.st_mtime) < 0.001
            and float(data.get("threshold") or 0) == float(threshold)
            and isinstance(data.get("cuts"), list)):
        try:
            return [float(c) for c in data["cuts"]]
        except (TypeError, ValueError):
            return None
    return None


def save_cuts_cache(cache_path, video_path, cuts, threshold: float = SCENE_THRESHOLD):
    """Best-effort cache write — a failure just means the next run
    recomputes."""
    try:
        stat = Path(video_path).stat()
        Path(cache_path).write_text(json.dumps({
            "source": str(video_path), "size": stat.st_size,
            "mtime": stat.st_mtime, "threshold": threshold,
            "cuts": list(cuts),
        }), encoding="utf-8")
    except Exception:
        pass


def cuts_per_min(cuts, start: float, end: float):
    """Cuts per minute inside [start, end); None when no cut list."""
    if cuts is None:
        return None
    duration = float(end) - float(start)
    if duration <= 0:
        return None
    n = sum(1 for t in cuts if start <= t < end)
    return round(n * 60.0 / duration, 2)


# ── Face-expression energy (MediaPipe FaceMesh geometry) ────────────────────
# FaceMesh landmark indices (468-point topology) used below:
#   mouth corners 61 / 291 · inner lips 13 (upper) / 14 (lower)
#   face sides 234 / 454 (width reference) · forehead 10 / chin 152
#   left brow 105, left eye-top 159 · right brow 334, right eye-top 386
LM_MOUTH_LEFT, LM_MOUTH_RIGHT = 61, 291
LM_LIP_UPPER, LM_LIP_LOWER = 13, 14
LM_FACE_LEFT, LM_FACE_RIGHT = 234, 454
LM_FOREHEAD, LM_CHIN = 10, 152
LM_BROW_LEFT, LM_EYE_LEFT = 105, 159
LM_BROW_RIGHT, LM_EYE_RIGHT = 334, 386

MAX_SAMPLED_FRAMES = 600     # per video, across all candidate ranges
SAMPLE_FPS = 2.0             # at most 2 frames per second per range
SAMPLE_WIDTH = 480           # frames are downscaled to this width


def _dist(a, b) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def frame_metrics(landmarks) -> dict | None:
    """Geometry measures for ONE frame's landmarks.

    `landmarks` is a sequence of (x, y) points in FaceMesh order
    (normalised image coordinates). Returns scale-invariant ratios, or
    None when the landmarks are unusable (too few points, degenerate
    face width/height). Pure function — unit-tested with synthetic
    landmark sets.

    - mouth_width_ratio: mouth width / face width. A neutral mouth sits
      around 0.36; a broad smile stretches toward 0.48+.
    - corner_lift: how far the mouth corners sit ABOVE the mouth centre
      line, as a fraction of face height (image y grows downward, so
      lifted corners have smaller y). ~0 neutral, 0.015-0.03 smiling.
    - mouth_open_ratio: inner-lip gap / mouth width. ~0.03-0.08 closed,
      0.3+ laughing or shouting.
    - brow_eye_ratio: mean brow-to-eye-top distance / face height —
      raised brows (surprise, emphasis) increase it.
    """
    if landmarks is None or len(landmarks) <= LM_FACE_RIGHT:
        return None
    try:
        pts = [(float(p[0]), float(p[1])) for p in landmarks]
    except (TypeError, ValueError, IndexError):
        return None
    face_w = _dist(pts[LM_FACE_LEFT], pts[LM_FACE_RIGHT])
    face_h = _dist(pts[LM_FOREHEAD], pts[LM_CHIN])
    mouth_w = _dist(pts[LM_MOUTH_LEFT], pts[LM_MOUTH_RIGHT])
    if face_w <= 1e-6 or face_h <= 1e-6 or mouth_w <= 1e-6:
        return None
    corner_y = (pts[LM_MOUTH_LEFT][1] + pts[LM_MOUTH_RIGHT][1]) / 2.0
    centre_y = (pts[LM_LIP_UPPER][1] + pts[LM_LIP_LOWER][1]) / 2.0
    brow_eye = (
        _dist(pts[LM_BROW_LEFT], pts[LM_EYE_LEFT])
        + _dist(pts[LM_BROW_RIGHT], pts[LM_EYE_RIGHT])
    ) / 2.0
    return {
        "mouth_width_ratio": mouth_w / face_w,
        "corner_lift": (centre_y - corner_y) / face_h,
        "mouth_open_ratio": _dist(pts[LM_LIP_UPPER], pts[LM_LIP_LOWER]) / mouth_w,
        "brow_eye_ratio": brow_eye / face_h,
    }


def _map(value: float, lo: float, hi: float) -> float:
    """Linear map of [lo, hi] onto [0, 1], clamped."""
    if hi <= lo:
        return 0.0
    return max(0.0, min(1.0, (value - lo) / (hi - lo)))


def aggregate_expression(frames) -> float | None:
    """One candidate's expression-energy score (0-100) from its frames'
    metrics (a list of frame_metrics dicts). None when there are no
    usable frames.

    score = 100 * (0.55 * smile + 0.45 * openness), where
      smile    = mean over frames of
                 0.5 * map(mouth_width_ratio, 0.34, 0.50)
               + 0.5 * map(corner_lift,       0.00, 0.025)
      openness = 0.6 * map(stdev(mouth_open_ratio), 0.00, 0.10)
               + 0.4 * map(mean(mouth_open_ratio),  0.05, 0.35)

    A still, neutral face scores low on both halves; a talking,
    smiling, laughing face scores high. It measures expressive
    MOTION, not any specific emotion.
    """
    usable = [f for f in (frames or []) if f]
    if not usable:
        return None
    smile = statistics.fmean(
        0.5 * _map(f["mouth_width_ratio"], 0.34, 0.50)
        + 0.5 * _map(f["corner_lift"], 0.0, 0.025)
        for f in usable)
    opens = [f["mouth_open_ratio"] for f in usable]
    openness_var = statistics.pstdev(opens) if len(opens) > 1 else 0.0
    openness = (0.6 * _map(openness_var, 0.0, 0.10)
                + 0.4 * _map(statistics.fmean(opens), 0.05, 0.35))
    return round(100.0 * (0.55 * smile + 0.45 * openness), 1)


class FrameSampler:
    """Samples FaceMesh metrics inside time ranges of one video.

    Lazily opens the video (cv2) and FaceMesh on first use. ANY problem
    — cv2/mediapipe missing, unreadable video, no face — yields None
    metrics for that range, never an exception. A shared frame budget
    (MAX_SAMPLED_FRAMES across all ranges) bounds the total work.
    """

    def __init__(self, video_path, max_frames: int = MAX_SAMPLED_FRAMES,
                 fps: float = SAMPLE_FPS, width: int = SAMPLE_WIDTH):
        self.video_path = str(video_path)
        self.max_frames = max_frames
        self.fps = fps
        self.width = width
        self.used = 0
        self._cap = None
        self._mesh = None
        self._broken = False

    def _open(self) -> bool:
        if self._cap is not None:
            return True
        if self._broken:
            return False
        try:
            import cv2
            import mediapipe as mp
        except Exception:
            self._broken = True
            return False
        try:
            cap = cv2.VideoCapture(self.video_path)
            if not cap.isOpened():
                cap.release()
                self._broken = True
                return False
            self._cv2 = cv2
            self._cap = cap
            solutions = getattr(mp, "solutions", None)
            if solutions is None:
                try:
                    from mediapipe.python import solutions
                except Exception:
                    print("[VisualSignals][WARN] mediapipe legacy "
                          "solutions API unavailable (removed in "
                          "newer mediapipe) — expression signal off. "
                          'For FaceMesh: pip install '
                          '"mediapipe==0.10.21"')
                    self._broken = True
                    cap.release()
                    return False
            self._mesh = solutions.face_mesh.FaceMesh(
                static_image_mode=True, max_num_faces=1,
                refine_landmarks=False, min_detection_confidence=0.5)
            return True
        except Exception:
            self._broken = True
            return False

    def metrics_for(self, start: float, end: float):
        """frame_metrics dicts for frames sampled in [start, end), or
        None when sampling is unavailable/exhausted for this range."""
        if self.used >= self.max_frames or not self._open():
            return None
        duration = float(end) - float(start)
        if duration <= 0:
            return None
        n = max(1, int(duration * self.fps))
        n = min(n, self.max_frames - self.used)
        times = [start + (i + 0.5) * duration / n for i in range(n)]
        out = []
        try:
            for t in times:
                self.used += 1
                self._cap.set(self._cv2.CAP_PROP_POS_MSEC, t * 1000)
                ok, frame = self._cap.read()
                if not ok or frame is None:
                    continue
                h, w = frame.shape[:2]
                if w > self.width:
                    frame = self._cv2.resize(
                        frame, (self.width, int(h * self.width / w)))
                rgb = self._cv2.cvtColor(frame, self._cv2.COLOR_BGR2RGB)
                result = self._mesh.process(rgb)
                if not result.multi_face_landmarks:
                    continue
                lm = result.multi_face_landmarks[0].landmark
                metrics = frame_metrics([(p.x, p.y) for p in lm])
                if metrics:
                    out.append(metrics)
        except Exception:
            return out or None
        return out or None

    def close(self):
        try:
            if self._cap is not None:
                self._cap.release()
            if self._mesh is not None:
                self._mesh.close()
        except Exception:
            pass
        self._cap = None
        self._mesh = None


def attach_visual_signals(clips: list, cuts=None, sampler=None) -> list:
    """Set scene_cuts_per_min + expression on each clip dict, in place.

    `cuts` is a cut-timestamp list or None; `sampler` is a FrameSampler
    (or any object with metrics_for(start, end)) or None. Every clip
    gets BOTH keys — null when its signal is unavailable — so consumers
    can rely on the keys existing whenever the caller opted in.
    """
    for clip in clips:
        clip["scene_cuts_per_min"] = cuts_per_min(
            cuts, clip["start"], clip["end"])
        metrics = (sampler.metrics_for(clip["start"], clip["end"])
                   if sampler is not None else None)
        clip["expression"] = aggregate_expression(metrics)
    if sampler is not None:
        sampler.close()
    return clips
