#!/usr/bin/env python3
"""
cleanup.py — Remove temporary working files after rendering is complete.

By default only scratch intermediates are deleted (.ass, .part, .wav, .m4a,
.webm, .vtt). The source video (.mp4), the transcript (.json/.srt) and the
clips file (.json) are KEPT, so re-scoring or re-rendering doesn't force a
full re-download + re-transcription. Pass --all to delete everything,
including those work products (the pre-Pack-A behaviour).

Keeps ./final_clips/ untouched.
"""
import argparse, os, shutil
from pathlib import Path

SCRATCH_EXTENSIONS = {".ass", ".part", ".wav", ".m4a", ".webm", ".vtt"}
ALL_EXTENSIONS = SCRATCH_EXTENSIONS | {".mp4", ".json", ".srt"}

def cleanup(temp_dir: str, dry_run: bool = False, delete_all: bool = False):
    temp_dir = Path(temp_dir)
    if not temp_dir.exists():
        print(f"[Cleanup] Directory not found: {temp_dir}")
        return

    extensions = ALL_EXTENSIONS if delete_all else SCRATCH_EXTENSIONS

    removed = []
    kept = []
    for f in temp_dir.iterdir():
        if not f.is_file():
            continue
        if f.suffix.lower() in extensions:
            if dry_run:
                print(f"[Cleanup][DRY RUN] Would delete: {f.name}")
            else:
                f.unlink()
                removed.append(f.name)
        elif not delete_all:
            kept.append(f.name)

    if dry_run:
        return

    if removed:
        print(f"[Cleanup] Deleted {len(removed)} temp file(s) from {temp_dir}:")
        for name in removed:
            print(f"  ✗ {name}")
    else:
        print(f"[Cleanup] Nothing to clean in {temp_dir}")
    if kept:
        print(f"[Cleanup] Kept {len(kept)} work product(s) (source/transcript/clips):")
        for name in kept:
            print(f"  ✓ {name}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Clean up temp_work directory")
    parser.add_argument("--temp-dir", default="./temp_work/")
    parser.add_argument("--dry-run", action="store_true", help="Preview without deleting")
    parser.add_argument("--all", action="store_true",
                        help="Delete everything, including source video, transcript and clips JSON")
    args = parser.parse_args()
    cleanup(args.temp_dir, dry_run=args.dry_run, delete_all=args.all)
