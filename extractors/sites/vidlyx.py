import html
import json
import logging
import os
import re
from http.cookiejar import CookieJar
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse
from urllib.request import HTTPCookieProcessor, Request, build_opener

from .. import impersonation
from ..base import BaseExtractor, ExtractorInfo
from ._videq import _run_ytdlp_streaming, supported_host

logger = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DOMAINS = ("vidlyx.space", "vidlyx.com")


def _video_id(url: str) -> Optional[str]:
    parsed = urlparse(url)
    values = parse_qs(parsed.query).get("id")
    if values and re.fullmatch(r"[A-Za-z0-9_-]+", values[0]):
        return values[0]
    return None


def _fetch(opener, url: str, referer: Optional[str] = None) -> Tuple[str, str]:
    headers = {"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"}
    if referer:
        headers["Referer"] = referer
    with opener.open(Request(url, headers=headers), timeout=30) as response:
        return response.geturl(), response.read().decode("utf-8", errors="ignore")


def _parse_embed(page_html: str) -> str:
    match = re.search(
        r"<iframe[^>]+\bsrc\s*=\s*['\"](https://api\.tvid\.app/embed/[^'\"]+)",
        page_html,
        re.IGNORECASE,
    )
    if not match:
        raise RuntimeError("vidlyx player embed was not found")
    return html.unescape(match.group(1))


def _parse_bootstrap(embed_html: str) -> Dict[str, Any]:
    match = re.search(
        r"window\.__VX_BOOTSTRAP_VIDEO__\s*=\s*(\{.*?\});",
        embed_html,
        re.DOTALL,
    )
    if not match:
        raise RuntimeError("vidlyx playback data was not found")
    data = json.loads(match.group(1))
    if not data.get("direct_url"):
        raise RuntimeError("vidlyx stream url was not found")
    return data


def resolve_video(url: str) -> Tuple[str, str, str, Optional[float]]:
    if not _video_id(url):
        raise RuntimeError(
            "vidlyx link has no video id; paste the open.php?id=... link, "
            "the /convert page alone does not identify a video"
        )
    opener = build_opener(HTTPCookieProcessor(CookieJar()))
    page_url, page_html = _fetch(opener, url)
    iframe_url = _parse_embed(page_html)
    _, embed_html = _fetch(opener, iframe_url, referer=page_url)
    data = _parse_bootstrap(embed_html)
    title = str(data.get("title") or "Video").strip() or "Video"
    duration = data.get("duration")
    return data["direct_url"], title, iframe_url, duration


class VidlyxExtractor(BaseExtractor):
    info = ExtractorInfo(
        name="vidlyx",
        domains=list(DOMAINS),
        description="vidlyx.space embed-host resolver",
    )

    def can_extract(self, url: str) -> bool:
        if not supported_host(url, DOMAINS):
            return False
        path = urlparse(url).path.rstrip("/")
        return path in ("/open.php", "/convert")

    def extract_info(self, url: str, cookies_path: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        try:
            direct_url, title, _, duration = resolve_video(url)
            return {
                "url": url,
                "title": title,
                "duration": duration,
                "extractor": self.info.name,
                "direct_url": direct_url,
                "formats": [{"format_id": "direct", "url": direct_url, "ext": "mp4"}],
            }
        except Exception as exc:
            return {"error": str(exc), "extractor": self.info.name}

    def download(self, url: str, outdir: str, fmt: str = "best", cookies_path=None, **kwargs):
        progress_cb = kwargs.get("progress_cb")
        try:
            direct_url, title, iframe_url, _ = resolve_video(url)
            os.makedirs(outdir, exist_ok=True)
            stem = _video_id(url) or re.sub(r"[^A-Za-z0-9._-]+", "_", title).strip("._") or "video"
            output = os.path.join(outdir, f"{stem}.%(ext)s")
            command = [
                "yt-dlp", "--newline", "--no-playlist", "-o", output,
                "-f", fmt or "best", "--socket-timeout", "30",
                "--referer", iframe_url, "--user-agent", USER_AGENT,
            ] + impersonation.cli_args() + [direct_url]
            try:
                returncode, tail, timed_out, _dl, last_total = _run_ytdlp_streaming(
                    command, progress_cb, timeout=900
                )
            except InterruptedError:
                return False, "cancelled"
            if timed_out:
                return False, "vidlyx resolver failed: yt-dlp timed out after 900 seconds"
            if returncode != 0:
                return False, (tail or "yt-dlp failed")[:240]
            if progress_cb:
                progress_cb(100.0, "downloaded", None, last_total, last_total)
            return True, f"downloaded {stem}"
        except InterruptedError:
            raise
        except Exception as exc:
            logger.warning("vidlyx resolver failed: %s", exc)
            return False, f"vidlyx resolver failed: {exc}"
