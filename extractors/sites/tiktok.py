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
    if code == 10231 or "cross_border" in message:
        return (
            f"TikTok post is region-locked for this server's IP "
            f"(statusCode {code}{suffix}) — TikTok will not serve it to "
            "this connection; try cookies.txt from an account that can "
            "view it, or download it on your phone")
    if code == 10222 or "login" in message.lower():
        return (
            f"TikTok requires login to view this post "
            f"(statusCode {code}{suffix}); try again with cookies.txt "
            "from a signed-in account")
    if code == 10204:
        return (
            f"TikTok post unavailable (statusCode {code}{suffix}) — it "
            "may be private, deleted, or login-gated for anonymous "
            "viewers; try again with cookies.txt")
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


VIDEO_CONTENT_TYPE_EXTENSIONS = {
    "video/mp4": "mp4",
    "video/quicktime": "mov",
    "video/webm": "webm",
    "video/x-matroska": "mkv",
}
AUDIO_CONTENT_TYPE_EXTENSIONS = {
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/mp4": "m4a",
    "audio/x-m4a": "m4a",
    "audio/aac": "aac",
    "audio/ogg": "ogg",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
}
VIDEO_EXTENSIONS = frozenset(VIDEO_CONTENT_TYPE_EXTENSIONS.values())
AUDIO_EXTENSIONS = frozenset(AUDIO_CONTENT_TYPE_EXTENSIONS.values())


def _as_int(value: Any) -> Optional[int]:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _first_value(mapping: Dict[str, Any], keys: Tuple[str, ...]) -> Any:
    for key in keys:
        value = mapping.get(key)
        if value is not None and value != "":
            return value
    return None


def _media_urls(value: Any) -> List[str]:
    urls: List[str] = []
    if isinstance(value, str):
        if value:
            urls.append(value)
    elif isinstance(value, dict):
        for key in ("urlList", "UrlList", "url_list", "urls", "Urls"):
            url_list = value.get(key)
            if isinstance(url_list, list):
                urls.extend(
                    str(url) for url in url_list
                    if isinstance(url, str) and url)
        for key in ("url", "Url", "uri", "Uri"):
            single = value.get(key)
            if isinstance(single, str) and single.startswith("http"):
                urls.append(single)
    elif isinstance(value, list):
        for entry in value:
            urls.extend(_media_urls(entry))
    return [url for url in dict.fromkeys(urls)
            if url.startswith(("http://", "https://"))
            and ".mpd" not in urlparse(url).path.lower()
            and ".m3u8" not in urlparse(url).path.lower()]


def _gear_quality(gear: Any) -> Optional[int]:
    match = re.search(r"_(\d{3,4})(?:_|$)", str(gear or ""))
    return int(match.group(1)) if match else None


def _video_variants(item: Dict[str, Any]) -> List[Dict[str, Any]]:
    video = item.get("video")
    if not isinstance(video, dict):
        return []
    variants: List[Dict[str, Any]] = []

    def add(urls, width=None, height=None, bitrate=None, size=None,
            codec=None, gear=None, source="play"):
        if not urls:
            return
        for existing in variants:
            if set(existing["urls"]) & set(urls):
                for url in urls:
                    if url not in existing["urls"]:
                        existing["urls"].append(url)
                for key, value in (("width", width), ("height", height),
                                   ("bitrate", bitrate), ("size", size),
                                   ("codec", codec), ("gear", gear)):
                    if existing.get(key) is None and value is not None:
                        existing[key] = value
                return
        variants.append({
            "urls": list(urls),
            "width": _as_int(width),
            "height": _as_int(height),
            "bitrate": _as_int(bitrate),
            "size": _as_int(size),
            "codec": str(codec).strip() if codec else None,
            "gear": str(gear).strip() if gear else None,
            "source": source,
        })

    bitrate_info = _first_value(
        video, ("bitrateInfo", "bitrate_info", "bitRateList"))
    if isinstance(bitrate_info, dict):
        bitrate_info = [bitrate_info]
    if isinstance(bitrate_info, list):
        for entry in bitrate_info:
            if not isinstance(entry, dict):
                continue
            stream_format = str(_first_value(
                entry, ("Format", "format")) or "").strip().lower()
            if stream_format in ("dash", "hls", "m3u8", "mpd"):
                continue
            play_addr = _first_value(
                entry, ("PlayAddr", "playAddr", "play_addr")) or {}
            if not isinstance(play_addr, dict):
                play_addr = {"urlList": _media_urls(play_addr)}
            gear = _first_value(entry, ("GearName", "gearName", "gear_name"))
            add(
                _media_urls(play_addr),
                width=_first_value(play_addr, ("Width", "width")),
                height=_first_value(play_addr, ("Height", "height")),
                bitrate=_first_value(entry, ("Bitrate", "bitrate")),
                size=_first_value(
                    play_addr, ("DataSize", "dataSize", "data_size", "size")),
                codec=_first_value(
                    entry, ("CodecType", "codecType", "codec_type")),
                gear=gear,
                source="bitrate",
            )
    play_urls = _media_urls(
        _first_value(video, ("playAddr", "play_addr", "PlayAddr")))
    download_urls = _media_urls(
        _first_value(video, ("downloadAddr", "download_addr", "DownloadAddr")))
    add(
        play_urls + [url for url in download_urls if url not in play_urls],
        width=_first_value(video, ("width", "Width")),
        height=_first_value(video, ("height", "Height")),
        bitrate=_first_value(video, ("bitrate", "Bitrate")),
        size=_first_value(video, ("size", "DataSize", "dataSize")),
        codec=_first_value(video, ("codecType", "codecType")),
        gear=_first_value(video, ("definition", "videoQuality")),
        source="play" if play_urls else "download",
    )
    return variants


