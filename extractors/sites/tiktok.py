import re
import subprocess
from typing import Dict, Optional, Any, Tuple

from .. import impersonation
from ..base import BaseExtractor, ExtractorInfo


class TikTokExtractor(BaseExtractor):

    info = ExtractorInfo(
        name="tiktok",
        domains=[
            "tiktok.com", "www.tiktok.com", "m.tiktok.com", "vt.tiktok.com",
            "t.tiktok.com", "vm.tiktok.com",
        ],
        requires_auth=False,
        supports_playlists=False,
        description="TikTok video & photo extractor",
    )

    def can_extract(self, url: str) -> bool:
        u = url.lower()
        for domain in self.info.domains:
            if domain in u:
                return True
        return False

    def extract_info(self, url: str, cookies_path: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        try:
            import yt_dlp
        except ImportError:
            pass

        try:
            import yt_dlp
        except ImportError:
            return {"error": "yt-dlp not installed", "formats": []}

        try:
            ydl_opts = {
                "skip_download": True,
                "quiet": True,
                "no_warnings": True,
            }
            if cookies_path:
                ydl_opts["cookiefile"] = cookies_path

            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)

            return {
                "title": info.get("title", "TikTok Video"),
                "description": info.get("description", ""),
                "formats": self._normalize_formats(info.get("formats", [])),
                "uploader": info.get("creator", ""),
                "duration": info.get("duration", 0),
            }
        except Exception as e:
            return {"error": str(e), "formats": []}

    def _normalize_formats(self, formats: list) -> list:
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
        return "best"

    def _parse_progress(self, line):
        m = re.search(r"[\[]?\s*([\d.]+)\s*%[\]]?", line)
        pct = float(m.group(1)) if m else None
        speed = None
        ms = re.search(r"at\s+([\d.]+[A-Za-z]*/s)", line)
        if ms:
            speed = ms.group(1).strip()
        return pct, speed

    def _resolve_url(self, url: str) -> str:
        import urllib.request
        try:
            req = urllib.request.Request(
                url, method="HEAD",
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                                       "Chrome/120.0 Safari/537.36"},
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.geturl()
        except Exception:
            return url

    def download(self, url: str, outdir: str, fmt: str = "best",
                 cookies_path: Optional[str] = None,
                 progress_cb=None, **kwargs) -> Tuple[bool, str]:
        import os
        resolved = self._resolve_url(url)
        if "/photo/" in resolved or "/photo?" in resolved:
            return self._download_photos(resolved, outdir, cookies_path, progress_cb)

        outtpl = os.path.join(outdir, "%(title)s.%(ext)s")
        cmd = ["yt-dlp", "--newline", "-o", outtpl, "-f", fmt or "best",
               "--socket-timeout", "30", "--no-playlist"]
        cmd += impersonation.cli_args()
        if cookies_path:
            cmd += ["--cookies", str(cookies_path)]
        cmd += [url]

        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1,
            )
            err_line = None
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                pct, speed = self._parse_progress(line)
                if pct is not None and progress_cb:
                    progress_cb(pct, speed, None)
                if "ERROR:" in line:
                    err_line = line
            proc.wait(timeout=600)
            if proc.returncode != 0:
                if "Unsupported URL" in (err_line or "") and "/photo/" in (resolved or url):
                    return self._download_photos(resolved or url, outdir, cookies_path, progress_cb)
                return False, f"yt-dlp failed: {(err_line or 'see logs')[:200]}"
            return True, "Downloaded"
        except subprocess.TimeoutExpired:
            return False, "yt-dlp download timed out after 10 minutes"
        except FileNotFoundError:
            return False, "yt-dlp not found on PATH"
        except Exception as e:
            return False, f"yt-dlp failed: {e}"

    def _download_photos(self, url: str, outdir: str, cookies_path, progress_cb) -> Tuple[bool, str]:
        import os
        import json
        import urllib.request

        os.makedirs(outdir, exist_ok=True)
        headers = {
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
            "Accept": "text/html,application/xhtml+xml",
            "Referer": "https://www.tiktok.com/",
        }
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=30) as resp:
                html = resp.read().decode("utf-8", "ignore")
        except Exception as e:
            return False, f"Could not load TikTok photo page: {e}"

        m = re.search(r'UNIVERSAL_DATA_FOR_REHYDRATION[^>]*>\s*(\{.*?\})\s*</script>', html, re.S)
        if not m:
            return False, "Could not find TikTok page data (login wall or blocked region)"
        try:
            data = json.loads(m.group(1))
        except Exception:
            return False, "Could not parse TikTok page data"

        image_urls = []

        def walk(o):
            if isinstance(o, dict):
                for v in o.values():
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)
            elif isinstance(o, str):
                low = o.lower()
                if ("p16" in low or "byteimg" in low or "tiktokcdn" in low or "muscdn" in low) \
                        and ("webp" in low or "jpeg" in low or "jpg" in low or "png" in low):
                    if o not in image_urls:
                        image_urls.append(o)

        walk(data)

        if not image_urls:
            return False, "No images found in this TikTok photo post"

        saved = 0
        last_err = None
        total = len(image_urls)
        for i, img in enumerate(image_urls, 1):
            try:
                img_req = urllib.request.Request(img, headers=headers)
                with urllib.request.urlopen(img_req, timeout=30) as r:
                    blob = r.read()
                ext = "webp" if "webp" in img.lower() else "jpg"
                fname = os.path.join(outdir, f"tiktok_photo_{i}.{ext}")
                with open(fname, "wb") as f:
                    f.write(blob)
                saved += 1
                if progress_cb:
                    progress_cb(round(100.0 * i / total, 1), None, None)
            except Exception as e:
                last_err = str(e)
        if saved == 0:
            return False, (f"TikTok image CDN unreachable from this server "
                           f"(last error: {last_err}). Download in a normal browser instead.")
        return True, f"Downloaded {saved}/{total} photo(s)"
