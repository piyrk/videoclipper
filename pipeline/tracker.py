#!/usr/bin/env python3
"""
tracker.py — Live Pipeline Tracker & Local Web Dashboard Server.
Serves real-time progress, video previews, and upload controls on http://localhost:5500.
"""
import argparse, http.server, json, os, re, subprocess, sys, threading, urllib.parse
from pathlib import Path

WORKSPACE_DIR = Path(__file__).parent.parent
FINAL_CLIPS_DIR = WORKSPACE_DIR / "final_clips"
TEMP_DIR = WORKSPACE_DIR / "temp_work"
DASHBOARD_DIR = WORKSPACE_DIR / "dashboard"
STATE_FILE = WORKSPACE_DIR / "pipeline_state.json"
PORT = 5500

def resolve_clip_path(filename: str):
    """Resolve a requested filename inside FINAL_CLIPS_DIR.

    Returns the resolved Path if it is an existing file strictly inside
    FINAL_CLIPS_DIR, otherwise None (path traversal attempts included).
    """
    if not filename:
        return None
    try:
        base = FINAL_CLIPS_DIR.resolve()
        target = (base / filename).resolve()
        if target.is_relative_to(base) and target.is_file():
            return target
    except Exception:
        pass
    return None


def _hook_for_clip(filename: str, state: dict) -> str:
    """Return the scored hook_text for a rendered clip file (Pack B14).

    Rendered files are named <stem>_clipNN_scoreSS.mp4, where NN is the
    1-based position of the clip in the scored clips list (render_clips
    renders them in list order), so state["clips"][NN-1] is the match.
    Returns "" when there is no match.
    """
    m = re.search(r"_clip(\d+)", filename or "")
    if not m:
        return ""
    idx = int(m.group(1)) - 1
    clips = state.get("clips") or []
    if 0 <= idx < len(clips):
        return (clips[idx].get("hook_text") or "").strip()
    return ""


def get_current_state() -> dict:
    """Read or dynamically assemble the current pipeline state."""
    state = {
        "video_id": "",
        "video_title": "",
        "duration_formatted": "",
        "current_step": 0,
        "step_name": "Idle",
        "status": "idle",
        "auth_status": {
            "instagram_linked": (WORKSPACE_DIR / "instagram_session.json").exists(),
            "youtube_linked": (WORKSPACE_DIR / "youtube_token.json").exists() or (WORKSPACE_DIR / "client_secrets.json").exists(),
            "youtube_has_token": (WORKSPACE_DIR / "youtube_token.json").exists()
        },
        "clips": [],
        "rendered": [],
        "uploads": [],
        "history": []
    }

    if STATE_FILE.exists():
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                state.update(json.load(f))
        except Exception:
            pass

    # Read rendered clips from final_clips
    rendered = []
    if FINAL_CLIPS_DIR.exists():
        for f in sorted(FINAL_CLIPS_DIR.glob("*.mp4")):
            size_mb = round(f.stat().st_size / (1024 * 1024), 2)
            rendered.append({
                "filename": f.name,
                "size_mb": size_mb,
                "duration": "60-90",
                "path": str(f)
            })
    state["rendered"] = rendered

    # Read clips from temp_work if available
    clips_file = list(TEMP_DIR.glob("*_clips.json")) if TEMP_DIR.exists() else []
    if clips_file and clips_file[0].exists():
        try:
            with open(clips_file[0], encoding="utf-8") as cf:
                state["clips"] = json.load(cf)
        except Exception:
            pass

    # Pack C19: recent upload history (last 20, newest first) for the
    # dashboard's Recent Uploads panel.
    history_file = FINAL_CLIPS_DIR / "upload_history.json"
    if history_file.exists():
        try:
            with open(history_file, encoding="utf-8") as hf:
                records = json.load(hf)
            if isinstance(records, list):
                state["history"] = list(reversed(records[-20:]))
        except Exception:
            pass

    return state


