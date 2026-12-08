"""Shared resolver for the vidovr.com/jwplyr.com video hosts.

Both hosts expose the same lightweight embed chain.  This module only follows
the links returned by the site itself; it does not attempt to bypass bot
checks, authentication, or access controls.
"""

import html
import logging
import os
import re
import subprocess
import threading
import time
from typing import Dict, Optional, Tuple
from urllib.parse import urljoin, urlparse

from .. import impersonation
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)


def _fetch_html(url: str, referer: Optional[str] = None) -> str:
    headers = {"User-Agent": USER_AGENT}
    if referer:
        headers["Referer"] = referer
    request = Request(url, headers=headers)
    with urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8", errors="ignore")


def _decode_url(value: str) -> str:
    """Normalize HTML and JavaScript escaping used in embedded URLs."""
    value = html.unescape(value)
    return value.replace(r"\u0026", "&").replace(r"\u003D", "=")


def _extract_iframe_url(page_url: str, page_html: str) -> str:
    patterns = (
        r"<iframe[^>]+\bsrc\s*=\s*['\"]([^'\"]+)",
        r"\b(?:var|let|const)\s+SRC\s*=\s*['\"]([^'\"]+)",
        r"getElementById\([^)]*videq_iframe[^)]*\)\s*\.src\s*=\s*['\"]([^'\"]+)",
    )
    match = next(
        (candidate for pattern in patterns
         if (candidate := re.search(pattern, page_html, re.IGNORECASE))),
        None,
    )
    if not match:
        raise RuntimeError("video embed iframe was not found")
    return urljoin(page_url, _decode_url(match.group(1)))


def _extract_stream_page(iframe_html: str) -> str:
    # The player page emits playerPath as a JS string.  Keep a generic
    # stream.php fallback for minor template changes.
    match = re.search(r"\bplayerPath\s*=\s*['\"]([^'\"]+)", iframe_html)
    if not match:
        match = re.search(r"https?://[^\"'<>\s]+/stream\.php\?[^\"'<>\s]+", iframe_html)
        if not match:
            raise RuntimeError("video stream page was not found")
        return _decode_url(match.group(0))
    return _decode_url(match.group(1))


def _extract_direct_url(stream_html: str) -> str:
    # The source is intentionally extension-less on these hosts, so do not
    # require .mp4/.m3u8 in the match.
    match = re.search(
        r"<(?:source|video)\b[^>]*\bsrc\s*=\s*['\"]([^'\"]+)",
        stream_html,
        re.IGNORECASE,
    )
    if not match:
        raise RuntimeError("direct video source was not found")
    return _decode_url(match.group(1))


def resolve_video(url: str) -> Tuple[str, str, str]:
    """Return ``(direct_url, title, iframe_url)`` for a supported page."""
    page_html = _fetch_html(url)
    iframe_url = _extract_iframe_url(url, page_html)
    iframe_html = _fetch_html(iframe_url, referer=url)
    stream_url = _extract_stream_page(iframe_html)
    stream_html = _fetch_html(stream_url, referer=iframe_url)
    direct_url = _extract_direct_url(stream_html)

    title_match = re.search(r"<title[^>]*>(.*?)</title>", stream_html, re.IGNORECASE | re.DOTALL)
    if not title_match:
        title_match = re.search(r"<title[^>]*>(.*?)</title>", page_html, re.IGNORECASE | re.DOTALL)
    title = html.unescape(re.sub(r"\s+", " ", title_match.group(1)).strip()) if title_match else "Video"
    return direct_url, title, iframe_url


