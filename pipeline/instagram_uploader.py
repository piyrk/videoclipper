#!/usr/bin/env python3
"""
instagram_uploader.py — Autonomous Instagram Reels Uploader.
Two publishing paths:
  1. instagrapi (default): unofficial mobile-client session login
     (Session Caching, 2FA support). Convenient, works with local files,
     but it is NOT Meta's official API — use a secondary account if you
     care about ban risk.
  2. Meta Graph API (--graph-api): the OFFICIAL Reels publishing flow.
     Requires a Professional/Creator account, a long-lived access token
     + IG user id in instagram_graph.json, and — because the API pulls
     the video from a URL — a public_base_url where final_clips/ is
     reachable (e.g. a tunnel). See upload_reel_graph_api().
Plus a Staging Queue (saves to final_clips/instagram_queue.json) used
when no credentials are configured, and an append-only upload history
in final_clips/upload_history.json (Pack C19, shared with YouTube).
"""
import argparse, json, os, sys, time
from pathlib import Path

WORKSPACE_DIR = Path(__file__).parent.parent
FINAL_CLIPS_DIR = WORKSPACE_DIR / "final_clips"
SESSION_FILE = WORKSPACE_DIR / "instagram_session.json"
CONFIG_FILE = WORKSPACE_DIR / "instagram_config.json"
GRAPH_CONFIG_FILE = WORKSPACE_DIR / "instagram_graph.json"
HISTORY_FILE = FINAL_CLIPS_DIR / "upload_history.json"
GRAPH_API_BASE = "https://graph.facebook.com/v21.0"


def _append_history(record: dict):
    """Pack C19: append one completed upload to upload_history.json
    (same append-only history the YouTube uploader writes)."""
    history = []
    if HISTORY_FILE.exists():
        try:
            with open(HISTORY_FILE, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, list):
                history = loaded
        except Exception:
            history = []
    history.append(record)
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2)
    return record


def get_instagrapi_client(username: str = None, password: str = None):
    """Authenticate and return an instagrapi Client with session persistence."""
    try:
        from instagrapi import Client
    except ImportError:
        print("[Instagram][ERROR] instagrapi not installed. Run: pip install instagrapi")
        return None

    cl = Client()
    cl.delay_range = [2, 5]

    # Try loading existing session — and validate it is still alive,
    # otherwise we'd only find out mid-upload that it's dead.
    if SESSION_FILE.exists():
        try:
            cl.load_settings(SESSION_FILE)
            cl.account_info()
            print("[Instagram] Loaded saved session from instagram_session.json (validated)")
            return cl
        except Exception as e:
            print(f"[Instagram][WARN] Saved session invalid or expired ({e}); falling back to login")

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


def upload_reel(video_path: Path, caption: str = "", username: str = None, password: str = None, *, before_send=None) -> dict:
    """Upload a 9:16 vertical MP4 video as an Instagram Reel."""
    video_path = Path(video_path)
    if not video_path.exists():
        print(f"[Instagram][ERROR] File not found: {video_path}")
        return {"status": "error", "message": "File not found"}

    # Pack B14: an empty caption falls back to a minimal, content-neutral
    # default instead of the old gaming-specific string.
    if not caption or not caption.strip():
        caption = "#Reels #Shorts"

    print(f"\n[Instagram] ── Uploading Reel: {video_path.name}")
    print(f"[Instagram] Caption: {caption[:100]}...")

    cl = get_instagrapi_client(username, password)
    if cl is None:
        if before_send:
            return {"status": "error", "message": "Instagram login failed. Check session configuration."}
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
        if before_send:
            before_send()
        media = cl.clip_upload(
            str(video_path),
            caption=caption
        )
        media_pk = media.pk
        code = media.code
        reel_url = f"https://www.instagram.com/reel/{code}/"
        print(f"[Instagram] ✅ Upload complete! URL: {reel_url}")
        # Pack C19: record the completed upload in the shared history.
        _append_history({
            "platform": "instagram",
            "filename": video_path.name,
            "title": caption,
            "caption": caption,
            "url": reel_url,
            "video_id": code,
            "code": code,
            "media_id": media_pk,
            "timestamp": time.time(),
        })
        return {
            "status": "uploaded",
            "url": reel_url,
            "media_id": media_pk,
            "code": code
        }
    except Exception as e:
        print(f"[Instagram][ERROR] Upload failed: {e}")
        return {"status": "failed", "error": str(e)}