class DashboardHandler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/state":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            state = get_current_state()
            self.wfile.write(json.dumps(state, indent=2).encode("utf-8"))
            return

        elif path.startswith("/clips/"):
            filename = urllib.parse.unquote(path[7:])
            file_path = resolve_clip_path(filename)
            if file_path is not None:
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(file_path.stat().st_size))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                with open(file_path, "rb") as vf:
                    self.wfile.write(vf.read())
                return
            else:
                self.send_error(404, "Clip not found")
                return

        elif path == "/" or path == "/index.html":
            index_file = DASHBOARD_DIR / "index.html"
            if index_file.exists():
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                with open(index_file, "rb") as f:
                    self.wfile.write(f.read())
                return

        return super().do_GET()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)

        if parsed.path == "/api/upload-direct":
            content_length = int(self.headers.get("Content-Length", 0))
            post_data = self.rfile.read(content_length)
            try:
                data = json.loads(post_data.decode("utf-8"))
            except Exception:
                data = {}

            filename = data.get("filename", "")
            platform = data.get("platform", "both")
            title = (data.get("title") or "").strip()
            caption = (data.get("caption") or "").strip()
            privacy = data.get("privacy", "public")

            clip_path = resolve_clip_path(filename)
            if clip_path is None:
                self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"error": "Video file not found"}')
                return

            # Pack B14: if the dashboard sent no real title (empty, or just
            # the filename), fall back to the clip's scored hook_text so the
            # YouTube title / Instagram caption carry the hook instead of a
            # generic default or a bare filename.
            if not title or title == filename:
                hook = _hook_for_clip(filename, get_current_state())
                if hook:
                    title = hook
            if not title:
                title = filename
            if not caption:
                caption = title

            response_payload = {"status": "dispatched", "platform": platform, "filename": filename}

            # Dispatch YouTube
            if platform in ["youtube", "both"]:
                yt_cmd = [
                    sys.executable, str(WORKSPACE_DIR / "pipeline/uploader.py"),
                    "--video", str(clip_path),
                    "--title", title,
                    "--privacy", privacy
                ]
                subprocess.Popen(yt_cmd)
                response_payload["youtube"] = "upload_triggered"

            # Dispatch Instagram
            if platform in ["instagram", "both"]:
                ig_cmd = [
                    sys.executable, str(WORKSPACE_DIR / "pipeline/instagram_uploader.py"),
                    "--video", str(clip_path),
                    "--caption", caption
                ]
                subprocess.Popen(ig_cmd)
                response_payload["instagram"] = "upload_triggered"

            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(json.dumps(response_payload).encode("utf-8"))
            return

        elif parsed.path == "/api/upload":
            qs = urllib.parse.parse_qs(parsed.query)
            filename = qs.get("file", [""])[0]
            if filename:
                clip_path = resolve_clip_path(filename)
                if clip_path is not None:
                    subprocess.Popen([sys.executable, str(WORKSPACE_DIR / "pipeline/uploader.py"), "--video", str(clip_path)])
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"status":"uploading"}')
            return

        elif parsed.path == "/api/upload-all":
            qs = urllib.parse.parse_qs(parsed.query)
            target = qs.get("target", ["youtube"])[0]
            if target == "instagram":
                subprocess.Popen([sys.executable, str(WORKSPACE_DIR / "pipeline/instagram_uploader.py"), "--process-queue"])
            else:
                subprocess.Popen([sys.executable, str(WORKSPACE_DIR / "pipeline/uploader.py"), "--process-queue"])
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"status":"batch_uploading"}')
            return

        self.send_error(404)


def start_server(port=PORT):
    class ReuseServer(http.server.ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    try:
        # Localhost only: the dashboard can trigger uploads, so it must
        # never be reachable from the LAN.
        with ReuseServer(("127.0.0.1", port), DashboardHandler) as httpd:
            print(f"\n[Dashboard] 🚀 Live Pipeline Tracker running at http://localhost:{port}")
            httpd.serve_forever()
    except OSError as e:
        print(f"[Dashboard][WARN] Could not bind port {port}: {e}")


if __name__ == "__main__":
    start_server(PORT)
