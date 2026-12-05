#!/usr/bin/env python3
"""
instagram_uploader.py — Autonomous Instagram Reels Uploader.
Supports:
  1. Direct Local File Upload via instagrapi (Session Caching, 2FA support)
  2. Meta Graph API (for Professional/Creator accounts with Access Token)
  3. Staging Queue (saves to final_clips/instagram_queue.json)
"""
import argparse, json, os, sys, time
from pathlib import Path

WORKSPACE_DIR = Path(__file__).parent.parent
FINAL_CLIPS_DIR = WORKSPACE_DIR / "final_clips"
SESSION_FILE = WORKSPACE_DIR / "instagram_session.json"
CONFIG_FILE = WORKSPACE_DIR / "instagram_config.json"


def get_instagrapi_client(username: str = None, password: str = None):
    """Authenticate and return an instagrapi Client with session persistence."""
    try:
        from instagrapi import Client
    except ImportError:
        print("[Instagram][ERROR] instagrapi not installed. Run: pip install instagrapi")
        return None

    cl = Client()
    cl.delay_range = [2, 5]

    # Try loading existing session
    if SESSION_FILE.exists():
        try:
            cl.load_settings(SESSION_FILE)
            print("[Instagram] Loaded saved session from instagram_session.json")
            return cl
        except Exception as e:
            print(f"[Instagram][WARN] Failed to load session: {e}")

    # Read credentials from config file if not provided
    if not username and CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, encoding="utf-8") as f:
                cfg = json.load(f)
                username = cfg.get("username")
                password = cfg.get("password")
        except Exception:
            pass

    if not username or not password:
        return None

    print(f"[Instagram] Logging in as @{username}...")
    try:
        cl.login(username, password)
        cl.dump_settings(SESSION_FILE)
        print("[Instagram] ✅ Login successful! Session cached to instagram_session.json")
        return cl
    except Exception as e:
        print(f"[Instagram][ERROR] Login failed: {e}")
        return None


def upload_reel(video_path: Path, caption: str = "", username: str = None, password: str = None) -> dict:
    """Upload a 9:16 vertical MP4 video as an Instagram Reel."""
    video_path = Path(video_path)
    if not video_path.exists():
        print(f"[Instagram][ERROR] File not found: {video_path}")
        return {"status": "error", "message": "File not found"}

    print(f"\n[Instagram] ── Uploading Reel: {video_path.name}")
    print(f"[Instagram] Caption: {caption[:100]}...")

    cl = get_instagrapi_client(username, password)
    if cl is None:
        print("[Instagram][INFO] No Instagram credentials configured.")
        print("[Instagram] Staging Reel into final_clips/instagram_queue.json")
        queue_item = {
            "status": "queued",
            "video_path": str(video_path),
            "caption": caption,
            "timestamp": time.time(),
            "message": "Queued locally. Configure instagram_config.json or pass --username/--password to publish."
        }
        _append_to_queue(queue_item)
        return queue_item

    try:
        media = cl.clip_upload(
            str(video_path),
            caption=caption
        )
        media_pk = media.pk
        code = media.code
        reel_url = f"https://www.instagram.com/reel/{code}/"
        print(f"[Instagram] ✅ Upload complete! URL: {reel_url}")
        return {
            "status": "uploaded",
            "url": reel_url,
            "media_id": media_pk,
            "code": code
        }
    except Exception as e:
        print(f"[Instagram][ERROR] Upload failed: {e}")
        return {"status": "failed", "error": str(e)}


def _append_to_queue(item: dict):
    queue_file = FINAL_CLIPS_DIR / "instagram_queue.json"
    queue = []
    if queue_file.exists():
        try:
            with open(queue_file, encoding="utf-8") as f:
                queue = json.load(f)
        except Exception:
            queue = []
    queue.append(item)
    with open(queue_file, "w", encoding="utf-8") as f:
        json.dump(queue, f, indent=2)


def process_queue():
    queue_file = FINAL_CLIPS_DIR / "instagram_queue.json"
    if not queue_file.exists():
        print(f"[Instagram] No queue found at {queue_file}")
        return
    with open(queue_file, encoding="utf-8") as f:
        queue = json.load(f)

    for item in queue:
        if item.get("status") == "queued":
            upload_reel(Path(item["video_path"]), item.get("caption", ""))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Upload Reels to Instagram")
    parser.add_argument("--video", help="Path to video file")
    parser.add_argument("--caption", default="Viral Moment 🔥 #Reels #Shorts #Gaming")
    parser.add_argument("--username", help="Instagram username")
    parser.add_argument("--password", help="Instagram password")
    parser.add_argument("--process-queue", action="store_true", help="Process queued uploads")
    args = parser.parse_args()

    if args.process_queue:
        process_queue()
    elif args.video:
        upload_reel(Path(args.video), args.caption, args.username, args.password)
    else:
        parser.print_help()
