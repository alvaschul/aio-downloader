#!/usr/bin/env bash
set -e
STATE_DIR="${AIO_DOWNLOADER_DIR:-/data}"
mkdir -p "$STATE_DIR"
if [ ! -e "$STATE_DIR/static" ]; then
  ln -s /app/static "$STATE_DIR/static"
fi
exec "$@"
