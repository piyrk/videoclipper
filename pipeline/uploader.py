#!/usr/bin/env python3
"""
uploader.py — Autonomous YouTube Shorts Uploader.
Uploads rendered 9:16 vertical MP4s to YouTube via YouTube Data API v3.
Features:
  - Resumable chunked upload
  - Viral Title, Description, and Hashtags injection (#Shorts)
  - Category configurable via --category (default "20", Gaming)
  - Privacy control: 'private' (default for safety), 'unlisted', or 'public'
  - Staging Queue: Saves pending uploads to final_clips/upload_queue.json
  - Upload History: every completed upload is appended to
    final_clips/upload_history.json (see fetch_stats.py for view counts)
"""
import argparse, json, os, sys, time
from pathlib import Path

WORKSPACE_DIR = Path(__file__).parent.parent
FINAL_CLIPS_DIR = WORKSPACE_DIR / "final_clips"
CLIENT_SECRETS_FILE = WORKSPACE_DIR / "client_secrets.json"
TOKEN_FILE = WORKSPACE_DIR / "youtube_token.json"

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]

QUEUE_FILE = FINAL_CLIPS_DIR / "upload_queue.json"
HISTORY_FILE = FINAL_CLIPS_DIR / "upload_history.json"


def _append_history(record: dict, history_file: Path = HISTORY_FILE):
    """Pack C19: append one completed upload to upload_history.json.

    The history is the single append-only record of what was actually
    published (used by the dashboard and by fetch_stats.py). Queued or
    failed attempts are NOT recorded here — only completed uploads.
    """
    history = []
    if history_file.exists():
        try:
            with open(history_file, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, list):
                history = loaded
        except Exception:
            history = []
    history.append(record)
    history_file.parent.mkdir(parents=True, exist_ok=True)
    with open(history_file, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2)
    return record


def _load_queue(queue_file: Path = QUEUE_FILE) -> list:
    if queue_file.exists():
        try:
            with open(queue_file, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []
    return []


def _save_queue(queue: list, queue_file: Path = QUEUE_FILE):
    queue_file.parent.mkdir(parents=True, exist_ok=True)
    with open(queue_file, "w", encoding="utf-8") as f:
        json.dump(queue, f, indent=2)


def _append_to_queue(item: dict, queue_file: Path = QUEUE_FILE):
    """Append an item to the staging queue (deduped by video_path while queued)."""
    queue = _load_queue(queue_file)
    for existing in queue:
        if existing.get("video_path") == item.get("video_path") and existing.get("status") == "queued":
            print(f"[Uploader] Already queued: {item.get('video_path')}")
            return existing
    queue.append(item)
    _save_queue(queue, queue_file)
    print(f"[Uploader] Staged to upload queue → {queue_file}")
    return item

def get_authenticated_service(interactive=True):
    """Authenticate via OAuth 2.0 and return YouTube service client."""
    from googleapiclient.discovery import build
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request

    creds = None
    if TOKEN_FILE.exists():
        try:
            creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
        except Exception as e:
            print(f"[Uploader][WARN] Stored token invalid: {e}")

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not interactive or not CLIENT_SECRETS_FILE.exists():
                return None
            flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRETS_FILE), SCOPES)
            creds = flow.run_local_server(port=0)

        with open(TOKEN_FILE, "w", encoding="utf-8") as token:
            token.write(creds.to_json())

    return build("youtube", "v3", credentials=creds)


