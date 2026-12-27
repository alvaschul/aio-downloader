import json
import os
import re
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from .. import impersonation
from ..base import BaseExtractor, ExtractorInfo

MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
    "Mobile/15E148 Safari/604.1"
)
DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
SHORT_HOSTS = frozenset({"vt.tiktok.com", "vm.tiktok.com", "t.tiktok.com"})
DETAIL_KEYS = (
    "webapp.reflow.video.detail",
    "webapp.video-detail",
    "webapp.video.detail",
    "webapp.reflow.photo.detail",
    "webapp.photo-detail",
)
IMAGE_EXTENSIONS = frozenset({"jpg", "png", "webp", "gif"})
CONTENT_TYPE_EXTENSIONS = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
}
_CHUNK = 64 * 1024


def _host(url: str) -> str:
    return (urlparse(url or "").hostname or "").lower().rstrip(".")


def _is_short_url(url: str) -> bool:
    host = _host(url)
    if host in SHORT_HOSTS:
        return True
    path = urlparse(url or "").path or ""
    return host.endswith("tiktok.com") and bool(
        re.match(r"^/t/[\w-]+/?$", path))


def _post_kind(url: str) -> Optional[str]:
    path = (urlparse(url or "").path or "").lower()
    if "/photo/" in path:
        return "photo"
    if "/video/" in path:
        return "video"
    return None


def _expected_post_id(url: str) -> Optional[str]:
    match = re.search(r"/(?:photo|video)/(\d+)", urlparse(url or "").path or "")
    return match.group(1) if match else None


def _cookie_header(cookies_path: Optional[str]) -> Optional[str]:
    if not cookies_path:
        return None
    try:
        with open(cookies_path, "r", encoding="utf-8", errors="ignore") as fh:
            lines = fh.readlines()
    except OSError:
        return None
    now = time.time()
    cookies: Dict[str, str] = {}
    for line in lines:
        line = line.rstrip("\r\n")
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        elif not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain = parts[0].strip().lstrip(".").lower()
        if domain != "tiktok.com" and not domain.endswith(".tiktok.com"):
            continue
        expiry = parts[4].strip()
        if expiry.isdigit() and int(expiry) and int(expiry) < now:
            continue
        name = parts[5].strip()
        value = "\t".join(parts[6:]).strip()
        if name:
            cookies[name] = value
    if not cookies:
        return None
    return "; ".join(f"{name}={value}" for name, value in cookies.items())


def _script_json(html: str, marker: str) -> Tuple[Any, bool]:
    match = re.search(
        r'id="' + re.escape(marker) + r'"[^>]*>(.*?)</script>',
        html or "", re.S)
    if not match:
        match = re.search(
            re.escape(marker) + r'[^>]*>(.*?)</script>', html or "", re.S)
    if not match:
        return None, False
    try:
        return json.loads(match.group(1).strip()), True
    except (ValueError, TypeError):
        return None, True


def _collect_item_structs(node: Any, found: List[Dict[str, Any]],
                          depth: int = 0) -> None:
    if depth > 40:
        return
    if isinstance(node, dict):
        item = node.get("itemStruct")
        if isinstance(item, dict) and item:
            found.append(item)
        for value in node.values():
            _collect_item_structs(value, found, depth + 1)
    elif isinstance(node, list):
        for value in node:
            _collect_item_structs(value, found, depth + 1)


def _status_error(detail: Any) -> Optional[str]:
    if not isinstance(detail, dict):
        return None
    code = detail.get("statusCode")
    if code is None:
        code = detail.get("status_code")
    try:
        code = int(code)
    except (TypeError, ValueError):
        return None
    if code == 0:
        return None
    message = str(
        detail.get("statusMessage") or detail.get("statusMsg")
        or detail.get("status_message") or "").strip()
    suffix = f": {message}" if message else ""
    return (
        f"TikTok post unavailable (statusCode {code}{suffix}) — it may be "
        "private, deleted, region-blocked, or require login; "
        "try again with cookies.txt")


def _pick_item(candidates: List[Dict[str, Any]],
               expected_id: Optional[str]) -> Optional[Dict[str, Any]]:
    usable = [item for item in candidates
              if item.get("id") or item.get("imagePost") or item.get("desc")]
    if not usable:
        return None
    if expected_id:
        for item in usable:
            if str(item.get("id") or "") == expected_id:
                return item
    return usable[0]


