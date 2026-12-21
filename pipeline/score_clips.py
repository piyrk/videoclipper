#!/usr/bin/env python3
"""
score_clips.py — Viral hook scoring engine.
Finds the best 30–90s clip windows from a word-level transcript JSON.

Pack B changes:
- Windows end at sentence boundaries (first sentence end at/after the minimum
  duration, capped at the maximum) instead of always stretching to max_dur,
  and selected clips have both edges snapped to sentence boundaries.
- Optional audio-energy scoring: pass --video and a per-second loudness track
  (PyAV) joins the composite score. Without it, scoring is text-only and the
  remaining weights are renormalised — behaviour otherwise unchanged.

Series 5 adds a fine (0.25s) loudness track alongside the per-second one,
used only for the reaction-spike heuristic (`detect_reaction`): a sharp
loudness rise in a candidate's last 40%, preceded by a brief quiet dip,
is flagged on the clip as "reaction". It is a heuristic signal for the
review UI — not a laughter detector — and never changes any score here.

Series 6 adds opt-in visual signals (--visual-signals, computed by
visual_signals.py): each selected clip gains "scene_cuts_per_min" and
"expression" keys (null when a signal is unavailable). Without the flag
the keys are absent and output is byte-identical to before.

Factory P1 adds deterministic per-candidate "sub_scores"
{hook, emotion, clarity, shareability} (each 0-100, see
compute_sub_scores) derived only from signals already computed here.
They are explanatory only: the composite "score" formula and ranking
are unchanged. Selection also rejects a candidate overlapping an
already-selected higher-scored clip by >50% of the shorter duration
(overlap/min-duration), backfilling with the next best candidate;
the check runs on the final sentence-snapped ranges.
"""
import argparse, json, math, re, statistics
from pathlib import Path

# Viral trigger words (English + Hindi/Hinglish)
ENERGY_WORDS = {
    "insane", "crazy", "wild", "bro", "actually", "wait", "literally",
    "secret", "never", "always", "shocking", "unbelievable", "finally",
    "honest", "truth", "real", "broken", "hack", "trick", "mistake",
    "yaar", "bhai", "sach", "zyada", "bilkul", "arey", "dekho", "sun",
    "kya", "kyun", "kaise", "nahi", "haan", "bas", "ek", "dum",
    "first", "last", "only", "every", "must", "stop", "start", "new",
    "best", "worst", "top", "biggest", "smallest", "fastest", "easiest",
}

EMOTION_WORDS = {
    "shocked", "amazing", "incredible", "mind-blowing", "unexpected",
    "surprised", "scared", "excited", "emotional", "crying", "laughing",
    "angry", "frustrated", "proud", "happy", "sad", "anxious", "nervous",
    "happy", "love", "hate", "fear", "joy", "shocked", "broke",
}

QUESTION_PATTERN = re.compile(r'\?')
HOOK_OPENERS = {"what", "why", "how", "when", "did", "do", "does", "is", "are", "was", "were", "can", "could", "would"}

# Factory P1: filler words for the clarity sub-score (English + Hinglish).
FILLER_WORDS = {
    "um", "uh", "er", "erm", "hmm", "like", "basically",
    "matlab", "toh", "acha",
}

# ── Series 3: performance-insight bias (opt-in, --insight-boost) ─────────────
# The web app's insights endpoint classifies published clips by how their
# opening reads and reports which pattern earned the most views. When the
# user opts in, run_pipeline passes the winning pattern here and matching
# candidates get one modest multiplier. Without the flag nothing below runs
# and scoring is byte-identical to before.
QUESTION_WORDS = HOOK_OPENERS | {"where", "who", "which", "will"}
INSIGHT_BOOST_MULTIPLIER = 1.25
INSIGHT_PATTERNS = ("question", "number", "statement")


def opening_pattern(text: str) -> str:
    """Classify a clip opening (its hook text) as 'question', 'number' or
    'statement': 'question' when it opens with a question word or contains
    a '?', else 'number' when any of the first three words contains a
    digit, else 'statement'. Mirrors the web backend's classifier."""
    words = [w.strip(".,!?\"'").lower() for w in (text or "").split()]
    words = [w for w in words if w]
    if not words:
        return "statement"
    if words[0] in QUESTION_WORDS or "?" in (text or ""):
        return "question"
    if any(any(ch.isdigit() for ch in w) for w in words[:3]):
        return "number"
    return "statement"


