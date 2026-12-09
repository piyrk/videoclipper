#!/bin/sh
# Universal Clipper container entrypoint.
#
# The pipeline's uploaders look for their auth files in the repo root
# (/app). Instead of baking secrets into the image, mount a directory at
# /auth (see docker-compose.yml) holding any of the files below and they
# are linked into place at startup. Missing files are simply skipped —
# the corresponding feature reports "not configured" in the UI, exactly
# as it does outside Docker.
set -e

for f in client_secrets.json youtube_token.json instagram_config.json \
         instagram_session.json instagram_graph.json cookies.txt; do
  if [ -f "/auth/$f" ]; then
    ln -sf "/auth/$f" "/app/$f"
  fi
done

cd /app/web/backend
exec uvicorn app:app --host 0.0.0.0 --port 8000
