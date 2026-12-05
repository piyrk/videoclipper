#!/usr/bin/env python3
"""
fetch_stats.py — Pull YouTube view/like/comment counts into the upload history.

Reads final_clips/upload_history.json (Pack C19), and for every YouTube
record with a video_id asks the YouTube Data API for its statistics and
writes views / likes / comments / fetched_at back into that record.
Run it a day or two after publishing to see which hooks performed.

Authentication is non-interactive: it uses the stored OAuth token
(youtube_token.json, created by youtube_auth.py / uploader.py) and
refreshes it if expired. It never opens a browser — with no usable
token it prints what to do and exits 0.
"""
import json, sys, time
from pathlib import Path

WORKSPACE_DIR = Path(__file__).parent.parent
FINAL_CLIPS_DIR = WORKSPACE_DIR / "final_clips"
HISTORY_FILE = FINAL_CLIPS_DIR / "upload_history.json"
TOKEN_FILE = WORKSPACE_DIR / "youtube_token.json"


def _load_history() -> list:
    if HISTORY_FILE.exists():
        try:
            with open(HISTORY_FILE, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, list):
                return loaded
        except Exception:
            pass
    return []


def _stored_credentials():
    """Load the stored OAuth credentials (refreshing if needed).

    Returns the credentials object, or None when there is no usable
    stored token. Mirrors uploader.py's auth pattern, minus the
    interactive browser flow.
    """
    if not TOKEN_FILE.exists():
        return None
    try:
        from google.oauth2.credentials import Credentials
        from google.auth.transport.requests import Request
    except ImportError:
        print("[Stats][ERROR] Google API libraries not installed. "
              "Run: pip install google-api-python-client google-auth-oauthlib")
        return None
    try:
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE))
    except Exception as e:
        print(f"[Stats][WARN] Stored token unreadable: {e}")
        return None
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            with open(TOKEN_FILE, "w", encoding="utf-8") as token:
                token.write(creds.to_json())
        except Exception as e:
            print(f"[Stats][WARN] Token refresh failed: {e}")
            return None
    return creds if creds and creds.valid else None


def main() -> int:
    history = _load_history()
    if not history:
        print("[Stats] No upload history yet (final_clips/upload_history.json is "
              "empty or missing). Upload something first.")
        return 0

    targets = [r for r in history
               if r.get("platform") == "youtube" and r.get("video_id")]
    if not targets:
        print("[Stats] No YouTube uploads with a video_id in the history — nothing to fetch.")
        return 0

    creds = _stored_credentials()
    if creds is None:
        print("[Stats] No usable YouTube token found (youtube_token.json). "
              "Run pipeline/youtube_auth.py once to sign in, then re-run this script.")
        return 0

    try:
        from googleapiclient.discovery import build
    except ImportError:
        print("[Stats][ERROR] google-api-python-client not installed. "
              "Run: pip install google-api-python-client")
        return 0

    youtube = build("youtube", "v3", credentials=creds)

    by_id = {r["video_id"]: r for r in targets}
    video_ids = list(by_id)
    updated = 0
    try:
        for i in range(0, len(video_ids), 50):
            chunk = video_ids[i:i + 50]
            response = youtube.videos().list(part="statistics", id=",".join(chunk)).execute()
            for item in response.get("items", []):
                record = by_id.get(item["id"])
                if record is None:
                    continue
                stats = item.get("statistics", {})
                record["views"] = int(stats.get("viewCount", 0))
                if "likeCount" in stats:
                    record["likes"] = int(stats["likeCount"])
                if "commentCount" in stats:
                    record["comments"] = int(stats["commentCount"])
                record["fetched_at"] = time.time()
                updated += 1
    except Exception as e:
        print(f"[Stats][ERROR] YouTube API call failed: {e}")
        return 0

    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2)

    print(f"[Stats] ✅ Updated statistics for {updated}/{len(video_ids)} YouTube video(s) "
          f"→ {HISTORY_FILE}")
    for r in targets:
        if "views" in r:
            print(f"  👁 {r.get('views', 0):>8,} views | {r.get('title', r.get('filename', ''))[:60]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
