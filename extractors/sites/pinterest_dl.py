"""Pinterest extractor plugin for termux-video-tools.

pin.it shortlinks + pinterest.com pins. yt-dlp only handles VIDEO pins and
fails with "No video formats found" on image pins. Resolution chain:

1. pin.it/<code> -> pin id: run yt-dlp once and regex the id out of its
   error/verbose output ("[Pinterest] <id>:"). yt-dlp's session handling gets
   the real /sent/?invite_code= redirect that plain curl never sees (server
   returns pinterest.com home for datacenter IPs).
2. pinterest.com/pin/<id> -> image: gallery-dl downloads the best asset
   (/originals/ full-res JPEG). Works for single pins and multi-image pins.
3. If gallery-dl yields nothing the pin is likely a real video -> yt-dlp.
"""
import os
import re
import logging
import subprocess

from ..base import BaseExtractor, ExtractorInfo

logger = logging.getLogger(__name__)

GALLERY_DL = "/root/.local/bin/gallery-dl"


class PinterestExtractor(BaseExtractor):
    info = ExtractorInfo(
        name="pinterest",
        domains=["pinterest.com", "pin.it"],
        requires_auth=False,
        supports_playlists=False,
        supports_live=False,
        description="Pinterest pin downloader (images via gallery-dl /originals/, videos via yt-dlp)",
    )

    def can_extract(self, url: str) -> bool:
        u = url.lower()
        return "pin.it/" in u or "pinterest.com/pin/" in u

    def get_default_format(self) -> str:
        return "best"

    @staticmethod
    def _resolve_pin_id(url: str) -> str | None:
        """Direct pin URLs carry the id; shortcodes need a yt-dlp probe."""
        m = re.search(r"/pin/(?:[\w-]+--)?(\d{10,})", url)
        if m:
            return m.group(1)
        try:
            r = subprocess.run(
                ["yt-dlp", "--verbose", "--skip-download", url],
                capture_output=True, text=True, timeout=90,
            )
            err = (r.stderr or "") + (r.stdout or "")
            m = re.search(r"\[Pinterest\] (\d{10,}):", err) or re.search(r"/pin/(\d{10,})/", err)
            return m.group(1) if m else None
        except Exception as e:
            logger.warning(f"pinterest shortcode resolve failed: {e}")
            return None

    def extract_info(self, url: str, cookies_path=None, **kwargs):
        try:
            pin_id = self._resolve_pin_id(url)
            if not pin_id:
                return {"error": "could not resolve pin id", "extractor": "pinterest"}
            return {
                "url": url,
                "title": f"pin_{pin_id}",
                "extractor": "pinterest",
                "direct_url": f"https://www.pinterest.com/pin/{pin_id}/",
            }
        except Exception as e:
            logger.error(f"pinterest resolve failed: {e}")
            return {"error": str(e), "extractor": "pinterest"}

    def download(self, url: str, outdir: str, fmt: str = "best",
                 cookies=None, progress_cb=None, **kwargs):
        """gallery-dl first (images, /originals/ quality); video fallback yt-dlp."""
        try:
            os.makedirs(outdir, exist_ok=True)

            # 1. Resolve to a canonical pin id (needed because gallery-dl
            #    cannot expand pin.it shortcodes from datacenter IPs).
            pin_id = self._resolve_pin_id(url)
            target = (f"https://www.pinterest.com/pin/{pin_id}/" if pin_id else url)

            # 2. Download with gallery-dl, flatten its nested output dirs.
            before = set(os.listdir(outdir))
            r = subprocess.run(
                [GALLERY_DL, "-d", outdir, target],
                capture_output=True, text=True, timeout=900,
            )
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
                return True, f"downloaded via gallery-dl: {names}{more}"

            # 3. No image assets -> try as a video pin via yt-dlp.
            r2 = subprocess.run(
                ["yt-dlp", "--newline", "-o", os.path.join(outdir, "%(title)s.%(ext)s"), target],
                capture_output=True, text=True, timeout=900,
            )
            vids = [f for f in os.listdir(outdir) if f not in before]
            if r2.returncode == 0 and vids:
                return True, "downloaded video pin via yt-dlp"
            err = ((r2.stderr or "") + (r.stdout or "")).strip().splitlines()
            real = next((l for l in err if "ERROR" in l.upper()), err[-1] if err else "no content")
            return False, str(real)[:200]
        except Exception as e:
            return False, f"pinterest download failed: {e}"