def upload_reel_graph_api(video_path: Path, caption: str = "") -> dict:
    """Publish a Reel through the OFFICIAL Meta Graph API.

    Config comes from instagram_graph.json in the workspace root:
        {"access_token": "...", "ig_user_id": "...",
         "public_base_url": "https://your-tunnel.example/final_clips"}

    The Graph API cannot accept a file upload — it fetches the video
    from a public URL. So `public_base_url` must be a base URL under
    which this file is reachable as  <public_base_url>/<filename>
    (e.g. serve final_clips/ through a tunnel). Without it this returns
    an explanatory "info" result instead of failing: nothing is
    uploaded, and the caller can fall back to the instagrapi path.

    Flow: POST /{ig_user_id}/media (media_type=REELS, video_url)
    → poll the container until status_code=FINISHED
    → POST /{ig_user_id}/media_publish (creation_id=container).
    """
    video_path = Path(video_path)
    if not video_path.exists():
        print(f"[Instagram][ERROR] File not found: {video_path}")
        return {"status": "error", "message": "File not found"}

    if not caption or not caption.strip():
        caption = "#Reels #Shorts"

    if not GRAPH_CONFIG_FILE.exists():
        return {
            "status": "info",
            "message": ("No instagram_graph.json found. To use the official Graph API path, "
                        "create it in the workspace root with your access_token and "
                        "ig_user_id (Professional/Creator account required)."),
        }
    try:
        with open(GRAPH_CONFIG_FILE, encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception as e:
        return {"status": "info", "message": f"instagram_graph.json is unreadable: {e}"}

    access_token = cfg.get("access_token")
    ig_user_id = cfg.get("ig_user_id")
    if not access_token or not ig_user_id:
        return {
            "status": "info",
            "message": ("instagram_graph.json must contain both 'access_token' and "
                        "'ig_user_id' for the Graph API path."),
        }

    public_base_url = cfg.get("public_base_url")
    if not public_base_url:
        return {
            "status": "info",
            "message": ("The Graph API publishes Reels from a PUBLIC video URL — it cannot "
                        "accept a local file. Add 'public_base_url' to instagram_graph.json: "
                        "a base URL where final_clips/ is reachable (e.g. a tunnel URL), so "
                        f"the video is served as <public_base_url>/{video_path.name}. "
                        "Until then, use the default instagrapi path for local uploads."),
        }

    video_url = public_base_url.rstrip("/") + "/" + video_path.name

    try:
        import requests
    except ImportError:
        return {"status": "failed", "error": "requests not installed. Run: pip install requests"}

    print(f"\n[Instagram][GraphAPI] ── Publishing Reel via official API: {video_path.name}")
    print(f"[Instagram][GraphAPI] Video URL: {video_url}")

    try:
        # 1. Create the media container
        resp = requests.post(
            f"{GRAPH_API_BASE}/{ig_user_id}/media",
            data={
                "media_type": "REELS",
                "video_url": video_url,
                "caption": caption,
                "access_token": access_token,
            },
            timeout=60,
        )
        container = resp.json()
        container_id = container.get("id")
        if not container_id:
            return {"status": "failed",
                    "error": f"Container creation failed: {container}"}

        # 2. Poll until Instagram has finished processing the video
        status_code = None
        for _ in range(36):  # up to ~3 minutes
            resp = requests.get(
                f"{GRAPH_API_BASE}/{container_id}",
                params={"fields": "status_code", "access_token": access_token},
                timeout=30,
            )
            status_code = resp.json().get("status_code")
            if status_code == "FINISHED":
                break
            if status_code == "ERROR":
                return {"status": "failed",
                        "error": "Instagram reported an error processing this video."}
            time.sleep(5)
        if status_code != "FINISHED":
            return {"status": "failed",
                    "error": f"Timed out waiting for processing (last status: {status_code})."}

        # 3. Publish the container
        resp = requests.post(
            f"{GRAPH_API_BASE}/{ig_user_id}/media_publish",
            data={"creation_id": container_id, "access_token": access_token},
            timeout=60,
        )
        published = resp.json()
        media_id = published.get("id")
        if not media_id:
            return {"status": "failed", "error": f"Publish failed: {published}"}

        # Best-effort: fetch the public permalink for the history record
        reel_url = ""
        try:
            resp = requests.get(
                f"{GRAPH_API_BASE}/{media_id}",
                params={"fields": "permalink", "access_token": access_token},
                timeout=30,
            )
            reel_url = resp.json().get("permalink", "") or ""
        except Exception:
            pass

        print(f"[Instagram][GraphAPI] ✅ Upload complete! {reel_url or media_id}")
        _append_history({
            "platform": "instagram",
            "filename": video_path.name,
            "title": caption,
            "caption": caption,
            "url": reel_url,
            "video_id": media_id,
            "media_id": media_id,
            "timestamp": time.time(),
            "via": "graph_api",
        })
        return {
            "status": "uploaded",
            "url": reel_url,
            "media_id": media_id,
            "via": "graph_api",
        }
    except Exception as e:
        print(f"[Instagram][GraphAPI][ERROR] Upload failed: {e}")
        return {"status": "failed", "error": str(e)}


def _load_queue(queue_file: Path) -> list:
    if queue_file.exists():
        try:
            with open(queue_file, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []
    return []


def _save_queue(queue: list, queue_file: Path):
    queue_file.parent.mkdir(parents=True, exist_ok=True)
    with open(queue_file, "w", encoding="utf-8") as f:
        json.dump(queue, f, indent=2)


def _append_to_queue(item: dict):
    queue_file = FINAL_CLIPS_DIR / "instagram_queue.json"
    queue = _load_queue(queue_file)
    for existing in queue:
        if existing.get("video_path") == item.get("video_path") and existing.get("status") == "queued":
            print(f"[Instagram] Already queued: {item.get('video_path')}")
            return existing
    queue.append(item)
    _save_queue(queue, queue_file)
    return item


def process_queue():
    """Process all 'queued' Reels, recording each outcome in the queue file.

    Items are updated in place (uploaded / failed, with URL or error and a
    timestamp) and the queue is saved back, so re-running never re-uploads
    a finished item.
    """
    queue_file = FINAL_CLIPS_DIR / "instagram_queue.json"
    if not queue_file.exists():
        print(f"[Instagram] No queue found at {queue_file}")
        return
    queue = _load_queue(queue_file)

    for item in queue:
        if item.get("status") != "queued":
            continue  # already uploaded/failed — never process twice

        res = upload_reel(Path(item["video_path"]), item.get("caption", ""))
        if res.get("status") == "uploaded":
            item["status"] = "uploaded"
            item["url"] = res.get("url")
            item["media_id"] = res.get("media_id")
            item["processed_at"] = time.time()
        elif res.get("status") == "queued":
            # Still no credentials — stays queued for a later run.
            item["status"] = "queued"
        else:
            item["status"] = "failed"
            item["error"] = res.get("error", res.get("message", "Upload failed"))
            item["processed_at"] = time.time()

    _save_queue(queue, queue_file)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Upload Reels to Instagram")
    parser.add_argument("--video", help="Path to video file")
    parser.add_argument("--caption", default="", help="Reel caption; empty = minimal '#Reels #Shorts'")
    parser.add_argument("--username", help="Instagram username")
    parser.add_argument("--password", help="Instagram password")
    parser.add_argument("--graph-api", action="store_true",
                        help="Publish via the official Meta Graph API instead of instagrapi "
                             "(needs instagram_graph.json with access_token, ig_user_id and "
                             "a public_base_url for the video)")
    parser.add_argument("--process-queue", action="store_true", help="Process queued uploads")
    args = parser.parse_args()

    if args.process_queue:
        process_queue()
    elif args.video and args.graph_api:
        upload_reel_graph_api(Path(args.video), args.caption)
    elif args.video:
        upload_reel(Path(args.video), args.caption, args.username, args.password)
    else:
        parser.print_help()