def _music_urls(item: Dict[str, Any]) -> List[str]:
    music = item.get("music")
    if not isinstance(music, dict):
        return []
    return _media_urls(_first_value(
        music, ("playUrl", "play_url", "playUri", "url")))


def _short_side(variant: Dict[str, Any]) -> int:
    width = variant.get("width")
    height = variant.get("height")
    if width and height:
        return min(width, height)
    if width or height:
        return width or height
    return _gear_quality(variant.get("gear")) or 0


def _codec_preference(codec: Any) -> int:
    name = str(codec or "").lower()
    if "264" in name or "avc" in name:
        return 3
    if "265" in name or "hevc" in name or "bytevc" in name:
        return 1
    return 2


def _variant_rank(variant: Dict[str, Any]) -> Tuple[int, int, int, int]:
    return (
        _short_side(variant),
        _codec_preference(variant.get("codec")),
        variant.get("bitrate") or 0,
        variant.get("size") or 0,
    )


def _format_tier(fmt: Optional[str]) -> Tuple[str, Optional[int]]:
    value = (fmt or "best").strip().lower()
    if (value in ("audio", "bestaudio", "worstaudio")
            or value.startswith("bestaudio")
            or "--extract-audio" in value):
        return "audio", None
    match = re.search(r"height\s*<=\s*(\d+)", value)
    if match:
        return "cap", int(match.group(1))
    match = re.search(r"height\s*<\s*(\d+)", value)
    if match:
        return "cap", int(match.group(1)) - 1
    match = re.fullmatch(r"(\d+)p", value)
    if match:
        return "cap", int(match.group(1))
    if value == "worst" or value.startswith("worstvideo"):
        return "worst", None
    return "best", None


def _order_variants(variants: List[Dict[str, Any]],
                    fmt: Optional[str]) -> List[Dict[str, Any]]:
    tier, cap = _format_tier(fmt)
    if tier == "worst":
        return sorted(
            variants,
            key=lambda variant: (
                _short_side(variant) == 0, _variant_rank(variant)))
    if tier == "cap" and cap:
        eligible = [variant for variant in variants
                    if _short_side(variant) <= cap]
        above = [variant for variant in variants
                 if _short_side(variant) > cap]
        eligible.sort(key=_variant_rank, reverse=True)
        above.sort(key=lambda variant: (
            _short_side(variant),
            tuple(-part for part in _variant_rank(variant)[1:])))
        return eligible + above
    return sorted(variants, key=_variant_rank, reverse=True)


def _duration_seconds(item: Dict[str, Any]) -> int:
    video = item.get("video")
    duration = None
    if isinstance(video, dict):
        duration = _as_int(_first_value(video, ("duration", "Duration")))
    if duration is None:
        music = item.get("music")
        if isinstance(music, dict):
            duration = _as_int(music.get("duration"))
    if duration is None:
        return 0
    if duration > 10000:
        duration = round(duration / 1000)
    return duration


def _cover_url(item: Dict[str, Any]) -> Optional[str]:
    video = item.get("video")
    if not isinstance(video, dict):
        return None
    for key in ("cover", "originCover", "dynamicCover", "thumbnail"):
        urls = _media_urls(video.get(key))
        if urls:
            return urls[0]
    return None


def _media_filename(item: Dict[str, Any], url: str = "") -> str:
    post_id = _safe_component(_post_id(item, url), "post")
    description = re.sub(r"\s+", " ", str(item.get("desc") or "")).strip()
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", description)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if cleaned:
        return f"{cleaned[:80].strip()} [{post_id}]"
    author = _safe_component(_author_name(item), "tiktok")
    return f"{author}_{post_id}"


