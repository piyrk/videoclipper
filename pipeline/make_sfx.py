#!/usr/bin/env python3
"""
make_sfx.py — procedurally synthesize the Series 8 SFX pack.

Pure Python (wave + math, seeded noise): no third-party code, no audio
assets, no downloads. Running this regenerates pipeline/sfx/*.wav
deterministically — the same bytes every time, on any machine. The WAVs
ship in the repo so renders never depend on this script having been run;
rerun it only to tweak a sound.

Pack (48 kHz mono 16-bit, peak-normalised to -1 dBFS, each <= 1.2 s):
  whoosh.wav  filtered-noise sweep      — punch-in zoom transitions
  pop.wav     short pitch-drop blip     — emphasised keyword moments
  riser.wav   rising sweep (~0.8 s)     — clip start / hook moment
  ding.wav    bright chime              — CTA card entrance
  thud.wav    low sine thump            — spare (not placed by default)

These are deliberately simple, clean synth sounds — seasoning under
speech at low gain (see render_clips.SFX_GAIN), not studio SFX.
"""
import math
import random
import struct
import wave
from pathlib import Path

SAMPLE_RATE = 48000
PEAK = 0.89  # -1 dBFS
SFX_DIR = Path(__file__).resolve().parent / "sfx"


def _write_wav(path: Path, samples: list) -> None:
    """Peak-normalise to PEAK and write 16-bit mono WAV."""
    peak = max((abs(s) for s in samples), default=0.0) or 1.0
    gain = PEAK / peak
    frames = b"".join(
        struct.pack("<h", max(-32767, min(32767, int(s * gain * 32767))))
        for s in samples)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(frames)


def _fade_edges(samples: list, fade_s: float = 0.005) -> list:
    """Tiny linear fades so no sound starts/ends with a click."""
    n = min(len(samples) // 2, int(fade_s * SAMPLE_RATE))
    for i in range(n):
        samples[i] *= i / n
        samples[-1 - i] *= i / n
    return samples


def whoosh(duration: float = 0.45) -> list:
    """White noise through a sweeping bandpass (400 → 2400 → 600 Hz)
    with a raised-cosine envelope — the classic transition whoosh."""
    rng = random.Random(8)  # fixed seed: deterministic pack
    n = int(duration * SAMPLE_RATE)
    out = []
    # RBJ biquad bandpass (constant 0 dB peak gain), coefficients
    # recomputed per sample as the centre frequency sweeps.
    x1 = x2 = y1 = y2 = 0.0
    q = 1.1
    for i in range(n):
        t = i / n
        # Sweep up fast, settle down: log-frequency arc.
        freq = math.exp(math.log(400) + (math.log(2400) - math.log(400))
                        * math.sin(math.pi * min(1.0, t * 1.15)) ** 1.5)
        w0 = 2 * math.pi * freq / SAMPLE_RATE
        alpha = math.sin(w0) / (2 * q)
        cos_w0 = math.cos(w0)
        b0, b2 = alpha, -alpha
        a0, a1, a2 = 1 + alpha, -2 * cos_w0, 1 - alpha
        x = rng.uniform(-1.0, 1.0)
        y = (b0 * x + b2 * x2 - a1 * y1 - a2 * y2) / a0
        x2, x1 = x1, x
        y2, y1 = y1, y
        envelope = math.sin(math.pi * t) ** 2
        out.append(y * envelope)
    return _fade_edges(out)


def pop(duration: float = 0.12) -> list:
    """Sine blip dropping 720 → 280 Hz with a fast exponential decay."""
    n = int(duration * SAMPLE_RATE)
    out, phase = [], 0.0
    for i in range(n):
        t = i / SAMPLE_RATE
        freq = 280 + 440 * math.exp(-t * 55)
        phase += 2 * math.pi * freq / SAMPLE_RATE
        out.append(math.sin(phase) * math.exp(-t * 42))
    return _fade_edges(out)


def riser(duration: float = 0.8) -> list:
    """Sine sweep 300 → 1200 Hz (plus a quiet octave) swelling in —
    builds anticipation into the hook. Ends with a short release so it
    hands over to speech instead of cutting off."""
    n = int(duration * SAMPLE_RATE)
    out, phase = [], 0.0
    for i in range(n):
        t = i / n
        freq = 300 * (4.0 ** t)  # two octaves, exponential
        phase += 2 * math.pi * freq / SAMPLE_RATE
        envelope = (t ** 1.6) * (1.0 if t < 0.92 else (1 - t) / 0.08)
        out.append((math.sin(phase) + 0.35 * math.sin(2 * phase)) * envelope)
    return _fade_edges(out)


def ding(duration: float = 0.7) -> list:
    """Bright chime: fundamental + inharmonic partials, exponential decay."""
    n = int(duration * SAMPLE_RATE)
    partials = [(1568.0, 1.0, 9.0), (2093.0, 0.55, 13.0),
                (2637.0, 0.3, 18.0), (3520.0, 0.15, 26.0)]
    out = []
    for i in range(n):
        t = i / SAMPLE_RATE
        out.append(sum(amp * math.sin(2 * math.pi * freq * t)
                       * math.exp(-t * decay)
                       for freq, amp, decay in partials))
    return _fade_edges(out)


def thud(duration: float = 0.35) -> list:
    """Low sine thump dropping 95 → 45 Hz. Spare sound, not placed by
    the default SFX plan."""
    n = int(duration * SAMPLE_RATE)
    out, phase = [], 0.0
    for i in range(n):
        t = i / SAMPLE_RATE
        freq = 45 + 50 * math.exp(-t * 18)
        phase += 2 * math.pi * freq / SAMPLE_RATE
        out.append(math.sin(phase) * math.exp(-t * 11))
    return _fade_edges(out)


SOUNDS = {"whoosh": whoosh, "pop": pop, "riser": riser,
          "ding": ding, "thud": thud}


def make_pack(out_dir: Path = SFX_DIR) -> list:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, synth in SOUNDS.items():
        path = out_dir / f"{name}.wav"
        _write_wav(path, synth())
        written.append(path)
    return written


if __name__ == "__main__":
    for path in make_pack():
        with wave.open(str(path)) as w:
            print(f"{path.name}: {w.getnframes() / w.getframerate():.2f}s "
                  f"{w.getframerate()}Hz {w.getnchannels()}ch "
                  f"{path.stat().st_size} bytes")