def apply_insight_boost(clip: dict, pattern: str) -> dict:
    """Multiply one clip's score by the insight multiplier (capped at
    1.0) when its opening matches `pattern`. Marks the clip so the boost
    is visible in the output JSON."""
    if pattern and opening_pattern(clip.get("hook_text", "")) == pattern:
        clip["score"] = min(1.0, round(clip["score"] * INSIGHT_BOOST_MULTIPLIER, 4))
        clip["insight_boost"] = pattern
    return clip


# Composite score weights (Pack B):
#   energy words .25, question hook .15, emotion words .15, pacing .10,
#   leading silence .10, audio energy .25        (sums to 1.00 with audio)
# Text signals still dominate (0.75 combined). When no audio-energy track is
# available the audio component is neutral: the five text weights are
# renormalised to sum to 1, keeping scores on the same 0–1 scale.
W_ENERGY, W_QUESTION, W_EMOTION, W_PACING, W_SILENCE, W_AUDIO = 0.25, 0.15, 0.15, 0.10, 0.10, 0.25

SENTENCE_END_CHARS = ".!?"
PAUSE_GAP_SECONDS = 0.5


def _is_sentence_end(words: list, k: int) -> bool:
    """True if words[k] ends a sentence: terminal punctuation (. ! ?) or a
    pause of >= 0.5s before the next word. The final word always qualifies."""
    token = words[k]["word"].strip()
    if token and token[-1] in SENTENCE_END_CHARS:
        return True
    if k + 1 < len(words):
        return (words[k + 1]["start"] - words[k]["end"]) >= PAUSE_GAP_SECONDS
    return True


def _compute_energy_track(video_path, sample_rate: int = 8000,
                          bucket_seconds: float = 1.0):
    """Loudness track for a media file, via PyAV, in `bucket_seconds` buckets.

    Decodes the audio stream, downmixes to mono at `sample_rate`, computes
    RMS per bucket and normalises so the loudest bucket is 1.0.
    Returns a list of floats (index = bucket), or None if PyAV/numpy are
    unavailable or the file has no readable audio — callers then score
    text-only, exactly as before. With bucket_seconds=1.0 the arithmetic
    is operation-for-operation the original per-second track.
    """
    try:
        import av
        import numpy as np
    except Exception:
        return None

    bucket_samples = max(1, int(round(sample_rate * bucket_seconds)))
    try:
        container = av.open(str(video_path))
        if not container.streams.audio:
            container.close()
            return None
        stream = container.streams.audio[0]
        resampler = av.AudioResampler(format="s16", layout="mono", rate=sample_rate)

        buckets = {}  # bucket -> [sum_of_squares, sample_count]
        pos = 0       # samples consumed so far

        def feed(samples):
            nonlocal pos
            idx, n = 0, len(samples)
            while idx < n:
                bkt = (pos + idx) // bucket_samples
                take = min(n - idx, bucket_samples - ((pos + idx) % bucket_samples))
                seg = samples[idx:idx + take]
                entry = buckets.setdefault(bkt, [0.0, 0])
                entry[0] += float(np.dot(seg, seg))
                entry[1] += take
                idx += take
            pos += n

        def drain(frame):
            for rframe in resampler.resample(frame):
                feed(rframe.to_ndarray().reshape(-1).astype(np.float64) / 32768.0)

        for frame in container.decode(stream):
            drain(frame)
        try:
            drain(None)  # flush the resampler
        except Exception:
            pass
        container.close()

        if not buckets:
            return None
        track = [0.0] * (max(buckets) + 1)
        for bkt, (sum_sq, count) in buckets.items():
            if count:
                track[bkt] = math.sqrt(sum_sq / count)
        peak = max(track)
        if peak <= 0:
            return [0.0] * len(track)
        return [round(v / peak, 4) for v in track]
    except Exception:
        return None


def compute_energy_track(video_path, sample_rate: int = 8000):
    """Per-second loudness track (index = second). See _compute_energy_track."""
    return _compute_energy_track(video_path, sample_rate, bucket_seconds=1.0)


def compute_energy_track_fine(video_path, sample_rate: int = 8000):
    """Fine loudness track at 0.25s buckets (index = quarter-second).
    Series 5: feeds the reaction-spike heuristic only."""
    return _compute_energy_track(video_path, sample_rate, bucket_seconds=0.25)


