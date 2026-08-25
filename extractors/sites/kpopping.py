"""Kpopping.com extractor plugin.

Kpopping /kpics/ pages are Next.js photo-album galleries (no video).
yt-dlp reports "Unsupported URL" because there is nothing for its generic
extractor to grab. The album image list is embedded server-side in the RSC
flight payload (`self.__next_f.push`), pointing at a public Cloudflare R2
bucket (`pub-*.r2.dev`). This plugin scrapes the `albumImages` entries
(src + sortOrder) and downloads each full-resolution image with curl,
numbering files by sortOrder so the gallery order is preserved.
"""
import os
import re
import html as htmllib
import logging
import subprocess
import urllib.request

from ..base import BaseExtractor, ExtractorInfo

logger = logging.getLogger(__name__)

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

# albumImages entries look like (inside the escaped RSC payload):
#   \"src\":\"https://pub-<id>.r2.dev/kpics/<...>.jpg\",\"sortOrder\":N
_PAIR_RE = re.compile(
    r'src\\?"\s*:\s*\\?"(https://pub-[a-z0-9]+\.r2\.dev/kpics/[^"\\\s]+?)\\?'
    r'"\s*,\s*\\?"sortOrder\\?"\s*:\s*(\d+)'
)


def _fetch_html(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def resolve_album(url: str):
    """Return [(direct_image_url, sortOrder), ...] sorted by sortOrder."""
    html = _fetch_html(url)
    pairs = _PAIR_RE.findall(html)
    seen = {}
    for src, order in pairs:
        src = htmllib.unescape(src)
        if src not in seen or int(order) < seen[src]:
            seen[src] = int(order)
    return sorted(((src, int(order)) for src, order in seen.items()), key=lambda kv: kv[1])


class KpoppingExtractor(BaseExtractor):
    info = ExtractorInfo(
        name="kpopping",
        domains=["kpopping.com", "www.kpopping.com"],
        requires_auth=False,
        supports_playlists=False,
        supports_live=False,
        description="Kpopping kpics photo-album downloader (scrapes RSC payload -> R2 images)",
    )

    def can_extract(self, url: str) -> bool:
        return "kpopping.com" in url.lower()

    def get_default_format(self) -> str:
        return "best"

    def extract_info(self, url: str, cookies_path=None, **kwargs):
        try:
            album = resolve_album(url)
            if not album:
                return {"error": "no albumImages found in page payload", "extractor": "kpopping"}
            return {
                "url": url,
                "title": (url.rsplit("/", 1)[-1] or "kpopping"),
                "extractor": "kpopping",
                "entries": [{"url": u, "sort": o} for u, o in album],
                "direct_url": album[0][0],
                "count": len(album),
            }
        except Exception as e:
            logger.error(f"kpopping resolve failed: {e}")
            return {"error": str(e), "extractor": "kpopping"}

    def download(self, url: str, outdir: str, fmt: str = "best",
                 cookies=None, progress_cb=None, **kwargs):
        """Download every album image into outdir/<slug>-<sortOrder>.<ext> via curl."""
        try:
            album = resolve_album(url)
            if not album:
                return False, "kpopping: no albumImages found in page payload"

            slug = re.sub(r"[^A-Za-z0-9._-]", "_", url.rsplit("/", 1)[-1].split("?")[0]) or "kpopping"
            os.makedirs(outdir, exist_ok=True)
            total = len(album)
            ok = 0
            last_err = ""

            for idx, (img_url, order) in enumerate(album):
                if progress_cb:
                    try:
                        progress_cb(idx / total * 100.0, f"{idx}/{total}", None)
                    except InterruptedError:
                        raise
                ext = os.path.splitext(img_url.split("?")[0])[1].lower() or ".jpg"
                fname = f"{slug}-{order:02d}{ext}"
                dest = os.path.join(outdir, fname)
                cmd = [
                    "curl", "-sSL", "--fail", "--retry", "3", "--retry-all-errors",
                    "-A", UA, "-e", url, img_url, "-o", dest, "--max-time", "120",
                ]
                r = subprocess.run(cmd, capture_output=True, text=True)
                size = os.path.getsize(dest) if os.path.exists(dest) else 0
                if r.returncode == 0 and size > 0:
                    ok += 1
                else:
                    last_err = (r.stderr or r.stdout or "curl failed").strip()[:200]

            if progress_cb:
                progress_cb(100.0, f"{total}/{total}", None)

            if ok == total:
                return True, f"downloaded {ok}/{total} kpopping images"
            if ok > 0:
                return True, f"downloaded {ok}/{total} kpopping images (last error: {last_err})"
            return False, f"kpopping download failed: {last_err}"
        except InterruptedError:
            raise
        except Exception as e:
            return False, f"kpopping download failed: {e}"
