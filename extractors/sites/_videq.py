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
from typing import Dict, Optional, Tuple
from urllib.parse import urljoin, urlparse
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


def download_resolved(url: str, outdir: str, fmt: str = "best", progress_cb=None) -> Tuple[bool, str]:
    """Resolve a page and download its direct source with yt-dlp."""
    try:
        direct_url, title, _ = resolve_video(url)
        os.makedirs(outdir, exist_ok=True)
        # Use the source page id for a stable, filesystem-safe output name.
        match = re.search(r"/d/([A-Za-z0-9_-]+)", url)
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
            "--referer", referer, direct_url,
        ]
        result = subprocess.run(command, capture_output=True, text=True, timeout=900)
        if result.returncode != 0:
            lines = ((result.stderr or "") + (result.stdout or "")).strip().splitlines()
            return False, (lines[-1] if lines else "yt-dlp failed")[:240]
        if progress_cb:
            progress_cb(100.0, "downloaded", None)
        return True, f"downloaded {stem}"
    except InterruptedError:
        raise
    except Exception as exc:
        logger.warning("video resolver failed: %s", exc)
        return False, f"video resolver failed: {exc}"


def supported_host(url: str, domains: tuple[str, ...]) -> bool:
    host = (urlparse(url).hostname or "").lower().rstrip(".")
    return any(host == domain or host.endswith("." + domain) for domain in domains)