# ── Series 5: reaction-spike heuristic ──────────────────────────────────────
# A "reaction spike" is a loudness pattern, nothing more: inside the
# candidate, some bucket in the last 40% rises to >= 1.8x the candidate's
# median loudness, and within the ~1.5s (6 buckets) before that rise there
# is a dip to <= 0.6x the median (the pause before the punchline lands).
# It correlates with laughter/applause/cheering often enough to be a
# useful review signal, but it is NOT laughter detection — a door slam
# after a quiet moment trips it too. The UI labels it "Reaction spike".
REACTION_RISE_RATIO = 1.8
REACTION_DIP_RATIO = 0.6
REACTION_DIP_LOOKBACK_BUCKETS = 6   # 6 x 0.25s = 1.5s
REACTION_TAIL_FRACTION = 0.6        # spike must start in the last 40%


def detect_reaction(fine: list, start_t: float, end_t: float,
                    bucket_seconds: float = 0.25) -> bool:
    """True when the fine loudness track shows a dip-then-spike pattern in
    the candidate range [start_t, end_t). Conservative by construction:
    too-short ranges and silent/flat ranges return False."""
    if not fine:
        return False
    s = max(0, int(start_t / bucket_seconds))
    e = min(len(fine), int(math.ceil(end_t / bucket_seconds)))
    window = fine[s:e]
    if len(window) < 8:  # need at least ~2s of signal to judge a pattern
        return False
    median = statistics.median(window)
    if median <= 0:
        return False
    tail_start = int(len(window) * REACTION_TAIL_FRACTION)
    for k in range(tail_start, len(window)):
        if window[k] >= REACTION_RISE_RATIO * median:
            lo = max(0, k - REACTION_DIP_LOOKBACK_BUCKETS)
            if any(v <= REACTION_DIP_RATIO * median for v in window[lo:k]):
                return True
    return False


def _window_audio_score(energy: list, start_t: float, end_t: float) -> float:
    """Audio-energy component for a window: 60% mean loudness across the
    window + 40% loudest second inside the first 3 seconds (the hook zone)."""
    if not energy:
        return 0.0
    s = max(0, int(start_t))
    e = min(len(energy), int(end_t) + 1)
    if e <= s:
        e = min(len(energy), s + 1)
    window_energy = energy[s:e]
    if not window_energy:
        return 0.0
    mean_energy = sum(window_energy) / len(window_energy)
    hook_zone = energy[s:s + 3]
    hook_peak = max(hook_zone) if hook_zone else 0.0
    return max(0.0, min(1.0, 0.6 * mean_energy + 0.4 * hook_peak))


def _clamp100(value: float) -> int:
    return int(round(max(0.0, min(100.0, value))))


