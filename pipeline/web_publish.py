"""Single web upload. Only a machine-readable receipt goes to stdout."""
import argparse
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys


def publish(args):
    contacted = False

    def before_send():
        nonlocal contacted
        contacted = True

    try:
        if args.platform == "youtube":
            from uploader import upload_short
            result = upload_short(Path(args.video), args.title, args.description,
                                  ["Shorts", "Viral"], privacy="private", before_send=before_send)
            provider_id = result.get("video_id")
        else:
            from instagram_uploader import upload_reel
            result = upload_reel(Path(args.video), args.caption, before_send=before_send)
            provider_id = result.get("code")
        if result.get("status") == "uploaded" and provider_id:
            return {"status": "uploaded", "provider_id": provider_id}
        reason = result.get("error") or result.get("message") or "No upload receipt"
    except Exception as exc:
        reason = str(exc)
    return {"status": "unknown" if contacted else "not_sent", "error": reason}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", required=True)
    parser.add_argument("--platform", choices=("youtube", "instagram"), required=True)
    parser.add_argument("--title", default="")
    parser.add_argument("--description", default="")
    parser.add_argument("--caption", default="")
    with redirect_stdout(sys.stderr):
        receipt = publish(parser.parse_args())
    print(json.dumps(receipt))