_PROGRESS_PCT_RE = re.compile(r"([\d.]+)\s*%")
_PROGRESS_SPEED_RE = re.compile(r"\bat\s+([\d.]+[A-Za-z]*/s)")
_PROGRESS_TOTAL_RE = re.compile(r"\bof\s+~?\s*([\d.]+)\s*(B|KiB|MiB|GiB|TiB)")
_PROGRESS_LEAD_RE = re.compile(r"\[download\]\s+([\d.]+)\s*(B|KiB|MiB|GiB|TiB)")
_SIZE_UNIT_BYTES = {"B": 1, "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3, "TiB": 1024 ** 4}


def _size_value_to_bytes(num: str, unit: str) -> Optional[int]:
    """'927.65' + 'MiB' -> byte count (yt-dlp sizes are 1024-based)."""
    try:
        return int(float(num) * _SIZE_UNIT_BYTES[unit])
    except (KeyError, ValueError):
        return None


def _parse_progress(line: str) -> Tuple[Optional[float], Optional[str], Optional[int], Optional[int]]:
    """Parse a yt-dlp ``[download]`` line.

    Returns (percent|None, speed|None, downloaded_bytes|None,
    total_bytes|None), mirroring video_server's parser. Kept local on
    purpose: importing the server's parser from an extractor would be
    circular. Percent lines carry the total (downloaded is derived);
    percent-less lines carry the downloaded-so-far size instead.
    """
    if "[download]" not in line:
        return None, None, None, None
    pct_match = _PROGRESS_PCT_RE.search(line)
    pct = float(pct_match.group(1)) if pct_match else None
    speed_match = _PROGRESS_SPEED_RE.search(line)
    speed = speed_match.group(1) if speed_match else None
    downloaded = None
    total = None
    total_match = _PROGRESS_TOTAL_RE.search(line)
    if total_match:
        total = _size_value_to_bytes(total_match.group(1), total_match.group(2))
    if total is not None and pct is not None:
        downloaded = int(total * pct / 100.0)
    elif pct is None:
        lead_match = _PROGRESS_LEAD_RE.search(line)
        if lead_match:
            downloaded = _size_value_to_bytes(lead_match.group(1), lead_match.group(2))
    return pct, speed, downloaded, total


def _run_ytdlp_streaming(command, progress_cb=None, timeout: int = 900):
    """Run yt-dlp streaming its output, forwarding progress to progress_cb.

    Returns ``(returncode, last_line, timed_out, last_downloaded,
    last_total)`` — the last two are the final size figures seen, for the
    caller's completion callback.  A watchdog thread
    enforces the overall timeout even if yt-dlp goes silent.  InterruptedError
    from progress_cb (the server's cancel signal) propagates to the caller
    after the process has been killed.
    """
    proc = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    deadline = time.monotonic() + timeout

    def _watchdog():
        while proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.25)
        if proc.poll() is None:
            proc.kill()

    threading.Thread(target=_watchdog, daemon=True).start()
    last_line = ""
    last_downloaded = None
    last_total = None
    try:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            last_line = line
            if progress_cb:
                pct, speed, downloaded, total = _parse_progress(line)
                if downloaded is not None:
                    last_downloaded = downloaded
                if total is not None:
                    last_total = total
                if pct is not None or downloaded is not None:
                    progress_cb(pct, speed, None, downloaded, total)
        proc.wait()
    except InterruptedError:
        proc.kill()
        proc.wait()
        raise
    timed_out = proc.returncode != 0 and time.monotonic() >= deadline
    return proc.returncode, last_line, timed_out, last_downloaded, last_total


def download_resolved(url: str, outdir: str, fmt: str = "best", progress_cb=None) -> Tuple[bool, str]:
    """Resolve a page and download its direct source with yt-dlp."""
    try:
        direct_url, title, _ = resolve_video(url)
        os.makedirs(outdir, exist_ok=True)
        # Use the source page id for a stable, filesystem-safe output name.
        match = re.search(r"/(?:d|e)/([A-Za-z0-9_-]+)", url)
        stem = match.group(1) if match else re.sub(r"[^A-Za-z0-9._-]+", "_", title).strip("._")
        stem = stem or "video"
        output = os.path.join(outdir, f"{stem}.%(ext)s")
        # The file CDN 403s without a Referer; the direct source is embedded
        # by a player page on the watch site's own origin, so send that
        # origin as the Referer exactly as a browser would.
        parsed = urlparse(url)
        referer = f"{parsed.scheme}://{parsed.netloc}/"
        command = [
            "yt-dlp", "--newline", "--no-playlist", "-o", output,
            "-f", fmt or "best", "--socket-timeout", "30",
            "--referer", referer,
        ] + impersonation.cli_args() + [direct_url]
        try:
            returncode, tail, timed_out, _dl, last_total = _run_ytdlp_streaming(
                command, progress_cb, timeout=900
            )
        except InterruptedError:
            return False, "cancelled"
        if timed_out:
            return False, "video resolver failed: yt-dlp timed out after 900 seconds"
        if returncode != 0:
            return False, (tail or "yt-dlp failed")[:240]
        if progress_cb:
            progress_cb(100.0, "downloaded", None, last_total, last_total)
        return True, f"downloaded {stem}"
    except InterruptedError:
        raise
    except Exception as exc:
        logger.warning("video resolver failed: %s", exc)
        return False, f"video resolver failed: {exc}"


def supported_host(url: str, domains: tuple[str, ...]) -> bool:
    host = (urlparse(url).hostname or "").lower().rstrip(".")
    return any(host == domain or host.endswith("." + domain) for domain in domains)
