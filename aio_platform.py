import os
from pathlib import Path


def is_termux() -> bool:
    if os.environ.get("TERMUX_VERSION"):
        return True
    if "com.termux" in os.environ.get("PREFIX", ""):
        return True
    return Path("/data/data/com.termux/files/usr").is_dir()


def script_dir() -> Path:
    return Path(__file__).resolve().parent


def tools_dir() -> Path:
    env = os.environ.get("AIO_DOWNLOADER_DIR")
    if env:
        return Path(env).expanduser()
    here = script_dir()
    if (here / "static" / "index.html").exists():
        return here
    return Path.home() / "aio-downloader"