def _cookie_pairs(header: Optional[str]) -> Dict[str, str]:
    pairs: Dict[str, str] = {}
    for part in (header or "").split(";"):
        name, separator, value = part.strip().partition("=")
        if separator and name:
            pairs[name] = value
    return pairs


def _merge_cookie_headers(*headers: Optional[str]) -> Optional[str]:
    pairs: Dict[str, str] = {}
    for header in headers:
        pairs.update(_cookie_pairs(header))
    if not pairs:
        return None
    return "; ".join(f"{name}={value}" for name, value in pairs.items())


def _set_cookie_header(headers: Any) -> Optional[str]:
    if headers is None:
        return None
    values: List[str] = []
    get_all = getattr(headers, "get_all", None)
    if callable(get_all):
        try:
            values = list(get_all("Set-Cookie") or [])
        except Exception:
            values = []
    if not values:
        try:
            single = headers.get("Set-Cookie")
        except Exception:
            single = None
        if isinstance(single, list):
            values = single
        elif single:
            values = [single]
    pairs: Dict[str, str] = {}
    for value in values:
        first = str(value).split(";", 1)[0].strip()
        name, separator, cookie_value = first.partition("=")
        if separator and name.strip():
            pairs[name.strip()] = cookie_value.strip()
    if not pairs:
        return None
    return "; ".join(f"{name}={value}" for name, value in pairs.items())


