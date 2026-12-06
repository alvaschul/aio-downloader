#!/usr/bin/env bash
# AIO Downloader installer — works on Termux (Android) and Debian/Ubuntu Linux.
set -euo pipefail

# The checkout this installer lives in is what gets installed; override the
# tools dir with AIO_DOWNLOADER_DIR if you keep state somewhere else.
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
TOOLS_DIR="${AIO_DOWNLOADER_DIR:-$SCRIPT_DIR}"

# --- Platform detection ---------------------------------------------------
IS_TERMUX=0
if [ -n "${TERMUX_VERSION:-}" ] || [ -d /data/data/com.termux/files/usr ]; then
  IS_TERMUX=1
fi
case "${PREFIX:-}" in
  *com.termux*) IS_TERMUX=1 ;;
esac

echo "== AIO Downloader installer =="
if [ "$IS_TERMUX" = 1 ]; then
  echo "Platform: Termux (Android)"
else
  echo "Platform: Linux"
fi
echo "Tools directory: $TOOLS_DIR"

mkdir -p "$TOOLS_DIR"
cd "$TOOLS_DIR"

# Write minimal requirements if missing
if [ ! -f requirements.txt ]; then
cat > requirements.txt <<'PYREQ'
Flask>=2.0
yt-dlp>=2026.0.0
aria2p>=0.10.0
google-api-python-client>=2.0
google-auth>=2.0
google-auth-oauthlib>=1.0
PYREQ
fi

SUDO=""
if [ "$(id -u)" != 0 ] && command -v sudo >/dev/null 2>&1; then
  SUDO="sudo"
fi

if [ "$IS_TERMUX" = 1 ]; then
  echo "Updating packages..."
  pkg update -y

  echo "Installing required packages: python, ffmpeg, aria2, git, build tools..."
  pkg install -y python ffmpeg aria2 git clang make

  echo "Upgrading pip and installing Python requirements..."
  python3 -m pip install --upgrade pip setuptools wheel
  python3 -m pip install -r requirements.txt
else
  # --- Debian/Ubuntu Linux ---
  if ! command -v apt-get >/dev/null 2>&1; then
    echo "This Linux installer supports Debian/Ubuntu (apt) only." >&2
    echo "Install python3 (+venv), ffmpeg, aria2, git and nodejs with your" >&2
    echo "package manager, then run: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
    exit 1
  fi

  MISSING=""
  for cmd in python3 ffmpeg aria2c git; do
    command -v "$cmd" >/dev/null 2>&1 || MISSING="$MISSING $cmd"
  done
  if [ -n "$MISSING" ]; then
    echo "Installing missing system packages:$MISSING (via apt, may prompt for sudo password)..."
    $SUDO apt-get update
    $SUDO apt-get install -y python3 python3-venv python3-pip ffmpeg aria2 git nodejs
  else
    echo "System packages already present: python3, ffmpeg, aria2, git"
    # venv support is a separate package on Debian/Ubuntu; make sure it exists.
    if ! python3 -c 'import venv' >/dev/null 2>&1; then
      echo "Installing python3-venv..."
      $SUDO apt-get update
      $SUDO apt-get install -y python3-venv
    fi
  fi
  if ! command -v node >/dev/null 2>&1; then
    echo "NOTE: node is not installed. YouTube downloads work better with it"
    echo "      (yt-dlp --js-runtimes node avoids the bot-check wall)."
    echo "      Install later with: $SUDO apt-get install -y nodejs"
  fi

  echo "Creating virtualenv at $TOOLS_DIR/.venv and installing Python requirements..."
  if ! python3 -m venv "$TOOLS_DIR/.venv"; then
    echo "venv creation failed — on Debian/Ubuntu this usually means the" >&2
    echo "python3-venv package is missing: $SUDO apt-get install -y python3-venv" >&2
    echo "Then re-run this installer." >&2
    exit 1
  fi
  "$TOOLS_DIR/.venv/bin/pip" install --upgrade pip
  "$TOOLS_DIR/.venv/bin/pip" install -r requirements.txt
fi

echo "Setting executable bits for scripts..."
chmod +x "$TOOLS_DIR"/vidget || true
chmod +x "$TOOLS_DIR"/video_server.py || true
chmod +x "$TOOLS_DIR"/start_aria2.sh || true
chmod +x "$TOOLS_DIR"/run.sh || true
chmod +x "$TOOLS_DIR"/installer.sh || true

echo "Add $TOOLS_DIR to PATH if not already present."
SHELL_RC="$HOME/.profile"
touch "$SHELL_RC"
if ! grep -q 'aio-downloader' "$SHELL_RC" 2>/dev/null; then
  echo "export PATH=\"\$PATH:$TOOLS_DIR\"" >> "$SHELL_RC"
  echo "Added PATH entry to $SHELL_RC. Start a new session or run: source $SHELL_RC"
fi

echo
echo "Installer finished."
echo "Next steps:"
if [ "$IS_TERMUX" = 1 ]; then
  echo "  1) Allow storage: termux-setup-storage"
else
  echo "  1) (Optional) For YouTube bot-check walls, drop a cookies.txt at"
  echo "     $TOOLS_DIR/cookies/cookies.txt or set AIO_COOKIES_FILE=/path/to/cookies.txt"
fi
echo "  2) Start aria2 RPC: $TOOLS_DIR/start_aria2.sh"
echo "  3) Start web UI: vidget serve --port 9090"
echo "  4) Download from CLI: vidget download '<URL>' [--format best|1080p|720p|480p|audio] [--use-aria2] [--cookies /path/to/cookies.txt] [--playlist-cap N]"
