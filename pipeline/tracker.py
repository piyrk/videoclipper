#!/usr/bin/env python3
"""
tracker.py — Live Pipeline Tracker & Local Web Dashboard Server.
Serves real-time progress, video previews, and upload controls on http://localhost:5500.
"""
import argparse, http.server, json, os, socketserver, subprocess, sys, threading, urllib.parse
from pathlib import Path

WORKSPACE_DIR = Path(__file__).parent.parent
FINAL_CLIPS_DIR = WORKSPACE_DIR / "final_clips"
TEMP_DIR = WORKSPACE_DIR / "temp_work"
DASHBOARD_DIR = WORKSPACE_DIR / "dashboard"
STATE_FILE = WORKSPACE_DIR / "pipeline_state.json"
PORT = 5500

def get_current_state() -> dict:
    """Read or dynamically assemble the current pipeline state."""
    state = {
        "video_id": "isL0EoUff1A",
        "video_title": "GTA 6 FIRST GAMEPLAY LIVE 🔥 INDIA'S FIRST STREAM!",
        "duration_formatted": "3:22:13",
        "current_step": 2,
        "step_name": "Transcribing on CUDA GPU",
        "auth_status": {
            "instagram_linked": (WORKSPACE_DIR / "instagram_session.json").exists(),
            "youtube_linked": (WORKSPACE_DIR / "youtube_token.json").exists() or (WORKSPACE_DIR / "client_secrets.json").exists(),
            "youtube_has_token": (WORKSPACE_DIR / "youtube_token.json").exists()
        },
        "clips": [],
        "rendered": [],
        "uploads": []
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
            file_path = FINAL_CLIPS_DIR / filename
            if file_path.exists() and file_path.is_file():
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
            title = data.get("title", filename)
            caption = data.get("caption", title)
            privacy = data.get("privacy", "public")

            clip_path = FINAL_CLIPS_DIR / filename
            if not clip_path.exists():
                self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"error": "Video file not found"}')
                return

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
                clip_path = FINAL_CLIPS_DIR / filename
                if clip_path.exists():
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
    class ReuseServer(socketserver.TCPServer):
        allow_reuse_address = True

    try:
        with ReuseServer(("", port), DashboardHandler) as httpd:
            print(f"\n[Dashboard] 🚀 Live Pipeline Tracker running at http://localhost:{port}")
            httpd.serve_forever()
    except OSError as e:
        print(f"[Dashboard][WARN] Could not bind port {port}: {e}")


if __name__ == "__main__":
    start_server(PORT)