def _speed_label(bytes_per_second: float) -> str:
    if bytes_per_second >= 1024 * 1024:
        return f"{bytes_per_second / (1024 * 1024):.2f} MiB/s"
    if bytes_per_second >= 1024:
        return f"{bytes_per_second / 1024:.1f} KiB/s"
    return f"{bytes_per_second:.0f} B/s"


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

    def __init__(self):
        super().__init__()
        self._page_cookies: Optional[str] = None

    def can_extract(self, url: str) -> bool:
        host = _host(url)
        return host == "tiktok.com" or host.endswith(".tiktok.com")

    def _capture_cookies(self, response) -> None:
        header = _set_cookie_header(getattr(response, "headers", None))
        if header:
            self._page_cookies = _merge_cookie_headers(
                self._page_cookies, header)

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
                    self._capture_cookies(response)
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
                    self._capture_cookies(response)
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
                item_id = str(item.get("id") or "")
                if expected_id and item_id and item_id != expected_id:
                    errors.append(
                        "TikTok page did not include this post (login "
                        "wall, private/deleted post, or blocked region); "
                        "try again with cookies.txt")
                    continue
                return item, final_url, None
            if error:
                errors.append(error)
        if not errors:
            errors.append("Could not load TikTok post page")
        status_errors = [error for error in errors if "statusCode" in error]
        preferred = max(status_errors, key=len) if status_errors else None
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

    def _video_info(self, item: Dict[str, Any], url: str) -> Dict[str, Any]:
        author = _author_name(item)
        description = str(item.get("desc") or "").strip()
        title = description or (f"@{author}" if author else "TikTok video")
        formats = []
        for variant in _order_variants(_video_variants(item), "best"):
            short_side = _short_side(variant)
            gear = variant.get("gear")
            format_id = gear or (
                f"{short_side}p" if short_side else variant["source"])
            formats.append({
                "format_id": format_id,
                "ext": "mp4",
                "width": variant.get("width"),
                "height": variant.get("height"),
                "filesize": variant.get("size"),
                "bitrate": variant.get("bitrate"),
                "vcodec": variant.get("codec"),
            })
        music_urls = _music_urls(item)
        if music_urls:
            music_ext = None
            match = re.search(
                r"\.([A-Za-z0-9]+)$", urlparse(music_urls[0]).path or "")
            if match and match.group(1).lower() in AUDIO_EXTENSIONS:
                music_ext = match.group(1).lower()
            formats.append({
                "format_id": "audio",
                "ext": music_ext or "mp3",
                "width": None,
                "height": None,
                "filesize": None,
                "bitrate": None,
                "vcodec": None,
            })
        stats = item.get("stats")
        view_count = None
        if isinstance(stats, dict):
            view_count = _as_int(_first_value(
                stats, ("playCount", "play_count", "viewCount")))
        return {
            "title": title,
            "description": description,
            "formats": formats,
            "uploader": author,
            "duration": _duration_seconds(item),
            "id": _post_id(item, url),
            "webpage_url": url,
            "thumbnail": _cover_url(item),
            "view_count": view_count,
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
            target = impersonation.api_target()
            if target is not None:
                ydl_opts["impersonate"] = target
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
        fetched = kind in ("photo", "video") or _is_short_url(url)
        if fetched:
            item, final_url, page_error = self._fetch_item(
                resolved, cookies_path)
            if item and _image_url_lists(item):
                return self._photo_info(item, final_url)
            if item and _video_variants(item):
                return self._video_info(item, final_url)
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
        if not error:
            return result
        if "Unsupported URL" in error and not fetched:
            item, final_url, page_error = self._fetch_item(
                resolved, cookies_path)
            if item and _image_url_lists(item):
                return self._photo_info(item, final_url)
            if item and _video_variants(item):
                return self._video_info(item, final_url)
        if page_error:
            return {
                "error": f"{page_error} (yt-dlp fallback also failed: "
                         f"{error[:200]})",
                "formats": [],
            }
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
        direct_error = None
        fetched = kind in ("photo", "video") or _is_short_url(url)
        if fetched:
            item, final_url, page_error = self._fetch_item(
                resolved, cookies_path)
            if item and _image_url_lists(item):
                return self._download_photos(
                    final_url, outdir, cookies_path, progress_cb, item=item)
            if item and _video_variants(item):
                ok, message = self._download_video_direct(
                    item, final_url, outdir, fmt, progress_cb)
                if ok:
                    return ok, message
                direct_error = message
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
        if "Unsupported URL" in message and not fetched:
            item, final_url, page_error = self._fetch_item(
                resolved, cookies_path)
            if item and _image_url_lists(item):
                return self._download_photos(
                    final_url, outdir, cookies_path, progress_cb, item=item)
            if item and _video_variants(item):
                ok, direct_message = self._download_video_direct(
                    item, final_url, outdir, fmt, progress_cb)
                if ok:
                    return ok, direct_message
                direct_error = direct_message
        primary = direct_error or page_error
        if primary:
            return False, (
                f"{primary} (yt-dlp fallback also failed: {message[:200]})")
        return ok, message

    def _existing_media(self, outdir: str, stem: str,
                        extensions) -> Optional[str]:
        for ext in sorted(extensions):
            path = os.path.join(outdir, f"{stem}.{ext}")
            try:
                if os.path.isfile(path) and os.path.getsize(path) > 0:
                    return path
            except OSError:
                continue
        return None

    def _stream_media(self, urls: List[str], outdir: str, stem: str,
                      referer: str, progress_cb, media_kind: str
                      ) -> Tuple[str, int]:
        if media_kind == "audio":
            type_extensions = AUDIO_CONTENT_TYPE_EXTENSIONS
            allowed = AUDIO_EXTENSIONS
            default_ext = "mp3"
            accept = "audio/*,*/*;q=0.8"
        else:
            type_extensions = VIDEO_CONTENT_TYPE_EXTENSIONS
            allowed = VIDEO_EXTENSIONS
            default_ext = "mp4"
            accept = "video/*,*/*;q=0.8"
        headers = {
            "User-Agent": MOBILE_UA,
            "Accept": accept,
            "Referer": referer or "https://www.tiktok.com/",
        }
        if self._page_cookies:
            headers["Cookie"] = self._page_cookies
        last_error = None
        for media_url in urls:
            part_path = None
            try:
                request = Request(media_url, headers=headers)
                with urlopen(request, timeout=30) as response:
                    self._capture_cookies(response)
                    response_headers = getattr(response, "headers", None)
                    content_type = None
                    content_length = None
                    if response_headers is not None:
                        content_type = response_headers.get("Content-Type")
                        length = response_headers.get("Content-Length")
                        if length and str(length).isdigit():
                            content_length = int(length)
                    ext = None
                    if content_type:
                        media_type = content_type.split(
                            ";", 1)[0].strip().lower()
                        ext = type_extensions.get(media_type)
                        if (ext is None and media_type not in (
                                "application/octet-stream",
                                "binary/octet-stream", "")):
                            raise ValueError(
                                f"TikTok CDN returned {media_type} "
                                f"instead of {media_kind}")
                    if ext is None:
                        match = re.search(
                            r"\.([A-Za-z0-9]+)$",
                            urlparse(media_url).path or "")
                        if match and match.group(1).lower() in allowed:
                            ext = match.group(1).lower()
                    dest = os.path.join(
                        outdir, f"{stem}.{ext or default_ext}")
                    part_path = dest + ".part"
                    downloaded = 0
                    started = time.monotonic()
                    last_report = 0.0
                    with open(part_path, "wb") as fh:
                        while True:
                            chunk = response.read(_CHUNK)
                            if not chunk:
                                break
                            fh.write(chunk)
                            downloaded += len(chunk)
                            if progress_cb:
                                now = time.monotonic()
                                if now - last_report >= 0.25:
                                    last_report = now
                                    elapsed = max(now - started, 0.001)
                                    pct = None
                                    if content_length:
                                        pct = round(
                                            min(100.0, 100.0 * downloaded
                                                / content_length), 1)
                                    progress_cb(
                                        pct,
                                        _speed_label(downloaded / elapsed),
                                        None, downloaded, content_length)
                if downloaded == 0:
                    raise ValueError("TikTok CDN returned an empty file")
                if (content_length is not None
                        and downloaded != content_length):
                    raise ValueError(
                        f"incomplete transfer ({downloaded}/"
                        f"{content_length} bytes)")
                os.replace(part_path, dest)
                if progress_cb:
                    progress_cb(100.0, "downloaded", None,
                                downloaded, downloaded)
                return dest, downloaded
            except InterruptedError:
                if part_path:
                    try:
                        os.remove(part_path)
                    except OSError:
                        pass
                raise
            except Exception as exc:
                last_error = exc
                if part_path:
                    try:
                        os.remove(part_path)
                    except OSError:
                        pass
        raise RuntimeError(str(last_error or "no media URL worked"))

    def _download_video_direct(self, item: Dict[str, Any], page_url: str,
                               outdir: str, fmt: str = "best",
                               progress_cb=None) -> Tuple[bool, str]:
        variants = _video_variants(item)
        if not variants:
            return False, "No direct TikTok video URL found in the post page"
        stem = _media_filename(item, page_url)
        tier, _cap = _format_tier(fmt)
        if tier == "audio":
            existing = self._existing_media(outdir, stem, AUDIO_EXTENSIONS)
            if existing:
                size = os.path.getsize(existing)
                if progress_cb:
                    progress_cb(100.0, "downloaded", None, size, size)
                return True, f"Downloaded {os.path.basename(existing)} (already present)"
            music_urls = _music_urls(item)
            if music_urls:
                try:
                    dest, _size = self._stream_media(
                        music_urls, outdir, stem, page_url, progress_cb,
                        "audio")
                    return True, f"Downloaded {os.path.basename(dest)}"
                except InterruptedError:
                    raise
                except Exception:
                    pass
            ordered = _order_variants(variants, "worst")
            urls = [url for variant in ordered for url in variant["urls"]]
            temp_stem = stem + ".audio-src"
            try:
                def scaled_cb(pct, speed, err, downloaded=None, total=None):
                    if progress_cb:
                        progress_cb(
                            round(pct * 0.95, 1) if pct is not None else None,
                            speed, err, downloaded, total)
                source, _size = self._stream_media(
                    urls, outdir, temp_stem, page_url, scaled_cb, "video")
            except InterruptedError:
                raise
            except Exception as exc:
                return False, (
                    "Could not download TikTok audio from the CDN "
                    f"(last error: {exc})")
            dest = os.path.join(outdir, stem + ".mp3")
            try:
                proc = subprocess.run(
                    ["ffmpeg", "-y", "-i", source, "-vn",
                     "-codec:a", "libmp3lame", "-q:a", "2", dest],
                    capture_output=True, text=True, timeout=600)
                if proc.returncode != 0 or not (
                        os.path.isfile(dest) and os.path.getsize(dest) > 0):
                    raise RuntimeError(
                        (proc.stderr or "ffmpeg failed").strip()[-200:])
            except InterruptedError:
                raise
            except Exception as exc:
                try:
                    os.remove(dest)
                except OSError:
                    pass
                return False, f"Could not extract TikTok audio: {exc}"
            finally:
                try:
                    os.remove(source)
                except OSError:
                    pass
            size = os.path.getsize(dest)
            if progress_cb:
                progress_cb(100.0, "downloaded", None, size, size)
            return True, f"Downloaded {os.path.basename(dest)}"
        existing = self._existing_media(outdir, stem, VIDEO_EXTENSIONS)
        if existing:
            size = os.path.getsize(existing)
            if progress_cb:
                progress_cb(100.0, "downloaded", None, size, size)
            return True, f"Downloaded {os.path.basename(existing)} (already present)"
        ordered = _order_variants(variants, fmt)
        urls = [url for variant in ordered for url in variant["urls"]]
        try:
            dest, _size = self._stream_media(
                urls, outdir, stem, page_url, progress_cb, "video")
        except InterruptedError:
            raise
        except Exception as exc:
            return False, (
                "Could not download the TikTok video from the CDN "
                f"(last error: {exc})")
        return True, f"Downloaded {os.path.basename(dest)}"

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
