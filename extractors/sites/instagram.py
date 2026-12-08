"""
Instagram extractor.

Videos and reels go through yt-dlp. Photo posts and carousels have no
video for yt-dlp to take — it refuses them with a "no video" error
("There is no video in this post", "No video formats found!", ...) —
so those fall through to gallery-dl, which downloads the
image files (all of them, for carousels). This mirrors the pinterest
extractor's two-leg structure in the opposite order: yt-dlp stays the
primary path because most Instagram jobs are videos.
"""

import logging
import os
import re
import shutil
from typing import Dict, Optional, Any

from .. import impersonation
from ..base import BaseExtractor, ExtractorInfo
from .pinterest_dl import _run_streaming

logger = logging.getLogger(__name__)

# yt-dlp's refusals for photo/carousel posts — the fallthrough trigger.
# yt-dlp phrases this more than one way depending on the post and its
# own version ("There is no video in this post", "No video formats
# found!; please report this issue..."), so match the common core.
# Other failures (login required, network errors) don't contain it and
# must NOT fall through.
_NO_VIDEO_RE = re.compile(r"no video", re.IGNORECASE)

_SIZE_UNIT_BYTES = {"B": 1, "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3, "TiB": 1024 ** 4}
_SIZE_VALUE_RE = r"([\d.]+)\s*(B|KiB|MiB|GiB|TiB)"


def _size_value_to_bytes(num, unit):
    try:
        return int(float(num) * _SIZE_UNIT_BYTES[unit])
    except (KeyError, ValueError):
        return None


def _parse_progress(line):
    """Parse a yt-dlp ``[download]`` line into
    (percent, speed, downloaded_bytes, total_bytes) — the same contract
    as video_server._parse_progress, duplicated here so extractors stay
    importable without the server module."""
    if "[download]" not in line:
        return None, None, None, None
    m = re.search(r"([\d.]+)\s*%", line)
    pct = float(m.group(1)) if m else None
    speed = None
    ms = re.search(r"at\s+([\d.]+\s*\w+/s)", line)
    if ms:
        speed = ms.group(1).strip()
    downloaded = None
    total = None
    mslash = re.search(_SIZE_VALUE_RE + r"\s*/\s*" + _SIZE_VALUE_RE, line)
    if mslash:
        downloaded = _size_value_to_bytes(mslash.group(1), mslash.group(2))
        total = _size_value_to_bytes(mslash.group(3), mslash.group(4))
    else:
        mtotal = re.search(r"\bof\s+~?\s*" + _SIZE_VALUE_RE, line)
        if mtotal:
            total = _size_value_to_bytes(mtotal.group(1), mtotal.group(2))
        if total is not None and pct is not None:
            downloaded = int(total * pct / 100.0)
        elif pct is None:
            mlead = re.search(r"\[download\]\s+" + _SIZE_VALUE_RE, line)
            if mlead:
                downloaded = _size_value_to_bytes(mlead.group(1), mlead.group(2))
    return pct, speed, downloaded, total


def _gallery_dl_bin():
    """Locate the gallery-dl executable: PATH first (the Docker image
    installs it into the venv from requirements.txt), then the legacy
    per-user path the pinterest extractor was written against."""
    found = shutil.which("gallery-dl")
    if found:
        return found
    legacy = "/root/.local/bin/gallery-dl"
    return legacy if os.path.exists(legacy) else None


class InstagramExtractor(BaseExtractor):
    """
    Extractor for Instagram videos, reels, and posts.
    Requires authentication (cookies) for most content.
    """

    info = ExtractorInfo(
        name="instagram",
        domains=["instagram.com", "www.instagram.com"],
        requires_auth=True,
        supports_playlists=False,
        description="Instagram extractor — videos/reels via yt-dlp, photo posts & carousels via gallery-dl"
    )

    def can_extract(self, url: str) -> bool:
        """Check if URL is an Instagram media URL."""
        return self.validate_url(url) and bool(re.search(r'/(?:p|reel|tv)/', url))

    def extract_info(self, url: str, cookies_path: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        """
        Extract Instagram video information.
        Requires cookies for authentication.
        """
        if not cookies_path:
            return {
                "error": "Instagram requires authentication. Please provide cookies.txt",
                "formats": []
            }

        try:
            import yt_dlp
        except ImportError:
            return {
                "error": "yt-dlp not installed",
                "formats": []
            }

        try:
            ydl_opts = {
                "skip_download": True,
                "quiet": True,
                "no_warnings": True,
                "cookiefile": cookies_path,
            }

            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)

            return {
                "title": info.get("title", "Instagram Video"),
                "description": info.get("description", ""),
                "formats": self._normalize_formats(info.get("formats", [])),
                "uploader": info.get("uploader", ""),
            }
        except Exception as e:
            return {"error": str(e), "formats": []}

    def _normalize_formats(self, formats: list) -> list:
        """Normalize format information."""
        normalized = []
        for fmt in formats:
            normalized.append({
                "format_id": fmt.get("format_id", ""),
                "ext": fmt.get("ext", "mp4"),
                "height": fmt.get("height"),
                "filesize": fmt.get("filesize"),
            })
        return normalized

    def get_default_format(self) -> str:
        """Instagram default: best available format."""
        return "best"

    def requires_cookies(self) -> bool:
        """Instagram always requires cookies."""
        return True

    # -- download ------------------------------------------------------

    def download(self, url: str, outdir: str, fmt: str = "best",
                 cookies=None, progress_cb=None, **kwargs):
        """yt-dlp first (videos/reels); a "no video" refusal means a
        photo/carousel post, which falls through to gallery-dl."""
        try:
            os.makedirs(outdir, exist_ok=True)
            before = set(os.listdir(outdir))
            ok, message, no_video = self._download_ytdlp(
                url, outdir, fmt, cookies, progress_cb)
            if ok:
                return True, message
            if not no_video:
                return False, message
            return self._download_gallery(url, outdir, before, cookies, progress_cb)
        except InterruptedError:
            return False, "cancelled"
        except Exception as e:
            return False, f"instagram download failed: {e}"

    def _download_ytdlp(self, url, outdir, fmt, cookies, progress_cb):
        """Streamed yt-dlp download. Returns (ok, message, no_video):
        no_video is True only when yt-dlp refused the post as a photo
        post, which is the gallery-dl fallthrough signal."""
        cmd = ["yt-dlp", "--newline",
               "-o", os.path.join(outdir, "%(title)s.%(ext)s"),
               "-f", fmt or "best",
               "--socket-timeout", "30", "--continue",
               "--retries", "10", "--fragment-retries", "10",
               "--concurrent-fragments", "4"]
        if cookies:
            cmd += ["--cookies", str(cookies)]
        cmd += impersonation.cli_args()
        if shutil.which("node"):
            cmd += ["--js-runtimes", "node"]
        cmd += [url]

        def _line(line):
            if progress_cb:
                pct, speed, downloaded, total = _parse_progress(line)
                if pct is not None or downloaded is not None:
                    progress_cb(pct, speed, None, downloaded, total)

        rc, lines, timed_out = _run_streaming(cmd, timeout=900, line_cb=_line)
        if timed_out:
            return False, "instagram download failed: yt-dlp timed out after 900 seconds", False
        if rc == 0:
            return True, "Downloaded", False
        no_video = any(_NO_VIDEO_RE.search(l) for l in lines)
        err_line = next((l for l in reversed(lines) if "ERROR" in l),
                        lines[-1] if lines else "see logs")
        return False, f"yt-dlp failed: {err_line[:200]}", no_video

    def _download_gallery(self, url, outdir, before, cookies, progress_cb):
        """gallery-dl leg for photo/carousel posts. Downloads into
        category subdirs, which are flattened into outdir afterwards so
        the server's upload pass (top-level scan) picks up every photo.
        Progress is reported as a file count — gallery-dl emits no
        percentages. Failures surface gallery-dl's own error line."""
        gallery_dl = _gallery_dl_bin()
        if not gallery_dl:
            return False, ("instagram photo posts need gallery-dl, "
                           "which is not installed on this server")
        cmd = [gallery_dl, "-d", outdir]
        if cookies and os.path.exists(str(cookies)):
            cmd += ["--cookies", str(cookies)]
        cmd += [url]

        before_paths = {
            os.path.join(root, fn)
            for root, _dirs, files in os.walk(outdir)
            for fn in files
        }
        seen = {"count": 0}

        def _gallery_line(_line):
            count = sum(
                1
                for root, _dirs, files in os.walk(outdir)
                for fn in files
                if os.path.join(root, fn) not in before_paths
            )
            if count != seen["count"]:
                seen["count"] = count
                if progress_cb:
                    progress_cb(0.0, f"{count} file(s)", None)

        _rc, lines, timed_out = _run_streaming(
            cmd, timeout=900, line_cb=_gallery_line)
        if timed_out:
            return False, ("instagram photo download failed: "
                           "gallery-dl timed out after 900 seconds")
        for root, dirs, files in list(os.walk(outdir, topdown=False)):
            for fn in files:
                src = os.path.join(root, fn)
                if root != outdir:
                    os.replace(src, os.path.join(outdir, fn))
            if root != outdir and not os.listdir(root):
                os.rmdir(root)

        new_files = sorted(f for f in os.listdir(outdir) if f not in before)
        if new_files:
            if progress_cb:
                progress_cb(100.0, f"{len(new_files)} file(s)", None)
            names = ", ".join(new_files[:3])
            more = f" (+{len(new_files)-3} more)" if len(new_files) > 3 else ""
            return True, f"downloaded {len(new_files)} photo(s) via gallery-dl: {names}{more}"
        err_line = next((l for l in reversed(lines) if "ERROR" in l.upper()),
                        lines[-1] if lines else "no content")
        return False, f"gallery-dl failed: {err_line[:200]}"
