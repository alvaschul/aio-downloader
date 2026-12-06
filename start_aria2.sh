#!/usr/bin/env bash
# Start aria2c with RPC enabled. Adjust RPC port, dir, and concurrency as needed.
# Download dir: $VIDEO_OUTPUT_DIR, else Termux shared Download (when storage
# access exists), else ~/Downloads, else <tools dir>/downloads.
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
TOOLS_DIR="${AIO_DOWNLOADER_DIR:-$SCRIPT_DIR}"
if [ -n "${VIDEO_OUTPUT_DIR:-}" ]; then
  DEFAULT_DIR="${VIDEO_OUTPUT_DIR}"
elif [ -d "${HOME}/storage/shared" ]; then
  DEFAULT_DIR="${HOME}/storage/shared/Download"
elif [ -d "${HOME}/Downloads" ]; then
  DEFAULT_DIR="${HOME}/Downloads"
else
  DEFAULT_DIR="${TOOLS_DIR}/downloads"
fi
mkdir -p "$DEFAULT_DIR" "$TOOLS_DIR"
ARIA2_PORT=6800
ARIA2_LOG="${TOOLS_DIR}/aria2.log"

echo "Starting aria2c RPC on port $ARIA2_PORT, downloads dir: $DEFAULT_DIR"
nohup aria2c --enable-rpc --rpc-listen-all=false --rpc-allow-origin-all \
  --dir="$DEFAULT_DIR" --max-concurrent-downloads=5 --max-connection-per-server=4 \
  --split=4 --min-split-size=1M --rpc-listen-port=${ARIA2_PORT} \
  --log="$ARIA2_LOG" --log-level=warn 2>/dev/null &
sleep 0.5
echo "aria2c started (check $ARIA2_LOG)."
