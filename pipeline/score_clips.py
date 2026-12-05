#!/usr/bin/env python3
"""
score_clips.py — Viral hook scoring engine.
Finds the best 30–90s clip windows from a word-level transcript JSON.
"""
import argparse, json, re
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


def score_window(words: list, start_i: int, end_i: int) -> dict:
    """Score a window of words for virality."""
    window = words[start_i:end_i]
    if not window:
        return {"score": 0}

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

    # Weighted composite
    total = (
        energy_score   * 0.30 +
        question_score * 0.20 +
        emotion_score  * 0.20 +
        pacing_score   * 0.15 +
        silence_score  * 0.15
    )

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
        "hook_text": hook_text,
    }


def find_best_clips(transcript: dict, min_dur: float = 30, max_dur: float = 90, top_n: int = 7) -> list:
    words = transcript["words"]
    if not words:
        return []

    total_dur = transcript.get("duration", words[-1]["end"])
    best_clips = []

    # Slide a window, anchored at silence gaps for natural cuts
    i = 0
    while i < len(words):
        # Find a window of min_dur to max_dur
        start_time = words[i]["start"]
        # Extend window until max_dur
        j = i
        while j < len(words) and (words[j]["end"] - start_time) < max_dur:
            j += 1

        dur = words[min(j, len(words)-1)]["end"] - start_time
        if dur >= min_dur:
            clip = score_window(words, i, j)
            clip["word_start_idx"] = i
            clip["word_end_idx"] = j
            best_clips.append(clip)

        # Advance by ~15s worth of words (slide window)
        target = start_time + 15
        while i < len(words) and words[i]["start"] < target:
            i += 1
        if i == 0:
            i = 1  # prevent infinite loop

    # Sort by score, deduplicate overlapping clips
    best_clips.sort(key=lambda c: c["score"], reverse=True)

    # Deduplicate: remove clips with >50% overlap with a higher-scored clip
    selected = []
    for clip in best_clips:
        overlap = False
        for sel in selected:
            # Check overlap
            overlap_start = max(clip["start"], sel["start"])
            overlap_end = min(clip["end"], sel["end"])
            if overlap_end > overlap_start:
                overlap_dur = overlap_end - overlap_start
                if overlap_dur / clip["duration"] > 0.5:
                    overlap = True
                    break
        if not overlap:
            selected.append(clip)
        if len(selected) >= top_n:
            break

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
    args = parser.parse_args()

    with open(args.transcript, encoding="utf-8") as f:
        transcript = json.load(f)

    clips = find_best_clips(transcript, args.min_duration, args.max_duration, args.top_n)

    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(clips, f, indent=2)

    print(f"[Score] Found {len(clips)} clip candidates → {args.output}")
    for i, c in enumerate(clips, 1):
        print(f"  Clip {i}: {c['start']:.1f}s–{c['end']:.1f}s | score={c['score']:.3f} | \"{c['hook_text'][:60]}\"")
