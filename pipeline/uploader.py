#!/usr/bin/env python3
"""
uploader.py — Autonomous YouTube Shorts Uploader.
Uploads rendered 9:16 vertical MP4s to YouTube via YouTube Data API v3.
Features:
  - Resumable chunked upload
  - Viral Title, Description, and Hashtags injection (#Shorts)
  - Gaming category (ID 20)
  - Privacy control: 'private' (default for safety), 'unlisted', or 'public'
  - Staging Queue: Saves pending uploads to final_clips/upload_queue.json
"""
import argparse, json, os, sys, time
from pathlib import Path

WORKSPACE_DIR = Path(__file__).parent.parent
FINAL_CLIPS_DIR = WORKSPACE_DIR / "final_clips"
CLIENT_SECRETS_FILE = WORKSPACE_DIR / "client_secrets.json"
TOKEN_FILE = WORKSPACE_DIR / "youtube_token.json"

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]

def get_authenticated_service():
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
            if not CLIENT_SECRETS_FILE.exists():
                return None
            flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRETS_FILE), SCOPES)
            creds = flow.run_local_server(port=0)

        with open(TOKEN_FILE, "w", encoding="utf-8") as token:
            token.write(creds.to_json())

    return build("youtube", "v3", credentials=creds)


def upload_short(video_path: Path, title: str, description: str, tags: list, privacy: str = "private") -> dict:
    """Upload single video file to YouTube Shorts."""
    from googleapiclient.http import MediaFileUpload

    print(f"\n[Uploader] ── Uploading: {video_path.name}")
    print(f"[Uploader] Title: {title}")
    print(f"[Uploader] Privacy: {privacy.upper()}")

    # Ensure #Shorts is in title and description
    if "#Shorts" not in title and "#shorts" not in title:
        title = f"{title[:90]} #Shorts"
    if "#Shorts" not in description:
        description = f"{description}\n\n#Shorts #Gaming #Viral"

    youtube = get_authenticated_service()
    if youtube is None:
        print("[Uploader][INFO] No 'client_secrets.json' found. Staging video to upload queue.")
        return {
            "status": "queued",
            "video_path": str(video_path),
            "title": title,
            "description": description,
            "tags": tags,
            "privacy": privacy,
            "message": "Queued locally. Place your Google Cloud client_secrets.json in workspace to authenticate."
        }

    body = {
        "snippet": {
            "title": title[:100],
            "description": description,
            "tags": tags,
            "categoryId": "20"  # Gaming
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False
        }
    }

    media = MediaFileUpload(str(video_path), chunksize=2 * 1024 * 1024, resumable=True, mimetype="video/mp4")
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    while response is None:
        status, response = request.next_chunk()
        if status:
            print(f"[Uploader] Upload progress: {int(status.progress() * 100)}%")

    video_id = response.get("id")
    video_url = f"https://youtube.com/shorts/{video_id}"
    print(f"[Uploader] ✅ Upload complete! URL: {video_url}")

    return {
        "status": "uploaded",
        "video_id": video_id,
        "url": video_url,
        "title": title,
        "privacy": privacy
    }


def process_queue(queue_file: Path = None):
    """Process all pending clips in queue file."""
    if queue_file is None:
        queue_file = FINAL_CLIPS_DIR / "upload_queue.json"

    if not queue_file.exists():
        print(f"[Uploader] No queue file found at {queue_file}")
        return

    with open(queue_file, encoding="utf-8") as f:
        queue = json.load(f)

    results = []
    for item in queue:
        video_path = Path(item["video_path"])
        if not video_path.exists():
            continue
        res = upload_short(
            video_path=video_path,
            title=item.get("title", video_path.stem),
            description=item.get("description", "Uploaded by Universal Clipper #Shorts"),
            tags=item.get("tags", ["Shorts", "Gaming"]),
            privacy=item.get("privacy", "private")
        )
        results.append(res)

    # Save results
    history_file = FINAL_CLIPS_DIR / "upload_history.json"
    with open(history_file, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)

    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Upload Shorts to YouTube")
    parser.add_argument("--video", help="Path to video file")
    parser.add_argument("--title", default="Viral Short #Shorts")
    parser.add_argument("--description", default="Uploaded via Universal Clipper #Shorts")
    parser.add_argument("--tags", nargs="*", default=["Shorts", "Gaming", "Viral"])
    parser.add_argument("--privacy", choices=["private", "unlisted", "public"], default="private")
    parser.add_argument("--process-queue", action="store_true", help="Process queued uploads")
    args = parser.parse_args()

    if args.process_queue:
        process_queue()
    elif args.video:
        upload_short(Path(args.video), args.title, args.description, args.tags, args.privacy)
    else:
        parser.print_help()
