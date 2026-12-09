# Universal Clipper — single-container image (Series 4).
#
# One container serves everything on port 8000: the FastAPI backend, the
# pipeline, and the built frontend (app.py mounts web/frontend/dist when
# it exists). Build from the REPO ROOT so the context includes pipeline/:
#
#   docker build -f web/docker/Dockerfile -t universal-clipper .
#
# CPU by default: transcription auto-falls back to CPU (int8) when no
# CUDA libraries are present, so this image works anywhere. GPU is
# optional — see the Docker section of web/README.md.

# ── Stage 1: build the frontend ─────────────────────────────────────────────
FROM node:20-slim AS frontend
WORKDIR /build
COPY web/frontend/package.json web/frontend/package-lock.json ./
RUN npm ci
COPY web/frontend/ ./
# Empty VITE_API_URL => the SPA calls /api on the SAME origin it was
# served from, which is exactly the single-container setup. (Split
# deployments can rebuild with --build-arg VITE_API_URL=https://api… .)
ARG VITE_API_URL=
ENV VITE_API_URL=$VITE_API_URL
RUN npm run build

# ── Stage 2: the app ────────────────────────────────────────────────────────
FROM python:3.11-slim

# ffmpeg: rendering, thumbnails, live-mode cutting.
# fonts-dejavu-core: a font libass/Pillow can always find for captions
# and thumbnail overlays.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Python deps: the pipeline's own requirements + the web backend's.
COPY requirements.txt /tmp/requirements-pipeline.txt
COPY web/backend/requirements-web.txt /tmp/requirements-web.txt
RUN pip install --no-cache-dir \
      -r /tmp/requirements-pipeline.txt \
      -r /tmp/requirements-web.txt

# The pipeline (copied per job at runtime by the backend) + the backend.
COPY pipeline/ ./pipeline/
COPY web/backend/ ./web/backend/
COPY instagram_config.template.json ./

# The built frontend, served by FastAPI as static files.
COPY --from=frontend /build/dist ./web/frontend/dist

COPY web/docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

ENV PYTHONUTF8=1 \
    PYTHONIOENCODING=utf-8

EXPOSE 8000
ENTRYPOINT ["/entrypoint.sh"]