def compute_sub_scores(window: list, *, energy_score: float,
                       question_score: float, emotion_score: float,
                       audio_score,
                       energy: list = None) -> dict:
    """Factory P1 podcast sub-scores, each an int 0-100.

    Deterministic and dependency-free, built only from signals
    score_window already computes (plus cheap text counts over the
    same window). Explanatory only — they never feed the composite
    score or the ranking.

    hook:         opening pull — question opener/'?' and hook/energy
                  words or a number in the first 12 words, plus the
                  window's question score.
    emotion:      emotion/energy word density, exclamations, and —
                  when an audio track exists — loudness variance
                  (pitch/energy movement proxy) and mean audio score.
                  Without audio those terms drop out and the text
                  terms renormalise.
    clarity:      sentence completeness (window ends on a sentence
                  boundary; share of words in complete sentences),
                  inverse filler ratio, and pacing near a clear
                  120-180 wpm band.
    shareability: quotability — a short punchy sentence (5-16 words
                  carrying a hook/emotion word, '?' or a number),
                  hook + emotion, sentence completeness, and a
                  30-60s duration sweet spot.
    """
    if not window:
        return {"hook": 0, "emotion": 0, "clarity": 0, "shareability": 0}
    tokens = [w["word"].lower().strip(".,!?\"'") for w in window]
    text = " ".join(w["word"] for w in window)
    duration = window[-1]["end"] - window[0]["start"]
    wpm = (len(window) / duration) * 60 if duration > 0 else 0

    # Sentences: split the window on terminal punctuation.
    sentences, current = [], []
    for w in window:
        current.append(w["word"])
        if w["word"].strip() and w["word"].strip()[-1] in SENTENCE_END_CHARS:
            sentences.append(current)
            current = []
    complete_words = sum(len(s) for s in sentences)
    completeness = complete_words / len(window) if window else 0.0
    ends_complete = 1.0 if not current else 0.0

    # ── hook ──
    opening = tokens[:12]
    opening_hits = sum(1 for t in opening
                       if t in ENERGY_WORDS or t in EMOTION_WORDS)
    opening_question = 1.0 if (
        any(t in HOOK_OPENERS for t in opening[:3])
        or "?" in " ".join(w["word"] for w in window[:12])) else 0.0
    opening_number = 1.0 if any(any(ch.isdigit() for ch in t)
                                 for t in opening[:6]) else 0.0
    hook = _clamp100(100 * (
        0.40 * opening_question
        + 0.30 * min(opening_hits / 3, 1.0)
        + 0.15 * opening_number
        + 0.15 * question_score))

    # ── emotion ──
    exclamations = min(text.count("!") / 3, 1.0)
    if energy is not None and audio_score is not None:
        s = max(0, int(window[0]["start"]))
        e = min(len(energy), int(window[-1]["end"]) + 1)
        track = energy[s:e]
        # Loudness spread as an energy-movement proxy (no pitch data
        # exists in the transcript; this is the honest signal we have).
        variance = (statistics.pstdev(track) if len(track) > 1 else 0.0)
        emotion = _clamp100(100 * (
            0.35 * emotion_score + 0.20 * energy_score
            + 0.15 * exclamations + 0.15 * min(variance / 0.25, 1.0)
            + 0.15 * audio_score))
    else:
        emotion = _clamp100(100 * (
            0.50 * emotion_score + 0.30 * energy_score
            + 0.20 * exclamations))

    # ── clarity ──
    filler_ratio = (sum(1 for t in tokens if t in FILLER_WORDS)
                    / len(tokens)) if tokens else 0.0
    if 120 <= wpm <= 180:
        pacing_band = 1.0
    elif wpm <= 0:
        pacing_band = 0.0
    elif wpm < 120:
        pacing_band = max(0.0, wpm / 120)
    else:
        pacing_band = max(0.0, 1.0 - (wpm - 180) / 120)
    clarity = _clamp100(100 * (
        0.35 * completeness + 0.20 * ends_complete
        + 0.25 * max(0.0, 1.0 - filler_ratio / 0.10)
        + 0.20 * pacing_band))

    # ── shareability ──
    quotable = 0.0
    for sentence in sentences:
        stoks = [t.lower().strip(".,!?\"'") for t in sentence]
        if 5 <= len(stoks) <= 16 and (
                any(t in ENERGY_WORDS or t in EMOTION_WORDS for t in stoks)
                or "?" in " ".join(sentence)
                or any(any(ch.isdigit() for ch in t) for t in stoks)):
            quotable = 1.0
            break
    if 30 <= duration <= 60:
        duration_fit = 1.0
    elif duration <= 0:
        duration_fit = 0.0
    elif duration < 30:
        duration_fit = duration / 30
    else:
        duration_fit = max(0.0, 1.0 - (duration - 60) / 60)
    shareability = _clamp100(
        0.35 * hook + 0.25 * emotion + 30 * quotable
        + 0.05 * clarity + 5 * duration_fit)

    return {"hook": hook, "emotion": emotion, "clarity": clarity,
            "shareability": shareability}


def overlap_ratio(a: dict, b: dict) -> float:
    """Overlap of two {start, end} ranges as a fraction of the
    SHORTER duration (0.0 when disjoint or either range is empty).
    Symmetric, unlike overlap/candidate-duration: a short clip fully
    inside a long selected one scores 1.0, not a small fraction."""
    overlap = min(a["end"], b["end"]) - max(a["start"], b["start"])
    if overlap <= 0:
        return 0.0
    shorter = min(a["end"] - a["start"], b["end"] - b["start"])
    if shorter <= 0:
        return 0.0
    return overlap / shorter


def select_non_overlapping(candidates: list, top_n: int,
                           threshold: float = 0.5) -> list:
    """Greedy top-N selection over candidates ALREADY sorted best
    first: reject any candidate overlapping an already-selected
    (higher-scored) one by more than `threshold` of the shorter
    duration, and backfill with the next best that fits."""
    selected = []
    for cand in candidates:
        if len(selected) >= top_n:
            break
        if any(overlap_ratio(cand, sel) > threshold for sel in selected):
            continue
        selected.append(cand)
    return selected


