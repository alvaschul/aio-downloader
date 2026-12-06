#!/usr/bin/env bash
# Container entrypoint: prepare the state dir, then run the server.
#
# State (settings.json, gdrive-accounts/, .runtime/, cookies/, jobs.json,
# downloads/) lives in $AIO_DOWNLOADER_DIR — a mounted volume in the
# compose setup — while the code lives in /app. The server serves its UI
# from <state dir>/static, so link the image's UI into the state dir.
set -e
STATE_DIR="${AIO_DOWNLOADER_DIR:-/data}"
mkdir -p "$STATE_DIR"
if [ ! -e "$STATE_DIR/static" ]; then
  ln -s /app/static "$STATE_DIR/static"
fi
exec "$@"
