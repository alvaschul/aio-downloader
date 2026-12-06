"""Platform layer for AIO Downloader.

Single source of truth for Termux-vs-Linux differences so the server and
CLI resolve the same locations on both platforms:

- Termux (Android): detected via $TERMUX_VERSION, a com.termux $PREFIX,
  or the presence of /data/data/com.termux/files/usr.
- Linux (and anything else): plain POSIX paths under the home directory.

Resolution order for the tools directory:
  1. $AIO_DOWNLOADER_DIR (explicit override, both platforms)
  2. The directory containing this file, when it is a real checkout
     (has static/index.html) — on Termux the checkout IS ~/aio-downloader,
     so this matches the historical default; on Linux it makes a clone
     work from any location.
  3. ~/aio-downloader
"""
import os
from pathlib import Path


def is_termux() -> bool:
    """True when running inside a Termux environment on Android."""
    if os.environ.get("TERMUX_VERSION"):
        return True
    if "com.termux" in os.environ.get("PREFIX", ""):
        return True
    return Path("/data/data/com.termux/files/usr").is_dir()


def script_dir() -> Path:
    """Directory containing this file (the checkout root)."""
    return Path(__file__).resolve().parent


def tools_dir() -> Path:
    """Root directory holding downloads/, cookies/, jobs.json and static/."""
    env = os.environ.get("AIO_DOWNLOADER_DIR")
    if env:
        return Path(env).expanduser()
    here = script_dir()
    if (here / "static" / "index.html").exists():
        return here
    return Path.home() / "aio-downloader"
