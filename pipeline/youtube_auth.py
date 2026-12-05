#!/usr/bin/env python3
"""
youtube_auth.py — One-time YouTube OAuth Desktop Sign-in.
Generates and caches youtube_token.json for autonomous upload.
"""
import json, os, sys
from pathlib import Path
from googleapiclient.discovery import build
from google_auth_oauthlib.flow import InstalledAppFlow
from google.oauth2.credentials import Credentials

WORKSPACE_DIR = Path(__file__).parent.parent
CLIENT_SECRETS_FILE = WORKSPACE_DIR / "client_secrets.json"
TOKEN_FILE = WORKSPACE_DIR / "youtube_token.json"
SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly"]

def authenticate():
    if not CLIENT_SECRETS_FILE.exists():
        print(f"[ERROR] client_secrets.json not found at {CLIENT_SECRETS_FILE}")
        sys.exit(1)

    print("\n" + "=" * 60)
    print("🔴 YOUTUBE ONE-TIME OAUTH AUTHENTICATION")
    print("=" * 60)
    print("Opening your browser to authorize Universal Clipper...")

    flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRETS_FILE), SCOPES)
    creds = flow.run_local_server(port=0)

    with open(TOKEN_FILE, "w", encoding="utf-8") as f:
        f.write(creds.to_json())

    print("\n" + "=" * 60)
    print("🎉 SUCCESS! YouTube token successfully saved to:")
    print(f"💾 {TOKEN_FILE}")
    print("=" * 60)
    print("✅ The pipeline and dashboard can now upload YouTube Shorts directly!\n")

if __name__ == "__main__":
    authenticate()