def score_window(words: list, start_i: int, end_i: int, energy: list = None) -> dict:
    """Score a window of words for virality.

    `energy` is an optional per-second loudness track from
    compute_energy_track(); when given, an audio-energy component joins
    the composite (see weights above). When None, text-only scoring with
    renormalised weights — the pre-Pack-B behaviour.
    """
    window = words[start_i:end_i]
    if not window:
        return {"score": 0,
                "sub_scores": {"hook": 0, "emotion": 0, "clarity": 0,
                               "shareability": 0}}

    text = " ".join(w["word"] for w in window).lower()
    duration = window[-1]["end"] - window[0]["start"]
    word_count = len(window)
    wpm = (word_count / duration) * 60 if duration > 0 else 0

    # Energy word score
    energy_hits = sum(1 for w in window if w["word"].lower().strip(".,!?") in ENERGY_WORDS)
    energy_score = min(energy_hits / max(word_count * 0.05, 1), 1.0)

    # Question hook score
    q_count = len(QUESTION_PATTERN.findall(text))
    # Check if first 3 words are question openers
    first_words = [w["word"].lower().strip(".,!?") for w in window[:3]]
    has_hook_opener = any(fw in HOOK_OPENERS for fw in first_words)
    question_score = min((q_count * 0.3 + (0.4 if has_hook_opener else 0)), 1.0)

    # Emotion score
    emotion_hits = sum(1 for w in window if w["word"].lower().strip(".,!?") in EMOTION_WORDS)
    emotion_score = min(emotion_hits / max(word_count * 0.03, 1), 1.0)

    # Pacing score (excitement = fast speech)
    pacing_score = min((wpm - 100) / 150, 1.0) if wpm > 100 else 0.0
    pacing_score = max(pacing_score, 0.0)

    # Silence gap before segment (natural cut point)
    silence_score = 0.0
    if start_i > 0:
        gap = window[0]["start"] - words[start_i - 1]["end"]
        if 0.8 <= gap <= 4.0:
            silence_score = min(gap / 4.0, 1.0)

    # Audio-energy component (None = no track available = neutral)
    audio_score = None
    if energy is not None:
        audio_score = _window_audio_score(energy, window[0]["start"], window[-1]["end"])

    # Weighted composite (weights documented at the top of this section)
    if audio_score is not None:
        total = (
            energy_score   * W_ENERGY +
            question_score * W_QUESTION +
            emotion_score  * W_EMOTION +
            pacing_score   * W_PACING +
            silence_score  * W_SILENCE +
            audio_score    * W_AUDIO
        )
    else:
        scale = 1.0 / (1.0 - W_AUDIO)
        total = (
            energy_score   * W_ENERGY +
            question_score * W_QUESTION +
            emotion_score  * W_EMOTION +
            pacing_score   * W_PACING +
            silence_score  * W_SILENCE
        ) * scale

    # Extract hook text (first sentence or first 12 words)
    hook_words = []
    for w in window[:20]:
        hook_words.append(w["word"])
        if any(c in w["word"] for c in ".!?"):
            break
    hook_text = " ".join(hook_words[:12])

    return {
        "score": round(total, 4),
        "start": round(window[0]["start"], 2),
        "end": round(window[-1]["end"], 2),
        "duration": round(duration, 2),
        "wpm": round(wpm, 1),
        "energy_hits": energy_hits,
        "audio_score": round(audio_score, 4) if audio_score is not None else None,
        "hook_text": hook_text,
        # Factory P1: explanatory sub-scores (composite unchanged).
        "sub_scores": compute_sub_scores(
            window, energy_score=energy_score,
            question_score=question_score, emotion_score=emotion_score,
            audio_score=audio_score, energy=energy),
    }


