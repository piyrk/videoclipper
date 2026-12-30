#!/bin/sh
# The standalone image and Compose both require authentication.
set -eu
: "${CLIPPER_ADMIN_PASSWORD:?Set a strong admin password}"
export CLIPPER_REQUIRE_AUTH=1
unset CLIPPER_TEST_MODE
umask 077

# Fixed configuration stays read-only. Keep refreshed tokens across restarts,
# and reseed them if the operator replaces a mounted credential.
cache=/app/web/backend/data/.auth
mkdir -p "$cache"
chmod 700 "$cache"
for f in client_secrets.json instagram_config.json instagram_graph.json cookies.txt; do
  if [ -f "/auth/$f" ]; then
    ln -sf "/auth/$f" "/app/$f"
  else
    rm -f "/app/$f"
  fi
done
for f in youtube_token.json instagram_session.json; do
  if [ -f "/auth/$f" ]; then
    digest=$(sha256sum "/auth/$f" | cut -d ' ' -f 1)
    if [ ! -s "$cache/$f" ] || [ "$digest" != "$(cat "$cache/$f.seed" 2>/dev/null || true)" ]; then
      cp "/auth/$f" "$cache/$f.tmp"
      chmod 600 "$cache/$f.tmp"
      mv "$cache/$f.tmp" "$cache/$f"
      printf '%s\n' "$digest" > "$cache/$f.seed"
    fi
    ln -sf "$cache/$f" "/app/$f"
  elif [ "$f" = instagram_session.json ] && [ -f /auth/instagram_config.json ]; then
    # A fresh username/password login can create the first session.
    # A rotated configuration must never reuse a different account's login.
    account=$(sha256sum /auth/instagram_config.json | cut -d ' ' -f 1)
    ln -sf "$cache/session-$account.json" "/app/$f"
  else
    rm -f "/app/$f"
  fi
done

cd /app/web/backend
exec uvicorn app:app --host 0.0.0.0 --port 8000