def upload_short(video_path: Path, title: str, description: str, tags: list, privacy: str = "private", category: str = "20", *, before_send=None) -> dict:
    """Upload single video file to YouTube Shorts.

    `category` is a YouTube category ID (default "20" = Gaming); Pack B14
    makes it configurable instead of hardcoded in the API body.
    """
    from googleapiclient.http import MediaFileUpload

    print(f"\n[Uploader] ── Uploading: {video_path.name}")
    print(f"[Uploader] Title: {title}")
    print(f"[Uploader] Privacy: {privacy.upper()}")

    # Ensure #Shorts is in title and description
    if "#Shorts" not in title and "#shorts" not in title:
        title = f"{title[:90]} #Shorts"
    if "#Shorts" not in description:
        description = f"{description}\n\n#Shorts #Viral"

    youtube = get_authenticated_service(interactive=before_send is None)
    if youtube is None:
        if before_send:
            return {"status": "error", "message": "Run youtube_auth.py to authorize the channel."}
        print("[Uploader][INFO] No 'client_secrets.json' found. Staging video to upload queue.")
        item = {
            "status": "queued",
            "video_path": str(video_path),
            "title": title,
            "description": description,
            "tags": tags,
            "privacy": privacy,
            "category": category,
            "timestamp": time.time(),
            "message": "Queued locally. Place your Google Cloud client_secrets.json in workspace to authenticate."
        }
        _append_to_queue(item)
        return item

    body = {
        "snippet": {
            "title": title[:100],
            "description": description,
            "tags": tags,
            "categoryId": category
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False
        }
    }

    media = MediaFileUpload(str(video_path), chunksize=2 * 1024 * 1024, resumable=True, mimetype="video/mp4")
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    if before_send:
        before_send()
    while response is None:
        status, response = request.next_chunk()
        if status:
            print(f"[Uploader] Upload progress: {int(status.progress() * 100)}%")

    video_id = response.get("id")
    video_url = f"https://youtube.com/shorts/{video_id}"
    print(f"[Uploader] ✅ Upload complete! URL: {video_url}")

    # Pack C19: every completed upload lands in the shared history,
    # whether it came from a single --video run or from the queue.
    _append_history({
        "platform": "youtube",
        "filename": video_path.name,
        "title": title,
        "url": video_url,
        "video_id": video_id,
        "timestamp": time.time(),
        "privacy": privacy,
    })

    return {
        "status": "uploaded",
        "video_id": video_id,
        "url": video_url,
        "title": title,
        "privacy": privacy
    }


def process_queue(queue_file: Path = None):
    """Process all pending ('queued') clips in the queue file.

    Each processed item's status is updated in place (uploaded / failed,
    with URL or error and a timestamp) and the queue file is saved back,
    so re-running process_queue never re-uploads a finished item.
    """
    if queue_file is None:
        queue_file = QUEUE_FILE

    if not queue_file.exists():
        print(f"[Uploader] No queue file found at {queue_file}")
        return

    queue = _load_queue(queue_file)

    results = []
    for item in queue:
        if item.get("status") != "queued":
            continue  # already uploaded/failed — never process twice

        video_path = Path(item["video_path"])
        if not video_path.exists():
            item["status"] = "failed"
            item["error"] = "Video file not found"
            item["processed_at"] = time.time()
            results.append({"status": "failed", "video_path": str(video_path), "error": "Video file not found"})
            continue

        res = upload_short(
            video_path=video_path,
            title=item.get("title", video_path.stem),
            description=item.get("description", "Uploaded by Universal Clipper #Shorts"),
            tags=item.get("tags", ["Shorts", "Viral"]),
            privacy=item.get("privacy", "private"),
            category=item.get("category", "20")
        )
        results.append(res)

        if res.get("status") == "uploaded":
            item["status"] = "uploaded"
            item["url"] = res.get("url")
            item["video_id"] = res.get("video_id")
            item["processed_at"] = time.time()
        elif res.get("status") == "queued":
            # Still no credentials — stays queued for a later run.
            item["status"] = "queued"
        else:
            item["status"] = "failed"
            item["error"] = res.get("error", res.get("message", "Upload failed"))
            item["processed_at"] = time.time()

    _save_queue(queue, queue_file)

    # Pack C19: no separate results dump here anymore — upload_short()
    # appends each completed upload to upload_history.json itself, so
    # queue uploads and single uploads share one append-only history
    # (the old code overwrote the file with just this run's results).

    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Upload Shorts to YouTube")
    parser.add_argument("--video", help="Path to video file")
    parser.add_argument("--title", default="Viral Short #Shorts")
    parser.add_argument("--description", default="Uploaded via Universal Clipper #Shorts")
    parser.add_argument("--tags", nargs="*", default=["Shorts", "Viral"])
    parser.add_argument("--privacy", choices=["private", "unlisted", "public"], default="private")
    parser.add_argument("--category", default="20", help="YouTube category ID (default '20' = Gaming)")
    parser.add_argument("--process-queue", action="store_true", help="Process queued uploads")
    args = parser.parse_args()

    if args.process_queue:
        process_queue()
    elif args.video:
        upload_short(Path(args.video), args.title, args.description, args.tags, args.privacy, category=args.category)
    else:
        parser.print_help()
