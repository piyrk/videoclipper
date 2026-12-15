#!/usr/bin/env python3
"""
transcribe.py — High-Speed faster-whisper word-level transcription with live progress.
Outputs: <video>_transcript.json (word timestamps) + <video>_transcript.srt
"""
import argparse, json, os, subprocess, sys, time
from pathlib import Path

# Ensure ffmpeg on PATH
import shutil
if not shutil.which("ffmpeg"):
    local_app = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/WinGet/Packages"
    for p in local_app.glob("**/ffmpeg.exe"):
        os.environ["PATH"] = str(p.parent) + os.pathsep + os.environ.get("PATH", "")
        break

def extract_audio(video_path: Path, temp_audio_path: Path):
    """Extract audio to 16kHz mono WAV for lightning-fast faster-whisper ingestion."""
    print(f"[Transcribe] Extracting audio stream from {video_path.name}...", flush=True)
    cmd = [
        "ffmpeg", "-y",
        "-i", str(video_path),
        "-vn",
        "-acodec", "pcm_s16le",
        "-ar", "16000",
        "-ac", "1",
        str(temp_audio_path)
    ]
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(f"[Transcribe] Audio extracted ({round(temp_audio_path.stat().st_size / (1024*1024), 1)} MB)", flush=True)


def transcribe(input_path: str, output_path: str, model_size: str = "base", language: str = None):
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        print("[ERROR] faster-whisper not installed. Run: pip install faster-whisper", flush=True)
        sys.exit(1)

    input_path = Path(input_path)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Fast audio extraction
    temp_wav = input_path.parent / f"{input_path.stem}_audio16k.wav"
    if not temp_wav.exists():
        extract_audio(input_path, temp_wav)
    audio_source = temp_wav if temp_wav.exists() else input_path

    # Detect compute device via ctranslate2 (faster-whisper's backend).
    # NOTE: do NOT probe with torch — it is not a project dependency, so a
    # torch-based check silently falls back to CPU on a fresh install.
    # GPU-only rule (Piyush, 2026-12-15): if a CUDA device exists, use
    # it — never silently fall back to CPU, which turns a 10-minute job
    # into hours with no visible reason. CPU is used only when no CUDA
    # device exists at all (CUDA_VISIBLE_DEVICES=-1 hides the GPU, so
    # that explicit opt-out is still respected).
    cuda_count = 0
    try:
        import ctranslate2
        cuda_count = ctranslate2.get_cuda_device_count()
    except Exception:
        cuda_count = 0
    device = "cuda" if cuda_count > 0 else "cpu"
    compute_type = "float16" if device == "cuda" else "int8"
    if device == "cuda":
        print(f"[Transcribe] Compute device: CUDA (float16) — GPU available, GPU only (no CPU fallback)", flush=True)
    else:
        print(f"[Transcribe] Compute device: CPU (int8) — no CUDA device found", flush=True)

    def _attempt(dev, ctype):
        print(f"[Transcribe] Loading faster-whisper '{model_size}' on {dev.upper()} ({ctype})...", flush=True)
        m = WhisperModel(model_size, device=dev, compute_type=ctype)
        print(f"[Transcribe] Transcribing with word timestamps (beam_size=1, VAD filter enabled)...", flush=True)
        segs, inf = m.transcribe(
            str(audio_source),
            language=language,
            word_timestamps=True,
            vad_filter=True,
            vad_parameters=dict(min_silence_duration_ms=400),
            beam_size=1,
        )
        # Return the lazy segment generator: consuming it below is what
        # actually runs the encoder, so progress prints happen LIVE
        # during transcription (materialising with list() first meant
        # every progress line printed only after the job finished).
        return segs, inf

    def _cuda_fail(e):
        print(f"[Transcribe] ERROR: CUDA transcription failed ({e}).", flush=True)
        print("[Transcribe] GPU is available, so CPU fallback is disabled "
              "(it would take hours). Fix the GPU libraries and retry:", flush=True)
        print("[Transcribe]   .venv\\Scripts\\pip install nvidia-cublas-cu12 nvidia-cudnn-cu12", flush=True)
        print("[Transcribe] (To force CPU anyway, set CUDA_VISIBLE_DEVICES=-1 "
              "before starting the backend.)", flush=True)
        sys.exit(1)

    t0 = time.time()
    try:
        segments, info = _attempt(device, compute_type)
    except RuntimeError as e:
        if device == "cuda":
            _cuda_fail(e)
        raise

    total_duration = info.duration or 1
    print(f"[Transcribe] Detected language: {info.language.upper()} (confidence: {info.language_probability:.2f})", flush=True)
    print(f"[Transcribe] Audio length: {int(total_duration // 3600):02d}:{int((total_duration % 3600) // 60):02d}:{int(total_duration % 60):02d}", flush=True)

    words = []
    srt_lines = []
    seg_index = 1
    last_log_time = 0.0  # first segment prints progress immediately

    try:
        for seg in segments:
            if seg.words:
                for w in seg.words:
                    words.append({
                        "word": w.word.strip(),
                        "start": round(w.start, 3),
                        "end": round(w.end, 3),
                    })

            # SRT format
            def fmt(t):
                h = int(t // 3600); m = int((t % 3600) // 60); s = int(t % 60); ms = int((t % 1) * 1000)
                return f"{h:02}:{m:02}:{s:02},{ms:03}"
            srt_lines.append(f"{seg_index}\n{fmt(seg.start)} --> {fmt(seg.end)}\n{seg.text.strip()}\n")
            seg_index += 1

            # Periodic console logging every 10 seconds
            if time.time() - last_log_time > 10:
                pct = min(100.0, (seg.end / total_duration) * 100)
                print(f"[Transcribe] Progress: {pct:.1f}% ({int(seg.end)}s / {int(total_duration)}s) — {len(words)} words decoded", flush=True)
                last_log_time = 0.0  # first segment prints progress immediately

    except RuntimeError as e:
        if device == "cuda":
            _cuda_fail(e)
        raise

    elapsed = round(time.time() - t0, 1)
    print(f"[Transcribe] ✅ Transcription finished in {elapsed}s! Total words: {len(words)}", flush=True)

    # Clean up temp WAV
    if temp_wav.exists():
        try:
            temp_wav.unlink()
        except Exception:
            pass

    # Save word-level JSON
    result = {
        "language": info.language,
        "language_probability": round(info.language_probability, 4),
        "duration": info.duration,
        "words": words,
    }
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"[Transcribe] Saved JSON → {output_path}", flush=True)

    # Save SRT
    srt_path = output_path.with_suffix(".srt")
    with open(srt_path, "w", encoding="utf-8") as f:
        f.write("\n".join(srt_lines))
    print(f"[Transcribe] Saved SRT → {srt_path}", flush=True)

    return result

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Transcribe video with faster-whisper")
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--model", default="base")
    parser.add_argument("--lang", default=None)
    args = parser.parse_args()
    transcribe(args.input, args.output, model_size=args.model, language=args.lang)