def _parse_item(html: str, expected_id: Optional[str] = None
                ) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    data, universal_present = _script_json(
        html, "__UNIVERSAL_DATA_FOR_REHYDRATION__")
    status_errors: List[str] = []
    if isinstance(data, dict):
        scope = data.get("__DEFAULT_SCOPE__")
        if isinstance(scope, dict):
            for key in DETAIL_KEYS:
                detail = scope.get(key)
                if not isinstance(detail, dict):
                    continue
                item_info = detail.get("itemInfo")
                item = item_info.get("itemStruct") if isinstance(
                    item_info, dict) else None
                if isinstance(item, dict) and item:
                    return item, None
                error = _status_error(detail)
                if error:
                    status_errors.append(error)
        candidates: List[Dict[str, Any]] = []
        _collect_item_structs(data, candidates)
        item = _pick_item(candidates, expected_id)
        if item:
            return item, None

    sigi, sigi_present = _script_json(html, "SIGI_STATE")
    if isinstance(sigi, dict):
        module = sigi.get("ItemModule")
        if isinstance(module, dict) and module:
            candidates = []
            if expected_id and isinstance(module.get(expected_id), dict):
                candidates.append(module[expected_id])
            candidates.extend(
                value for value in module.values() if isinstance(value, dict))
            item = _pick_item(candidates, expected_id)
            if item:
                return item, None
        error = _status_error(sigi)
        if error:
            status_errors.append(error)

    if status_errors:
        return None, status_errors[0]
    if universal_present or sigi_present:
        return None, (
            "TikTok page did not include this post (login wall, "
            "private/deleted post, or blocked region); "
            "try again with cookies.txt")
    return None, (
        "Could not find TikTok post data in the page (login wall or "
        "blocked region); try again with cookies.txt")


def _author_name(item: Dict[str, Any]) -> str:
    author = item.get("author")
    if isinstance(author, dict):
        name = author.get("uniqueId") or author.get("unique_id") or ""
    elif isinstance(author, str):
        name = author
    else:
        name = ""
    return str(name).strip().lstrip("@")


def _post_id(item: Dict[str, Any], url: str = "") -> str:
    post_id = str(item.get("id") or "").strip()
    if post_id:
        return post_id
    return _expected_post_id(url) or "post"


def _safe_component(value: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "")).strip("._")
    return cleaned or fallback


def _folder_name(item: Dict[str, Any], url: str = "") -> str:
    author = _safe_component(_author_name(item), "tiktok")
    post_id = _safe_component(_post_id(item, url), "post")
    return f"{author}_{post_id}"


def _image_url_lists(item: Dict[str, Any]) -> List[List[str]]:
    image_post = item.get("imagePost")
    if not isinstance(image_post, dict):
        return []
    images = image_post.get("images")
    if not isinstance(images, list):
        return []
    result: List[List[str]] = []
    for image in images:
        if not isinstance(image, dict):
            continue
        urls: List[str] = []
        for key in ("imageURL", "displayImage", "thumbnail", "image"):
            value = image.get(key)
            if isinstance(value, dict):
                for list_key in ("urlList", "url_list", "urls"):
                    url_list = value.get(list_key)
                    if isinstance(url_list, list):
                        urls.extend(
                            str(url) for url in url_list
                            if isinstance(url, str) and url)
                single = value.get("url")
                if isinstance(single, str) and single:
                    urls.append(single)
            elif isinstance(value, str) and value:
                urls.append(value)
            if urls:
                break
        if not urls:
            url_list = image.get("urlList")
            if isinstance(url_list, list):
                urls.extend(
                    str(url) for url in url_list
                    if isinstance(url, str) and url)
        deduped = list(dict.fromkeys(urls))
        if deduped:
            result.append(deduped)
    return result


def _ext_from_url(url: str) -> Optional[str]:
    path = urlparse(url or "").path or ""
    match = re.search(r"\.([A-Za-z0-9]+)$", path)
    if not match:
        return None
    ext = match.group(1).lower()
    if ext == "jpeg":
        ext = "jpg"
    return ext if ext in IMAGE_EXTENSIONS else None


