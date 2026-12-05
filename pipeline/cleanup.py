#!/usr/bin/env python3
"""
cleanup.py — Remove temporary working files after rendering is complete.
Keeps ./final_clips/ untouched.
"""
import argparse, os, shutil
from pathlib import Path

TEMP_EXTENSIONS = {".mp4", ".json", ".srt", ".ass", ".m4a", ".webm", ".vtt", ".part"}

def cleanup(temp_dir: str, dry_run: bool = False):
    temp_dir = Path(temp_dir)
    if not temp_dir.exists():
        print(f"[Cleanup] Directory not found: {temp_dir}")
        return

    removed = []
    for f in temp_dir.iterdir():
        if f.is_file() and f.suffix.lower() in TEMP_EXTENSIONS:
            if dry_run:
                print(f"[Cleanup][DRY RUN] Would delete: {f.name}")
            else:
                f.unlink()
                removed.append(f.name)

    if dry_run:
        return

    if removed:
        print(f"[Cleanup] Deleted {len(removed)} temp file(s) from {temp_dir}:")
        for name in removed:
            print(f"  ✗ {name}")
    else:
        print(f"[Cleanup] Nothing to clean in {temp_dir}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Clean up temp_work directory")
    parser.add_argument("--temp-dir", default="./temp_work/")
    parser.add_argument("--dry-run", action="store_true", help="Preview without deleting")
    args = parser.parse_args()
    cleanup(args.temp_dir, dry_run=args.dry_run)