def _snap_edges(words: list, start_i: int, end_i: int,
                min_dur: float, max_dur: float, energy: list = None) -> dict:
    """Snap a selected clip's edges to sentence boundaries (Pack B9).

    Start backs up to the first word of the sentence it currently starts in;
    end moves forward to the last word of the sentence it currently cuts.
    Each edge is kept only if the resulting duration stays within
    [min_dur, max_dur + 15s grace]; otherwise that edge keeps its original
    position. The clip dict is re-scored over the snapped range so every
    field (score, times, hook_text) matches the final boundaries.
    """
    grace_max = max_dur + 15.0

    # Snap start back: find the last sentence end before start_i.
    new_start = start_i
    for k in range(start_i - 1, -1, -1):
        if _is_sentence_end(words, k):
            new_start = k + 1
            break
    else:
        new_start = 0
    if new_start != start_i:
        dur = words[end_i - 1]["end"] - words[new_start]["start"]
        if not (min_dur <= dur <= grace_max):
            new_start = start_i  # snapping breaks the bounds — keep original

    # Snap end forward: find the first sentence end at/after end_i - 1.
    new_end = end_i
    for k in range(end_i - 1, len(words)):
        if _is_sentence_end(words, k):
            new_end = k + 1
            break
    if new_end != end_i:
        dur = words[new_end - 1]["end"] - words[new_start]["start"]
        if not (min_dur <= dur <= grace_max):
            new_end = end_i  # snapping breaks the bounds — keep original

    clip = score_window(words, new_start, new_end, energy)
    clip["word_start_idx"] = new_start
    clip["word_end_idx"] = new_end
    return clip