def _ext_from_content_type(content_type: Optional[str]) -> Optional[str]:
    if not content_type:
        return None
    return CONTENT_TYPE_EXTENSIONS.get(
        content_type.split(";", 1)[0].strip().lower())


def _existing_photo(folder: str, index: int) -> Optional[str]:
    prefix = f"{index:02d}."
    try:
        names = os.listdir(folder)
    except OSError:
        return None
    matches = []
    for name in names:
        if not name.startswith(prefix):
            continue
        ext = name[len(prefix):].lower()
        if ext not in IMAGE_EXTENSIONS:
            continue
        path = os.path.join(folder, name)
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        if os.path.isfile(path) and size > 0:
            matches.append((size, path))
    if not matches:
        return None
    matches.sort(reverse=True)
    return matches[0][1]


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
        host = _host(url)
        return host == "tiktok.com" or host.endswith(".tiktok.com")

    def _headers(self, user_agent: str,
                 cookies_path: Optional[str] = None) -> Dict[str, str]:
        headers = {
            "User-Agent": user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": "https://www.tiktok.com/",
        }
        cookie = _cookie_header(cookies_path)
        if cookie:
            headers["Cookie"] = cookie
        return headers

    def _resolve_url(self, url: str,
                     cookies_path: Optional[str] = None) -> str:
        if not _is_short_url(url):
            return url
        headers = self._headers(MOBILE_UA, cookies_path)
        for method in ("GET", "HEAD"):
            try:
                request = Request(url, headers=headers, method=method)
                with urlopen(request, timeout=20) as response:
                    final = response.geturl()
                if final:
                    return final
            except HTTPError as exc:
                final = getattr(exc, "url", None)
                if final and final != url:
                    return final
            except Exception:
                continue
        return url

    def _fetch_item(self, url: str, cookies_path: Optional[str] = None
                    ) -> Tuple[Optional[Dict[str, Any]], str, Optional[str]]:
        expected_id = _expected_post_id(url)
        errors: List[str] = []
        final_url = url
        for user_agent in (MOBILE_UA, DESKTOP_UA):
            try:
                request = Request(
                    url, headers=self._headers(user_agent, cookies_path))
                with urlopen(request, timeout=30) as response:
                    final_url = response.geturl() or url
                    html = response.read().decode("utf-8", "ignore")
            except HTTPError as exc:
                errors.append(
                    f"Could not load TikTok post page (HTTP {exc.code}) — "
                    "it may require login or be blocked in this region; "
                    "try again with cookies.txt")
                continue
            except Exception as exc:
                errors.append(f"Could not load TikTok post page: {exc}")
                continue
            if expected_id is None:
                expected_id = _expected_post_id(final_url)
            item, error = _parse_item(html, expected_id)
            if item:
                return item, final_url, None
            if error:
                errors.append(error)
        if not errors:
            errors.append("Could not load TikTok post page")
        preferred = next(
            (error for error in errors if "statusCode" in error), None)
        return None, final_url, preferred or errors[0]

    def _photo_info(self, item: Dict[str, Any], url: str) -> Dict[str, Any]:
        image_lists = _image_url_lists(item)
        count = len(image_lists)
        author = _author_name(item)
        image_post = item.get("imagePost")
        post_title = ""
        if isinstance(image_post, dict):
            post_title = str(image_post.get("title") or "").strip()
        description = str(item.get("desc") or "").strip() or post_title
        title = description or (f"@{author}" if author else "TikTok photo post")
        first_ext = _ext_from_url(image_lists[0][0]) if image_lists else None
        return {
            "title": title,
            "description": description,
            "formats": [{
                "format_id": "photos",
                "ext": first_ext or "jpg",
                "height": None,
                "filesize": None,
                "photo_count": count,
            }],
            "uploader": author,
            "duration": 0,
            "photo_count": count,
            "id": _post_id(item, url),
            "webpage_url": url,
        }

    def _extract_info_ytdlp(self, url: str,
                            cookies_path: Optional[str] = None
                            ) -> Dict[str, Any]:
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
                "uploader": info.get("creator") or info.get("uploader", ""),
                "duration": info.get("duration", 0),
            }
        except Exception as exc:
            return {"error": str(exc), "formats": []}

    def extract_info(self, url: str, cookies_path: Optional[str] = None,
                     **kwargs) -> Dict[str, Any]:
        resolved = self._resolve_url(url, cookies_path)
        kind = _post_kind(resolved)
        item = None
        page_error = None
        final_url = resolved
        if kind in ("photo", "video"):
            item, final_url, page_error = self._fetch_item(
                resolved, cookies_path)
            if item and _image_url_lists(item):
                return self._photo_info(item, final_url)
            if kind == "photo" and not item:
                return {"error": page_error or "Could not load TikTok photo post",
                        "formats": []}
        video_url = url
        if kind == "photo" and item:
            author = _author_name(item) or "_"
            video_url = (
                f"https://www.tiktok.com/@{author}/video/"
                f"{_post_id(item, resolved)}")
        result = self._extract_info_ytdlp(video_url, cookies_path)
        error = str(result.get("error") or "")
        if "Unsupported URL" in error:
            if item is None:
                item, final_url, page_error = self._fetch_item(
                    resolved, cookies_path)
            if item and _image_url_lists(item):
                return self._photo_info(item, final_url)
            if page_error:
                return {"error": page_error, "formats": []}
        return result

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
        match = re.search(r"[\[]?\s*([\d.]+)\s*%[\]]?", line)
        pct = float(match.group(1)) if match else None
        speed = None
        speed_match = re.search(r"at\s+([\d.]+[A-Za-z]*/s)", line)
        if speed_match:
            speed = speed_match.group(1).strip()
        return pct, speed

    def download(self, url: str, outdir: str, fmt: str = "best",
                 cookies_path: Optional[str] = None,
                 progress_cb=None, **kwargs) -> Tuple[bool, str]:
        os.makedirs(outdir, exist_ok=True)
        resolved = self._resolve_url(url, cookies_path)
        kind = _post_kind(resolved)
        item = None
        page_error = None
        final_url = resolved
        if kind in ("photo", "video"):
            item, final_url, page_error = self._fetch_item(
                resolved, cookies_path)
            if item and _image_url_lists(item):
                return self._download_photos(
                    final_url, outdir, cookies_path, progress_cb, item=item)
            if kind == "photo" and not item:
                return False, page_error or "Could not load TikTok photo post"
        video_url = url
        if kind == "photo" and item:
            author = _author_name(item) or "_"
            video_url = (
                f"https://www.tiktok.com/@{author}/video/"
                f"{_post_id(item, resolved)}")
        ok, message = self._download_video(
            video_url, outdir, fmt, cookies_path, progress_cb)
        if ok:
            return ok, message
        if "Unsupported URL" in message:
            if item is None:
                item, final_url, page_error = self._fetch_item(
                    resolved, cookies_path)
            if item and _image_url_lists(item):
                return self._download_photos(
                    final_url, outdir, cookies_path, progress_cb, item=item)
            if page_error:
                return False, page_error
        return ok, message

    def _download_video(self, url: str, outdir: str, fmt: str = "best",
                        cookies_path: Optional[str] = None,
                        progress_cb=None) -> Tuple[bool, str]:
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
            try:
                for line in proc.stdout:
                    line = line.strip()
                    if not line:
                        continue
                    pct, speed = self._parse_progress(line)
                    if pct is not None and progress_cb:
                        progress_cb(pct, speed, None)
                    if "ERROR:" in line:
                        err_line = line
            except InterruptedError:
                proc.kill()
                proc.wait()
                raise
            proc.wait(timeout=600)
            if proc.returncode != 0:
                return False, f"yt-dlp failed: {(err_line or 'see logs')[:200]}"
            return True, "Downloaded"
        except subprocess.TimeoutExpired:
            return False, "yt-dlp download timed out after 10 minutes"
        except FileNotFoundError:
            return False, "yt-dlp not found on PATH"
        except InterruptedError:
            raise
        except Exception as exc:
            return False, f"yt-dlp failed: {exc}"

    def _download_photos(self, url: str, outdir: str, cookies_path,
                         progress_cb, item=None) -> Tuple[bool, str]:
        if item is None:
            item, url, error = self._fetch_item(url, cookies_path)
            if not item:
                return False, error or "Could not load TikTok photo post"
        image_lists = _image_url_lists(item)
        if not image_lists:
            return False, "No images found in this TikTok photo post"
        folder_name = _folder_name(item, url)
        folder = os.path.join(outdir, folder_name)
        os.makedirs(folder, exist_ok=True)
        total = len(image_lists)
        saved = 0
        skipped = 0
        completed_bytes = 0
        failed: List[int] = []
        last_error = None
        for index, alternates in enumerate(image_lists, 1):
            existing = _existing_photo(folder, index)
            if existing:
                saved += 1
                skipped += 1
                completed_bytes += os.path.getsize(existing)
                if progress_cb:
                    progress_cb(
                        round(100.0 * index / total, 1),
                        f"{index}/{total} file(s)", None,
                        completed_bytes,
                        completed_bytes if index == total else None)
                continue
            downloaded = None
            for image_url in alternates:
                try:
                    downloaded = self._download_image(
                        image_url, folder, index, total,
                        completed_bytes, progress_cb)
                    break
                except InterruptedError:
                    raise
                except Exception as exc:
                    last_error = str(exc)
            if downloaded is None:
                failed.append(index)
                continue
            saved += 1
            completed_bytes += downloaded
            if progress_cb:
                progress_cb(
                    round(100.0 * index / total, 1),
                    f"{index}/{total} file(s)", None,
                    completed_bytes,
                    completed_bytes if index == total else None)
        if saved == 0:
            return False, (
                "Could not download TikTok photos — the image CDN was "
                f"unreachable from this server (last error: {last_error}). "
                "Download in a normal browser instead.")
        if failed:
            return False, (
                f"Downloaded {saved}/{total} photo(s) to {folder_name}/; "
                f"{len(failed)} failed (image "
                f"{', '.join(str(number) for number in failed)}) — "
                f"retry to fetch the rest (last error: {last_error})")
        if progress_cb:
            progress_cb(100.0, "downloaded", None,
                        completed_bytes, completed_bytes)
        message = f"Downloaded {saved}/{total} photo(s) to {folder_name}/"
        if skipped:
            message += f" ({skipped} already present)"
        return True, message

    def _download_image(self, image_url: str, folder: str, index: int,
                        total: int, completed_bytes: int,
                        progress_cb) -> int:
        headers = {
            "User-Agent": MOBILE_UA,
            "Accept": "image/avif,image/webp,image/png,image/jpeg,*/*;q=0.8",
            "Referer": "https://www.tiktok.com/",
        }
        request = Request(image_url, headers=headers)
        part_path = None
        try:
            with urlopen(request, timeout=30) as response:
                response_headers = getattr(response, "headers", None)
                content_type = None
                content_length = None
                if response_headers is not None:
                    content_type = response_headers.get("Content-Type")
                    length = response_headers.get("Content-Length")
                    if length and str(length).isdigit():
                        content_length = int(length)
                if content_type:
                    media_type = content_type.split(";", 1)[0].strip().lower()
                    if not media_type.startswith("image/") and media_type not in (
                            "application/octet-stream", "binary/octet-stream"):
                        raise ValueError(
                            f"image CDN returned {media_type or 'unknown content'}")
                ext = (_ext_from_url(image_url)
                       or _ext_from_content_type(content_type) or "jpg")
                dest = os.path.join(folder, f"{index:02d}.{ext}")
                part_path = dest + ".part"
                downloaded = 0
                with open(part_path, "wb") as fh:
                    while True:
                        chunk = response.read(_CHUNK)
                        if not chunk:
                            break
                        fh.write(chunk)
                        downloaded += len(chunk)
                        if progress_cb:
                            fraction = (
                                downloaded / content_length
                                if content_length else 0.0)
                            fraction = min(fraction, 1.0)
                            progress_cb(
                                round(
                                    100.0 * ((index - 1) + fraction) / total,
                                    1),
                                f"{index}/{total} file(s)", None,
                                completed_bytes + downloaded, None)
            if downloaded == 0:
                raise ValueError("image CDN returned an empty file")
            if content_length is not None and downloaded != content_length:
                raise ValueError(
                    f"incomplete image transfer ({downloaded}/"
                    f"{content_length} bytes)")
            os.replace(part_path, dest)
            return downloaded
        except BaseException:
            if part_path:
                try:
                    os.remove(part_path)
                except OSError:
                    pass
            raise
