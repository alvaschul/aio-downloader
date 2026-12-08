"""Pinterest extractor plugin for AIO Downloader.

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
import threading
import time

from .. import impersonation
from ..base import BaseExtractor, ExtractorInfo

logger = logging.getLogger(__name__)

GALLERY_DL = "/root/.local/bin/gallery-dl"


def _parse_progress(line):
    """Parse a yt-dlp ``[download]`` line into (percent|None, speed|None)."""
    if "[download]" not in line or "%" not in line:
        return None, None
    pct_match = re.search(r"([\d.]+)\s*%", line)
    pct = float(pct_match.group(1)) if pct_match else None
    speed_match = re.search(r"\bat\s+([\d.]+[A-Za-z]*/s)", line)
    return pct, (speed_match.group(1) if speed_match else None)


def _run_streaming(command, timeout=900, line_cb=None):
    """Run a command streaming merged output line by line.

    Returns (returncode, lines, timed_out). A watchdog enforces the overall
    timeout even if the child goes silent. InterruptedError raised by
    line_cb (the server's cancel signal, via progress_cb) kills the child
    and propagates.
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
    lines = []
    try:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            lines.append(line)
            if len(lines) > 500:
                del lines[:250]
            if line_cb:
                line_cb(line)
        proc.wait()
    except InterruptedError:
        proc.kill()
        proc.wait()
        raise
    timed_out = proc.returncode != 0 and time.monotonic() >= deadline
    return proc.returncode, lines, timed_out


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
            #    Streamed (not capture_output) so the cancel signal carried
            #    by progress_cb stays live during the run; gallery-dl emits
            #    no percentages, so progress is reported as a file count.
            before = set(os.listdir(outdir))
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

            _grc, _glines, g_timed_out = _run_streaming(
                [GALLERY_DL, "-d", outdir, target],
                timeout=900,
                line_cb=_gallery_line,
            )
            if g_timed_out:
                return False, "pinterest download failed: gallery-dl timed out after 900 seconds"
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

            # 3. No image assets -> try as a video pin via yt-dlp, streamed
            #    so progress and cancel work like the plain yt-dlp path.
            def _video_line(line):
                if progress_cb:
                    pct, speed = _parse_progress(line)
                    if pct is not None:
                        progress_cb(pct, speed, None)

            v_rc, v_lines, v_timed_out = _run_streaming(
                ["yt-dlp", "--newline", "-o", os.path.join(outdir, "%(title)s.%(ext)s")]
                + impersonation.cli_args() + [target],
                timeout=900,
                line_cb=_video_line,
            )
            if v_timed_out:
                return False, "pinterest download failed: yt-dlp timed out after 900 seconds"
            vids = [f for f in os.listdir(outdir) if f not in before]
            if v_rc == 0 and vids:
                return True, "downloaded video pin via yt-dlp"
            real = next((l for l in v_lines if "ERROR" in l.upper()), v_lines[-1] if v_lines else "no content")
            return False, str(real)[:200]
        except InterruptedError:
            return False, "cancelled"
        except Exception as e:
            return False, f"pinterest download failed: {e}"