def find_best_clips(transcript: dict, min_dur: float = 30, max_dur: float = 90,
                    top_n: int = 7, energy: list = None,
                    insight_boost: str = None, energy_fine: list = None,
                    visual: dict = None) -> list:
    words = transcript["words"]
    if not words:
        return []

    best_clips = []

    # Slide a window across the transcript. Each window ends at the first
    # sentence boundary at/after min_dur (capped at max_dur), so clip lengths
    # vary with the speech instead of always stretching to ~max_dur. If no
    # sentence end falls inside [min_dur, max_dur], fall back to the widest
    # window within max_dur (the pre-Pack-B behaviour for that window).
    i = 0
    while i < len(words):
        start_time = words[i]["start"]

        end_idx = None
        j = i
        while j < len(words) and (words[j]["end"] - start_time) <= max_dur:
            if (words[j]["end"] - start_time) >= min_dur and _is_sentence_end(words, j):
                end_idx = j + 1
                break
            j += 1

        if end_idx is None:
            j = i
            while j < len(words) and (words[j]["end"] - start_time) < max_dur:
                j += 1
            if j > i and (words[min(j, len(words) - 1)]["end"] - start_time) >= min_dur:
                end_idx = j

        if end_idx is not None:
            clip = score_window(words, i, end_idx, energy)
            clip["word_start_idx"] = i
            clip["word_end_idx"] = end_idx
            best_clips.append(clip)

        # Advance by ~15s worth of words (slide window)
        target = start_time + 15
        while i < len(words) and words[i]["start"] < target:
            i += 1
        if i == 0:
            i = 1  # prevent infinite loop

    # Series 3 insight bias: boost matching candidates BEFORE ranking so
    # the bias can actually change which clips are picked. Only runs when
    # a pattern was explicitly passed — otherwise this is a no-op and the
    # ranking below is exactly the pre-Series-3 one.
    if insight_boost:
        for c in best_clips:
            apply_insight_boost(c, insight_boost)

    # Sort by score, then select with duplicate-overlap rejection.
    best_clips.sort(key=lambda c: c["score"], reverse=True)

    # Factory P1: reject a candidate overlapping an already-selected
    # higher-scored clip by >50% of the shorter duration, backfilling
    # with the next best. The check runs on the FINAL sentence-snapped
    # ranges (snapping can expand a clip into its neighbour), so each
    # candidate is snapped tentatively and only kept if it still fits;
    # select_non_overlapping is the same rule for already-final ranges.
    selected = []
    for clip in best_clips:
        if len(selected) >= top_n:
            break
        snapped = _snap_edges(words, clip["word_start_idx"],
                              clip["word_end_idx"], min_dur, max_dur, energy)
        if any(overlap_ratio(snapped, sel) > 0.5 for sel in selected):
            continue
        selected.append(snapped)

    # Snapping re-scored every clip from scratch, wiping the bias applied
    # above — re-apply it once to the final (snapped) scores so the
    # multiplier lands exactly once on the numbers that are reported.
    if insight_boost:
        for c in selected:
            apply_insight_boost(c, insight_boost)

    # Series 5: reaction-spike flag, computed on the FINAL (snapped)
    # ranges. Only when a fine track was supplied — the key is absent
    # otherwise, so pre-Series-5 output is unchanged.
    if energy_fine is not None:
        for c in selected:
            c["reaction"] = detect_reaction(energy_fine, c["start"], c["end"])

    # Series 6: visual signals on the FINAL ranges, only when a visual
    # context was supplied ({"cuts": [...]|None, "sampler": obj|None}).
    # Keys are absent otherwise — output unchanged. Never fatal: any
    # failure inside attach leaves the plain scored clips.
    if visual is not None:
        try:
            import visual_signals
            visual_signals.attach_visual_signals(
                selected, cuts=visual.get("cuts"),
                sampler=visual.get("sampler"))
        except Exception as exc:
            print(f"[Score][WARN] Visual signals failed ({exc}) — continuing without them")
            for c in selected:
                c.setdefault("scene_cuts_per_min", None)
                c.setdefault("expression", None)

    # Clean up internal fields
    for c in selected:
        c.pop("word_start_idx", None)
        c.pop("word_end_idx", None)

    return selected


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Score viral clip candidates from transcript")
    parser.add_argument("--transcript", required=True, help="Word-level JSON from transcribe.py")
    parser.add_argument("--output", required=True, help="Output JSON with scored clips")
    parser.add_argument("--min-duration", type=float, default=30)
    parser.add_argument("--max-duration", type=float, default=90)
    parser.add_argument("--top-n", type=int, default=7)
    parser.add_argument("--video", default=None,
                        help="Optional source video: enables audio-energy scoring (PyAV). "
                             "If unreadable, scoring falls back to text-only.")
    parser.add_argument("--insight-boost", default=None, choices=list(INSIGHT_PATTERNS),
                        help="Series 3, opt-in: multiply the score of candidates whose "
                             "opening matches this pattern (question/number/statement) "
                             "by 1.25. Absent = scoring exactly as before.")
    parser.add_argument("--visual-signals", action="store_true",
                        help="Series 6, opt-in: add scene_cuts_per_min (ffmpeg scene "
                             "detection, cached beside the transcript cache) and "
                             "expression (MediaPipe FaceMesh geometry heuristic) to "
                             "each selected clip. Requires --video. Absent = output "
                             "exactly as before.")
    args = parser.parse_args()

    with open(args.transcript, encoding="utf-8") as f:
        transcript = json.load(f)

    energy = None
    energy_fine = None
    if args.video:
        energy = compute_energy_track(args.video)
        if energy is None:
            print(f"[Score][WARN] No audio-energy track from {args.video} — scoring text-only")
        else:
            print(f"[Score] Audio-energy track ready: {len(energy)}s from {args.video}")
            # Series 5: the fine track only feeds the reaction heuristic.
            energy_fine = compute_energy_track_fine(args.video)

    # Series 6 visual context — built only when explicitly requested.
    # The cuts list is cached beside the transcript cache and recomputed
    # only when the source changes; the FaceMesh sampler is lazy and
    # budget-capped (see visual_signals.py). Every failure degrades to
    # null signals, never to a failed run.
    visual = None
    if args.visual_signals:
        if not args.video:
            print("[Score][WARN] --visual-signals needs --video — skipping visual signals")
        else:
            import visual_signals
            transcript_path = Path(args.transcript)
            stem = transcript_path.name
            if stem.endswith("_transcript.json"):
                stem = stem[: -len("_transcript.json")]
            else:
                stem = transcript_path.stem
            cuts_cache = transcript_path.with_name(f"{stem}_cuts.json")
            cuts = visual_signals.load_cuts_cache(cuts_cache, args.video)
            if cuts is None:
                cuts = visual_signals.detect_scene_cuts(args.video)
                if cuts is not None:
                    visual_signals.save_cuts_cache(cuts_cache, args.video, cuts)
                    print(f"[Score] Scene cuts detected: {len(cuts)} (cached → {cuts_cache.name})")
                else:
                    print("[Score][WARN] Scene-cut detection unavailable — cuts signal null")
            else:
                print(f"[Score] Scene cuts from cache: {len(cuts)} ({cuts_cache.name})")
            visual = {"cuts": cuts,
                      "sampler": visual_signals.FrameSampler(args.video)}

    clips = find_best_clips(transcript, args.min_duration, args.max_duration, args.top_n,
                            energy=energy, insight_boost=args.insight_boost,
                            energy_fine=energy_fine, visual=visual)

    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(clips, f, indent=2)

    print(f"[Score] Found {len(clips)} clip candidates → {args.output}")
    for i, c in enumerate(clips, 1):
        print(f"  Clip {i}: {c['start']:.1f}s–{c['end']:.1f}s | score={c['score']:.3f} | \"{c['hook_text'][:60]}\"")
