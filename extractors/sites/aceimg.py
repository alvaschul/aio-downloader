import logging
import os
import re
import time
from typing import Any, Dict, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, unquote, urlparse
from urllib.request import Request, urlopen

from ..base import BaseExtractor, ExtractorInfo
from ._videq import supported_host

logger = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

MEDIA_EXTENSIONS = frozenset(
    "jpg jpeg png gif bmp webp tiff tif heic avif "
    "mp4 webm ogv mov avi mkv".split()
)

_FILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]+\.([A-Za-z0-9]+)$")
_VIEWER_PATHS = frozenset({"/upload", "/upload/", "/v", "/v/", "/u", "/u/"})
_CHUNK = 256 * 1024
_TIMEOUT = 900


def _file_id_from_name(name: str) -> Optional[str]:
    match = _FILE_ID_RE.match(name or "")
    if match and match.group(1).lower() in MEDIA_EXTENSIONS:
        return name
    return None


def resolve_file(url: str) -> Tuple[str, str]:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    path = unquote(parsed.path or "")

    if host == "aaceimg.com" or host.endswith(".aaceimg.com"):
        name = path.lstrip("/")
        if name.startswith("videos/"):
            name = name[len("videos/"):]
        file_id = _file_id_from_name(name)
        if file_id and "/" not in file_id:
            return file_id, f"https://{host}/videos/{file_id}"
        raise RuntimeError("aaceimg link does not name a media file")

    if host.startswith("cdn"):
        file_id = _file_id_from_name(path.lstrip("/"))
        if file_id and "/" not in file_id:
            return file_id, f"{parsed.scheme}://{parsed.netloc}/{file_id}"
        raise RuntimeError("aceimg CDN link does not name a media file")

    if path in _VIEWER_PATHS:
        values = parse_qs(parsed.query).get("f")
        file_id = _file_id_from_name(values[0] if values else "")
        if file_id:
            return file_id, f"https://cdn.aceimg.com/{file_id}"
        raise RuntimeError("aceimg viewer link is missing its file parameter")

    file_id = _file_id_from_name(path.lstrip("/"))
    if file_id and "/" not in file_id:
        return file_id, f"https://cdn.aceimg.com/{file_id}"
    raise RuntimeError("unsupported aceimg link shape")


def _format_speed(bytes_per_sec: float) -> str:
    for unit in ("B/s", "KiB/s", "MiB/s", "GiB/s"):
        if bytes_per_sec < 1024 or unit == "GiB/s":
            return f"{bytes_per_sec:.2f}{unit}"
        bytes_per_sec /= 1024
    return f"{bytes_per_sec:.2f}GiB/s"


def download_file(url: str, outdir: str, progress_cb=None) -> Tuple[bool, str]:
    try:
        file_id, direct_url = resolve_file(url)
    except Exception as exc:
        return False, f"aceimg resolver failed: {exc}"
    os.makedirs(outdir, exist_ok=True)
    dest = os.path.join(outdir, file_id)
    request = Request(direct_url, headers={"User-Agent": USER_AGENT, "Referer": url, "Accept": "*/*"})
    downloaded = 0
    total: Optional[int] = None
    started = time.monotonic()
    last_cb = 0.0
    try:
        with urlopen(request, timeout=30) as response:
            length = response.headers.get("Content-Length")
            if length and length.isdigit():
                total = int(length)
            with open(dest, "wb") as fh:
                while True:
                    if time.monotonic() - started > _TIMEOUT:
                        fh.close()
                        os.remove(dest)
                        return False, "aceimg download failed: timed out after 900 seconds"
                    chunk = response.read(_CHUNK)
                    if not chunk:
                        break
                    fh.write(chunk)
                    downloaded += len(chunk)
                    if progress_cb:
                        now = time.monotonic()
                        if now - last_cb >= 0.25 or (total and downloaded >= total):
                            last_cb = now
                            elapsed = max(now - started, 0.001)
                            pct = (downloaded * 100.0 / total) if total else None
                            progress_cb(
                                pct,
                                _format_speed(downloaded / elapsed),
                                None,
                                downloaded,
                                total,
                            )
    except InterruptedError:
        try:
            os.remove(dest)
        except OSError:
            pass
        return False, "cancelled"
    except HTTPError as exc:
        try:
            os.remove(dest)
        except OSError:
            pass
        if exc.code == 404:
            return False, "aceimg download failed: file not found (HTTP 404)"
        if exc.code == 403:
            return False, ("aceimg download failed: HTTP 403 — CDN blocks "
                           "this server's IP (hotlink/datacenter protection); "
                           "the file exists, download it in a normal browser")
        return False, f"aceimg download failed: HTTP {exc.code}"
    except (URLError, OSError) as exc:
        try:
            os.remove(dest)
        except OSError:
            pass
        return False, f"aceimg download failed: {exc}"
    if total is not None and downloaded != total:
        try:
            os.remove(dest)
        except OSError:
            pass
        return False, "aceimg download failed: incomplete transfer (size mismatch)"
    if progress_cb:
        progress_cb(100.0, "downloaded", None, downloaded, total or downloaded)
    return True, f"downloaded {file_id}"


class AceimgExtractor(BaseExtractor):
    info = ExtractorInfo(
        name="aceimg",
        domains=["aceimg.com", "aaceimg.com"],
        description="aceimg.com file-share resolver (CDN direct files + viewer links)",
    )

    def can_extract(self, url: str) -> bool:
        if not supported_host(url, ("aceimg.com", "aaceimg.com")):
            return False
        try:
            resolve_file(url)
            return True
        except Exception:
            return False

    def extract_info(self, url: str, cookies_path: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        try:
            file_id, direct_url = resolve_file(url)
            ext = file_id.rsplit(".", 1)[-1].lower()
            return {
                "url": url,
                "title": file_id,
                "extractor": self.info.name,
                "direct_url": direct_url,
                "formats": [{"format_id": "direct", "url": direct_url, "ext": ext}],
            }
        except Exception as exc:
            return {"error": str(exc), "extractor": self.info.name}

    def download(self, url: str, outdir: str, fmt: str = "best", cookies_path=None, **kwargs):
        return download_file(url, outdir, kwargs.get("progress_cb"))
