import html as html_lib
import json
import logging
import os
import re
import shutil
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import Request, urlopen

from .. import impersonation
from ..base import BaseExtractor, ExtractorInfo
from .pinterest_dl import _run_streaming

logger = logging.getLogger(__name__)

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
HOSTS = frozenset({
    "instagram.com", "www.instagram.com", "m.instagram.com",
    "instagr.am", "www.instagr.am",
})
APP_ID = "936619743392459"
GRAPHQL_DOC_ID = "27130156389949648"
GRAPHQL_FRIENDLY_NAME = "PolarisLoggedOutDesktopWWWPostRootContentQuery"
IMAGE_EXTENSIONS = frozenset({"jpg", "png", "webp", "gif"})
VIDEO_EXTENSIONS = frozenset({"mp4", "mov", "webm"})
AUDIO_EXTENSIONS = frozenset({"mp3", "m4a", "aac", "ogg", "wav"})
CONTENT_TYPE_EXTENSIONS = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
}
VIDEO_CONTENT_TYPE_EXTENSIONS = {
    "video/mp4": "mp4",
    "video/quicktime": "mov",
    "video/webm": "webm",
}
_CHUNK = 64 * 1024
_SHORTCODE_ALPHABET = (
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
_RESERVED_SEGMENTS = frozenset({
    "p", "reel", "reels", "tv", "explore", "accounts", "stories",
    "direct", "about", "developer", "legal", "api",
})
_TRUSTED_KEYS = (
    "shortcode_media", "xdt_shortcode_media", "xig_polaris_media",
    "if_not_gated_logged_out",
)
_SIZE_UNIT_BYTES = {"B": 1, "KiB": 1024, "MiB": 1024 ** 2,
                    "GiB": 1024 ** 3, "TiB": 1024 ** 4}
_SIZE_VALUE_RE = r"([\d.]+)\s*(B|KiB|MiB|GiB|TiB)"


def _host(url: str) -> str:
    return (urlparse(url or "").hostname or "").lower().rstrip(".")


def _parse_post_url(url: str) -> Tuple[Optional[str], Optional[str],
                                       Optional[str]]:
    if _host(url) not in HOSTS:
        return None, None, None
    path = urlparse(url or "").path or ""
    match = re.match(r"^/(p|reel|reels|tv)/([A-Za-z0-9_-]+)", path)
    if match:
        return match.group(1), match.group(2), None
    match = re.match(
        r"^/([A-Za-z0-9_.]+)/(p|reel|reels|tv)/([A-Za-z0-9_-]+)", path)
    if match and match.group(1).lower() not in _RESERVED_SEGMENTS:
        return match.group(2), match.group(3), match.group(1)
    return None, None, None


def _is_login_redirect(final_url: str) -> bool:
    path = urlparse(final_url or "").path or ""
    return path.startswith("/accounts/login") or path == "/"


def _canonical_url(kind: Optional[str], code: str) -> str:
    segment = {"reels": "reel"}.get(kind or "p", kind or "p")
    return f"https://www.instagram.com/{segment}/{code}/"


def _shortcode_to_pk(code: str) -> Optional[str]:
    value = str(code or "")
    if len(value) > 28:
        value = value[:-28]
    if not value:
        return None
    number = 0
    for char in value:
        index = _SHORTCODE_ALPHABET.find(char)
        if index < 0:
            return None
        number = number * 64 + index
    return str(number) if number > 0 else None


def _cookie_pairs(cookies_path: Optional[str]) -> Dict[str, str]:
    pairs: Dict[str, str] = {}
    if not cookies_path:
        return pairs
    try:
        with open(str(cookies_path), "r", encoding="utf-8",
                  errors="ignore") as fh:
            lines = fh.readlines()
    except OSError:
        return pairs
    now = time.time()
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
        if domain != "instagram.com" and not domain.endswith(
                ".instagram.com"):
            continue
        expiry = parts[4].strip()
        if expiry.isdigit() and int(expiry) and int(expiry) < now:
            continue
        name = parts[5].strip()
        value = "\t".join(parts[6:]).strip()
        if name and value:
            pairs[name] = value
    return pairs


def _as_int(value: Any) -> Optional[int]:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _as_float(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _clean_text(value: Any) -> str:
    return html_lib.unescape(str(value or "")).strip()


def _safe_component(value: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "")).strip("._")
    return cleaned or fallback


def _short_status(text: Any, limit: int = 160) -> str:
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(cleaned) > limit:
        cleaned = cleaned[:limit - 1].rstrip() + "…"
    return cleaned or "failed"


def _routes_summary(routes: List[Tuple[str, str]]) -> str:
    return "; ".join(f"{name}: {status}" for name, status in routes)


def _empty_post(code: str) -> Dict[str, Any]:
    return {
        "code": code,
        "author": "",
        "author_name": "",
        "caption": "",
        "media": [],
        "thumbnail": None,
        "duration": 0,
        "private": False,
        "partial": False,
        "thumbnail_only": False,
    }


def _image_candidates(node: Dict[str, Any]) -> List[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []

    def add(url: Any, width: Any = None, height: Any = None) -> None:
        url = str(url or "").strip()
        if not url.startswith(("http://", "https://")):
            return
        if any(entry["url"] == url for entry in candidates):
            return
        candidates.append({
            "url": url,
            "width": _as_int(width),
            "height": _as_int(height),
        })

    versions = node.get("image_versions2")
    if isinstance(versions, dict):
        for entry in versions.get("candidates") or []:
            if isinstance(entry, dict):
                add(entry.get("url"), entry.get("width"),
                    entry.get("height"))
    resources = node.get("display_resources")
    if isinstance(resources, list):
        for entry in resources:
            if isinstance(entry, dict):
                add(entry.get("src") or entry.get("url"),
                    entry.get("config_width") or entry.get("width"),
                    entry.get("config_height") or entry.get("height"))
    dimensions = node.get("dimensions")
    if not isinstance(dimensions, dict):
        dimensions = {}
    for key in ("display_url", "thumbnail_src", "display_src", "src",
                "thumbnail_url", "image_url"):
        add(node.get(key), dimensions.get("width"),
            dimensions.get("height"))
    candidates.sort(
        key=lambda entry: (entry["width"] or 0) * (entry["height"] or 0),
        reverse=True)
    return candidates


def _video_variants(node: Dict[str, Any]) -> List[Dict[str, Any]]:
    variants: List[Dict[str, Any]] = []

    def add(url: Any, width: Any = None, height: Any = None,
            bitrate: Any = None) -> None:
        url = str(url or "").strip()
        if not url.startswith(("http://", "https://")):
            return
        if ".m3u8" in urlparse(url).path.lower():
            return
        if ".mpd" in urlparse(url).path.lower():
            return
        if any(entry["url"] == url for entry in variants):
            return
        variants.append({
            "url": url,
            "width": _as_int(width),
            "height": _as_int(height),
            "bitrate": _as_int(bitrate),
        })

    versions = node.get("video_versions")
    if isinstance(versions, list):
        for entry in versions:
            if isinstance(entry, dict):
                add(entry.get("url"), entry.get("width"),
                    entry.get("height"), entry.get("bitrate"))
    resources = node.get("video_resources")
    if isinstance(resources, list):
        for entry in resources:
            if isinstance(entry, dict):
                add(entry.get("src") or entry.get("url"),
                    entry.get("config_width") or entry.get("width"),
                    entry.get("config_height") or entry.get("height"))
    dimensions = node.get("dimensions")
    if not isinstance(dimensions, dict):
        dimensions = {}
    add(node.get("video_url"), dimensions.get("width"),
        dimensions.get("height"))
    return variants


def _node_media(node: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(node, dict):
        return None
    images = _image_candidates(node)
    variants = _video_variants(node)
    typename = str(node.get("__typename") or "")
    media_type = _as_int(node.get("media_type"))
    is_video = bool(
        variants or node.get("is_video") is True
        or typename == "GraphVideo" or media_type == 2)
    dimensions = node.get("dimensions")
    if not isinstance(dimensions, dict):
        dimensions = {}
    width = _as_int(dimensions.get("width")) or _as_int(
        node.get("original_width"))
    height = _as_int(dimensions.get("height")) or _as_int(
        node.get("original_height"))
    thumbnail = images[0]["url"] if images else None
    if is_video:
        if not variants:
            return None
        best = max(variants, key=lambda entry: (
            entry["height"] or 0, entry["width"] or 0,
            entry["bitrate"] or 0))
        duration = (_as_float(node.get("video_duration"))
                    or _as_float(node.get("duration")))
        return {
            "kind": "video",
            "url": best["url"],
            "urls": [entry["url"] for entry in variants],
            "variants": variants,
            "width": width or best["width"],
            "height": height or best["height"],
            "duration": duration,
            "thumbnail": thumbnail,
        }
    if not images:
        return None
    return {
        "kind": "photo",
        "url": images[0]["url"],
        "urls": [entry["url"] for entry in images],
        "variants": images,
        "width": width or images[0]["width"],
        "height": height or images[0]["height"],
        "duration": None,
        "thumbnail": thumbnail,
    }


def _caption_text(node: Dict[str, Any]) -> str:
    caption = node.get("caption")
    if isinstance(caption, dict) and caption.get("text"):
        return _clean_text(caption["text"])
    if isinstance(caption, str) and caption.strip():
        return _clean_text(caption)
    edge = node.get("edge_media_to_caption")
    if isinstance(edge, dict):
        edges = edge.get("edges")
        if isinstance(edges, list) and edges:
            first = edges[0]
            if isinstance(first, dict):
                inner = first.get("node")
                if isinstance(inner, dict) and inner.get("text"):
                    return _clean_text(inner["text"])
    return _clean_text(node.get("title"))


def _parse_media_node(node: Any, code: str) -> Optional[Dict[str, Any]]:
    if not isinstance(node, dict) or not node:
        return None
    for key in _TRUSTED_KEYS:
        inner = node.get(key)
        if isinstance(inner, dict) and inner is not node:
            return _parse_media_node(inner, code)
        if key == "if_not_gated_logged_out" and key in node \
                and not isinstance(inner, dict):
            post = _empty_post(code)
            post["partial"] = True
            return post
    node_code = str(node.get("shortcode") or node.get("code") or "")
    if node_code and node_code != code:
        return None
    post = _empty_post(code)
    owner = node.get("owner")
    if not isinstance(owner, dict):
        owner = node.get("user")
    if isinstance(owner, dict):
        post["author"] = str(owner.get("username") or "").strip().lstrip("@")
        post["author_name"] = _clean_text(owner.get("full_name"))
        post["private"] = bool(owner.get("is_private"))
    post["caption"] = _caption_text(node)
    media: List[Dict[str, Any]] = []
    carousel = node.get("carousel_media")
    if isinstance(carousel, list) and carousel:
        for entry in carousel:
            parsed = _node_media(entry)
            if parsed:
                media.append(parsed)
    else:
        sidecar = node.get("edge_sidecar_to_children")
        edges = sidecar.get("edges") if isinstance(sidecar, dict) else None
        if isinstance(edges, list) and edges:
            for edge in edges:
                child = edge.get("node") if isinstance(edge, dict) else None
                parsed = _node_media(child)
                if parsed:
                    media.append(parsed)
        else:
            parsed = _node_media(node)
            if parsed:
                media.append(parsed)
    post["media"] = media
    if media:
        post["thumbnail"] = media[0].get("thumbnail") or media[0]["url"]
        durations = [entry["duration"] for entry in media
                     if entry.get("duration")]
        post["duration"] = durations[0] if durations else 0
    if not media and not post["author"] and not post["caption"] \
            and node_code != code:
        return None
    return post


def _collect_candidates(node: Any, code: str,
                        found: List[Dict[str, Any]],
                        depth: int = 0) -> None:
    if depth > 60:
        return
    if isinstance(node, dict):
        for key in _TRUSTED_KEYS:
            inner = node.get(key)
            if isinstance(inner, dict) and inner:
                found.append(inner)
        node_code = str(node.get("shortcode") or node.get("code") or "")
        if node_code == code and any(
                key in node for key in (
                    "carousel_media", "edge_sidecar_to_children",
                    "image_versions2", "display_url", "display_resources",
                    "video_versions", "video_url")):
            found.append(node)
        items = node.get("items")
        if isinstance(items, list) and items and isinstance(items[0], dict):
            found.append(items[0])
        for value in node.values():
            _collect_candidates(value, code, found, depth + 1)
    elif isinstance(node, list):
        for value in node:
            _collect_candidates(value, code, found, depth + 1)


def _find_gating(node: Any, depth: int = 0) -> str:
    if depth > 40:
        return ""
    if isinstance(node, dict):
        ruling = node.get("gating_ruling")
        if isinstance(ruling, dict) and ruling:
            title = _clean_text(ruling.get("title"))
            description = _clean_text(ruling.get("description"))
            if title and description:
                return f"{title}: {description}"
            return title or description
        for value in node.values():
            found = _find_gating(value, depth + 1)
            if found:
                return found
    elif isinstance(node, list):
        for value in node:
            found = _find_gating(value, depth + 1)
            if found:
                return found
    return ""


def _payload_error(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    gating = _find_gating(data)
    if gating:
        return gating
    if data.get("require_login") or data.get("checkpoint_url"):
        return "login/checkpoint required"
    status = str(data.get("status") or "").lower()
    message = _clean_text(
        data.get("message") or data.get("feedback_message")
        or data.get("description") or data.get("title"))
    if status in ("fail", "error") and message:
        return message
    errors = data.get("errors")
    if isinstance(errors, list) and errors:
        first = errors[0]
        if isinstance(first, dict) and first.get("message"):
            return _clean_text(first["message"])
        if isinstance(first, str):
            return _clean_text(first)
    if message and any(word in message.lower() for word in (
            "login", "private", "not found", "geoblock", "restricted",
            "checkpoint", "rate limit", "please wait")):
        return message
    return ""


def _parse_payload(data: Any, code: str) -> Tuple[Optional[Dict[str, Any]],
                                                   str]:
    if data is None:
        return None, "empty response"
    candidates: List[Dict[str, Any]] = []
    _collect_candidates(data, code, candidates)
    if isinstance(data, dict):
        candidates.append(data)
    best = None
    best_score = None
    seen = set()
    for candidate in candidates:
        marker = id(candidate)
        if marker in seen:
            continue
        seen.add(marker)
        post = _parse_media_node(candidate, code)
        if not post:
            continue
        score = (
            1 if post["media"] else 0,
            len(post["media"]),
            1 if post["author"] else 0,
            1 if post["caption"] else 0,
        )
        if best_score is None or score > best_score:
            best = post
            best_score = score
    if best and best["media"]:
        return best, "ok"
    error = _payload_error(data)
    if best:
        if error:
            return best, _short_status(error)
        return best, "post data without media urls"
    if error:
        return None, _short_status(error)
    return None, "no post data in response"


def _meta_content(page: str, name: str) -> str:
    patterns = (
        r'<meta[^>]+(?:property|name)=["\']' + re.escape(name)
        + r'["\'][^>]+content=["\']([^"\']*)["\']',
        r'<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:property|name)=["\']'
        + re.escape(name) + r'["\']',
    )
    for pattern in patterns:
        match = re.search(pattern, page or "", re.I)
        if match:
            return html_lib.unescape(match.group(1)).strip()
    return ""


def _is_usable_cdn_url(url: str) -> bool:
    if not url.startswith(("http://", "https://")):
        return False
    host = _host(url)
    if host == "static.cdninstagram.com":
        return False
    if "rsrc.php" in url or "t51.2885-19" in url:
        return False
    return any(part in host for part in (
        "cdninstagram.com", "fbcdn.net", "scontent"))


def _script_blobs(page: str) -> List[Any]:
    blobs: List[Any] = []
    for match in re.finditer(
            r"<script\b[^>]*>(.*?)</script>", page or "", re.S | re.I):
        text = match.group(1).strip()
        if not text:
            continue
        if text.startswith("{"):
            try:
                blobs.append(json.loads(text))
                continue
            except ValueError:
                pass
        for marker in ("window._sharedData", "_sharedData",
                       "__additionalDataLoaded"):
            index = text.find(marker)
            if index < 0:
                continue
            start = text.find("{", index)
            if start < 0:
                continue
            try:
                data, _end = json.JSONDecoder().raw_decode(text[start:])
            except ValueError:
                continue
            blobs.append(data)
        context = re.search(
            r'"contextJSON"\s*:\s*"((?:\\.|[^"\\])*)"', text)
        if context:
            try:
                blobs.append(json.loads(
                    json.loads('"' + context.group(1) + '"')))
            except ValueError:
                pass
    return blobs


def _parse_html_post(page: str, code: str) -> Tuple[Optional[Dict[str, Any]],
                                                    str]:
    best = None
    for blob in _script_blobs(page):
        post, _status = _parse_payload(blob, code)
        if post and post["media"]:
            return post, "ok"
        if post and best is None:
            best = post
    text = (page or "").replace("\\/", "/")
    title = _meta_content(text, "og:title")
    description = _meta_content(text, "og:description")
    author = ""
    match = re.search(r"@([A-Za-z0-9_.]+)", title)
    if match:
        author = match.group(1)
    if not author:
        match = re.search(r"-\s*([A-Za-z0-9_.]+)\s+on\s", description)
        if match:
            author = match.group(1)
    video_url = (_meta_content(text, "og:video:secure_url")
                 or _meta_content(text, "og:video")
                 or _meta_content(text, "twitter:player:stream"))
    image_url = (_meta_content(text, "og:image")
                 or _meta_content(text, "twitter:image"))
    if not video_url:
        match = re.search(
            r'<(?:video|source)[^>]+src=["\']([^"\']+)["\']', text, re.I)
        if match:
            video_url = html_lib.unescape(match.group(1))
    if not image_url:
        for match in re.finditer(
                r'<img[^>]+src=["\']([^"\']+)["\']', text, re.I):
            candidate = html_lib.unescape(match.group(1))
            if _is_usable_cdn_url(candidate):
                image_url = candidate
                break
    if _is_usable_cdn_url(video_url) or _is_usable_cdn_url(image_url):
        post = best or _empty_post(code)
        post["partial"] = True
        if author and not post["author"]:
            post["author"] = author
        if description and not post["caption"]:
            post["caption"] = description
        if _is_usable_cdn_url(video_url):
            post["media"] = [{
                "kind": "video",
                "url": video_url,
                "urls": [video_url],
                "variants": [{"url": video_url, "width": None,
                              "height": None, "bitrate": None}],
                "width": None,
                "height": None,
                "duration": None,
                "thumbnail": image_url if _is_usable_cdn_url(
                    image_url) else None,
            }]
        else:
            post["media"] = [{
                "kind": "photo",
                "url": image_url,
                "urls": [image_url],
                "variants": [{"url": image_url, "width": None,
                              "height": None}],
                "width": None,
                "height": None,
                "duration": None,
                "thumbnail": image_url,
            }]
        post["thumbnail"] = post["media"][0].get("thumbnail") \
            or post["media"][0]["url"]
        return post, "ok (partial: page metadata only)"
    if best:
        if author and not best["author"]:
            best["author"] = author
        return best, "post data without media urls"
    lowered = (page or "").lower()
    if "httpErrorPage".lower() in lowered or "polariserrorroot" in lowered:
        return None, "error page (login wall, private, or gated post)"
    if "/accounts/login" in lowered or "loginform" in lowered:
        return None, "login wall (no post data in page)"
    return None, "no post data in page (login wall or gated post)"


def _extract_lsd(page: str) -> Optional[str]:
    match = re.search(r'\["LSD",\[\],\{"token":"([^"]+)"', page or "")
    if match:
        return match.group(1)
    match = re.search(r'"lsd"\s*:\s*"([^"]+)"', page or "")
    return match.group(1) if match else None


def _extract_csrf(page: str) -> Optional[str]:
    match = re.search(r'"csrf_token"\s*:\s*"([^"]+)"', page or "")
    return match.group(1) if match else None


def _parse_oembed(data: Any, code: str) -> Tuple[Optional[Dict[str, Any]],
                                                  str]:
    if not isinstance(data, dict) or not data:
        return None, "unexpected response"
    error = _payload_error(data)
    thumbnail = str(data.get("thumbnail_url") or "").strip()
    if not thumbnail:
        if error:
            return None, _short_status(error)
        return None, "no thumbnail in response"
    post = _empty_post(code)
    post["author"] = str(data.get("author_name") or "").strip().lstrip("@")
    post["caption"] = _clean_text(data.get("title"))
    post["partial"] = True
    post["thumbnail_only"] = True
    post["thumbnail"] = thumbnail
    post["media"] = [{
        "kind": "photo",
        "url": thumbnail,
        "urls": [thumbnail],
        "variants": [{
            "url": thumbnail,
            "width": _as_int(data.get("thumbnail_width")),
            "height": _as_int(data.get("thumbnail_height")),
        }],
        "width": _as_int(data.get("thumbnail_width")),
        "height": _as_int(data.get("thumbnail_height")),
        "duration": None,
        "thumbnail": thumbnail,
    }]
    return post, "ok (thumbnail only)"


def _format_tier(fmt: Optional[str]) -> Tuple[str, Optional[int]]:
    value = (fmt or "best").strip().lower()
    if value in ("audio", "bestaudio", "worstaudio") \
            or value.startswith("bestaudio"):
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


def _variant_rank(variant: Dict[str, Any]) -> Tuple[int, int, int]:
    return (
        variant.get("height") or 0,
        variant.get("width") or 0,
        variant.get("bitrate") or 0,
    )


def _order_variants(variants: List[Dict[str, Any]],
                    fmt: Optional[str]) -> List[Dict[str, Any]]:
    tier, cap = _format_tier(fmt)
    if tier in ("worst", "audio"):
        return sorted(variants, key=_variant_rank)
    if tier == "cap" and cap:
        def short_side(entry):
            width = entry.get("width") or 0
            height = entry.get("height") or 0
            return min(width, height) if width and height else height
        eligible = [entry for entry in variants
                    if short_side(entry) <= cap]
        above = [entry for entry in variants
                 if short_side(entry) > cap]
        eligible.sort(key=_variant_rank, reverse=True)
        above.sort(key=_variant_rank)
        return eligible + above
    return sorted(variants, key=_variant_rank, reverse=True)


def _speed_label(bytes_per_second: float) -> str:
    if bytes_per_second >= 1024 * 1024:
        return f"{bytes_per_second / (1024 * 1024):.2f} MiB/s"
    if bytes_per_second >= 1024:
        return f"{bytes_per_second / 1024:.1f} KiB/s"
    return f"{bytes_per_second:.0f} B/s"


def _size_value_to_bytes(num, unit):
    try:
        return int(float(num) * _SIZE_UNIT_BYTES[unit])
    except (KeyError, ValueError):
        return None


def _parse_progress(line):
    if "[download]" not in line:
        return None, None, None, None
    match = re.search(r"([\d.]+)\s*%", line)
    pct = float(match.group(1)) if match else None
    speed = None
    speed_match = re.search(r"at\s+([\d.]+\s*\w+/s)", line)
    if speed_match:
        speed = speed_match.group(1).strip()
    downloaded = None
    total = None
    slash = re.search(_SIZE_VALUE_RE + r"\s*/\s*" + _SIZE_VALUE_RE, line)
    if slash:
        downloaded = _size_value_to_bytes(slash.group(1), slash.group(2))
        total = _size_value_to_bytes(slash.group(3), slash.group(4))
    else:
        total_match = re.search(r"\bof\s+~?\s*" + _SIZE_VALUE_RE, line)
        if total_match:
            total = _size_value_to_bytes(
                total_match.group(1), total_match.group(2))
        if total is not None and pct is not None:
            downloaded = int(total * pct / 100.0)
        elif pct is None:
            lead = re.search(r"\[download\]\s+" + _SIZE_VALUE_RE, line)
            if lead:
                downloaded = _size_value_to_bytes(
                    lead.group(1), lead.group(2))
    return pct, speed, downloaded, total


def _ext_from_url(url: str, kind: str) -> str:
    match = re.search(r"\.([A-Za-z0-9]+)$", urlparse(url or "").path or "")
    if match:
        ext = match.group(1).lower()
        if ext == "jpeg":
            ext = "jpg"
        allowed = IMAGE_EXTENSIONS if kind == "photo" else VIDEO_EXTENSIONS
        if ext in allowed:
            return ext
    return "jpg" if kind == "photo" else "mp4"


def _existing_file(folder: str, index: int, extensions) -> Optional[str]:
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
        if ext not in extensions:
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


class InstagramExtractor(BaseExtractor):

    info = ExtractorInfo(
        name="instagram",
        domains=["instagram.com", "www.instagram.com", "m.instagram.com",
                 "instagr.am"],
        requires_auth=True,
        supports_playlists=False,
        description="Instagram photo, carousel, reel & video extractor",
    )

    def __init__(self):
        super().__init__()
        self._session_cookies: Dict[str, str] = {}
        self._lsd: Optional[str] = None
        self._csrf: Optional[str] = None

    def can_extract(self, url: str) -> bool:
        _kind, code, _author = _parse_post_url(url)
        return code is not None

    def _headers(self, url: str, accept: str = "text/html,*/*;q=0.8",
                 referer: str = "https://www.instagram.com/",
                 extra: Optional[Dict[str, str]] = None
                 ) -> Dict[str, str]:
        headers = {
            "User-Agent": BROWSER_UA,
            "Accept": accept,
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": referer,
        }
        host = _host(url)
        if (host == "instagram.com" or host.endswith(".instagram.com")) \
                and self._session_cookies:
            headers["Cookie"] = "; ".join(
                f"{name}={value}"
                for name, value in self._session_cookies.items())
        if extra:
            headers.update(extra)
        return headers

    def _capture_cookies(self, url: str, headers: Any) -> None:
        host = _host(url)
        if host != "instagram.com" and not host.endswith(".instagram.com"):
            return
        if headers is None:
            return
        values: List[str] = []
        get_list = getattr(headers, "get_list", None)
        if callable(get_list):
            try:
                values = list(get_list("set-cookie") or [])
            except Exception:
                values = []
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
        for value in values:
            first = str(value).split(";", 1)[0].strip()
            name, separator, cookie_value = first.partition("=")
            if separator and name.strip() and cookie_value.strip():
                self._session_cookies[name.strip()] = cookie_value.strip()

    def _http_request(self, url: str, headers: Dict[str, str],
                      data: Optional[bytes] = None, timeout: int = 25
                      ) -> Tuple[Optional[str], str, Optional[int],
                                 Optional[str]]:
        host = _host(url)
        if (host == "instagram.com" or host.endswith(".instagram.com")) \
                and impersonation.impersonation_available():
            try:
                from curl_cffi import requests as curl_requests
                response = curl_requests.request(
                    "POST" if data is not None else "GET", url,
                    headers=headers, data=data,
                    impersonate=impersonation.TARGET, timeout=timeout,
                    allow_redirects=True)
                self._capture_cookies(url, response.headers)
                body = response.text[:10_000_001]
                status = int(response.status_code)
                error = f"HTTP {status}" if status >= 400 else None
                return body, str(response.url or url), status, error
            except Exception as exc:
                logger.debug("curl_cffi request failed, using urllib: %s",
                             exc)
        try:
            request = Request(url, headers=headers, data=data)
            with urlopen(request, timeout=timeout) as response:
                self._capture_cookies(url, getattr(response, "headers", None))
                final_url = response.geturl() or url
                body = response.read(10_000_001).decode("utf-8", "ignore")
                status = getattr(response, "status", 200) or 200
            return body, final_url, status, None
        except HTTPError as exc:
            self._capture_cookies(url, getattr(exc, "headers", None))
            body = ""
            try:
                raw = exc.read(10_000_001)
                if raw:
                    body = raw.decode("utf-8", "ignore")
            except Exception:
                body = ""
            return body, getattr(exc, "url", None) or url, exc.code, \
                f"HTTP {exc.code}"
        except Exception as exc:
            return None, url, None, _short_status(exc)

    def _route_html(self, url: str, code: str
                    ) -> Tuple[Optional[Dict[str, Any]], str]:
        body, final_url, _code_http, http_error = self._http_request(
            url, self._headers(url))
        if body is None:
            return None, http_error or "empty response"
        if not self._lsd:
            self._lsd = _extract_lsd(body)
        if not self._csrf:
            self._csrf = _extract_csrf(body) or self._session_cookies.get(
                "csrftoken")
        if _is_login_redirect(final_url):
            status = "redirected to login/home (session invalid or login required)"
            return None, f"{http_error}; {status}" if http_error else status
        post, status = _parse_html_post(body, code)
        if post and post["media"]:
            return post, status
        if http_error:
            status = f"{http_error}; {status}"
        return post, _short_status(status)

    def _route_embed(self, code: str
                     ) -> Tuple[Optional[Dict[str, Any]], str]:
        return self._route_html(
            f"https://www.instagram.com/p/{code}/embed/captioned/", code)

    def _route_page(self, kind: Optional[str], code: str
                    ) -> Tuple[Optional[Dict[str, Any]], str]:
        return self._route_html(_canonical_url(kind, code), code)

    def _route_graphql(self, kind: Optional[str], code: str
                       ) -> Tuple[Optional[Dict[str, Any]], str]:
        media_id = _shortcode_to_pk(code)
        if not media_id:
            return None, "could not decode shortcode"
        canonical = _canonical_url(kind, code)
        form = {
            "fb_api_caller_class": "RelayModern",
            "fb_api_req_friendly_name": GRAPHQL_FRIENDLY_NAME,
            "server_timestamps": "true",
            "variables": json.dumps(
                {"media_id": media_id}, separators=(",", ":")),
            "doc_id": GRAPHQL_DOC_ID,
        }
        if self._lsd:
            form["lsd"] = self._lsd
        extra = {
            "Content-Type": "application/x-www-form-urlencoded",
            "X-IG-App-ID": APP_ID,
            "X-ASBD-ID": "359341",
            "X-IG-WWW-Claim": "0",
            "X-FB-Friendly-Name": GRAPHQL_FRIENDLY_NAME,
            "X-Requested-With": "XMLHttpRequest",
            "Origin": "https://www.instagram.com",
        }
        csrf = self._csrf or self._session_cookies.get("csrftoken")
        if csrf:
            extra["X-CSRFToken"] = csrf
        if self._lsd:
            extra["X-FB-LSD"] = self._lsd
        url = "https://www.instagram.com/api/graphql"
        body, final_url, _http_code, http_error = self._http_request(
            url,
            self._headers(url, accept="*/*", referer=canonical,
                          extra=extra),
            data=urlencode(form).encode("utf-8"))
        if body is None or not body.strip():
            return None, http_error or "empty response"
        if _is_login_redirect(final_url):
            return None, "redirected to login/home (session invalid or login required)"
        try:
            data = json.loads(body)
        except ValueError:
            status = "non-JSON response (login/error page)"
            return None, f"{http_error}; {status}" if http_error else status
        post, status = _parse_payload(data, code)
        if post and post["media"]:
            return post, "ok"
        if http_error:
            status = f"{http_error}; {status}"
        return post, _short_status(status)

    def _route_a1(self, kind: Optional[str], code: str
                  ) -> Tuple[Optional[Dict[str, Any]], str]:
        canonical = _canonical_url(kind, code)
        url = canonical + "?__a=1&__d=dis"
        extra = {
            "X-IG-App-ID": APP_ID,
            "X-ASBD-ID": "359341",
            "X-IG-WWW-Claim": "0",
            "X-Requested-With": "XMLHttpRequest",
        }
        body, final_url, _http_code, http_error = self._http_request(
            url,
            self._headers(url, accept="application/json,*/*;q=0.8",
                          referer=canonical, extra=extra))
        if body is None or not body.strip():
            return None, http_error or "empty response"
        if _is_login_redirect(final_url):
            return None, "redirected to login/home (session invalid or login required)"
        try:
            data = json.loads(body)
        except ValueError:
            post, status = _parse_html_post(body, code)
            if post and post["media"]:
                return post, status
            status = "non-JSON response (login/error page)"
            return post, f"{http_error}; {status}" if http_error else status
        post, status = _parse_payload(data, code)
        if post and post["media"]:
            return post, "ok"
        if http_error:
            status = f"{http_error}; {status}"
        return post, _short_status(status)

    def _route_oembed(self, kind: Optional[str], code: str
                      ) -> Tuple[Optional[Dict[str, Any]], str]:
        canonical = _canonical_url(kind, code)
        url = ("https://www.instagram.com/api/v1/oembed/?url="
               + quote(canonical, safe=""))
        extra = {
            "X-IG-App-ID": APP_ID,
            "X-ASBD-ID": "359341",
            "X-IG-WWW-Claim": "0",
        }
        body, final_url, _http_code, http_error = self._http_request(
            url,
            self._headers(url, accept="application/json,*/*;q=0.8",
                          referer=canonical, extra=extra))
        if body is None or not body.strip():
            return None, http_error or "empty response"
        if _is_login_redirect(final_url):
            return None, "redirected to login/home (session invalid or login required)"
        try:
            data = json.loads(body)
        except ValueError:
            status = "non-JSON response (login/error page)"
            return None, f"{http_error}; {status}" if http_error else status
        post, status = _parse_oembed(data, code)
        if post and post["media"]:
            return post, status
        if http_error:
            status = f"{http_error}; {status}"
        return post, _short_status(status)

    def _fetch_post(self, url: str, cookies_path: Optional[str] = None
                    ) -> Tuple[Optional[Dict[str, Any]],
                               List[Tuple[str, str]]]:
        kind, code, author_hint = _parse_post_url(url)
        if not code:
            return None, [("url", "not an Instagram post/reel URL")]
        self._session_cookies = _cookie_pairs(cookies_path)
        self._lsd = None
        self._csrf = self._session_cookies.get("csrftoken")
        route_calls = [
            ("embed", lambda: self._route_embed(code)),
            ("page", lambda: self._route_page(kind, code)),
            ("graphql", lambda: self._route_graphql(kind, code)),
            ("__a=1", lambda: self._route_a1(kind, code)),
            ("oembed", lambda: self._route_oembed(kind, code)),
        ]
        routes: List[Tuple[str, str]] = []
        partial = None
        metadata = None
        for name, call in route_calls:
            try:
                post, status = call()
            except Exception as exc:
                post, status = None, _short_status(exc)
            routes.append((name, status))
            if not post:
                continue
            if author_hint and not post["author"]:
                post["author"] = author_hint
            if post["media"] and not post["partial"]:
                return post, routes
            if post["media"]:
                if partial is None or len(post["media"]) > len(
                        partial["media"]):
                    partial = post
            elif metadata is None:
                metadata = post
        result = partial or metadata
        if result and metadata and result is not metadata:
            for key in ("author", "author_name", "caption"):
                if not result.get(key) and metadata.get(key):
                    result[key] = metadata[key]
        return result, routes

    def _unavailable_error(self, routes: List[Tuple[str, str]],
                           cookies_path: Optional[str]) -> str:
        summary = _routes_summary(routes)
        if "geoblock" in summary.lower() or \
                "age-restricted" in summary.lower() or \
                "can't be seen by certain audiences" in summary.lower():
            lead = (
                "Instagram will not serve this post to this server "
                "(geoblocked or age/audience-gated for this connection); "
                "a cookies.txt with a sessionid from an account that can "
                "view it may help")
        elif not cookies_path:
            lead = (
                "Instagram requires login to view this post from this "
                "server — no Instagram cookies were provided; export "
                "cookies.txt while logged in to instagram.com (it must "
                "contain the sessionid cookie) and retry")
        elif "sessionid" not in _cookie_pairs(cookies_path):
            lead = (
                "Instagram requires login to view this post from this "
                "server — the cookies file has no sessionid cookie; "
                "re-export cookies.txt while logged in to instagram.com "
                "and retry")
        else:
            lead = (
                "Could not load this Instagram post — it may be private, "
                "deleted, age/region-gated, or the sessionid cookie has "
                "expired; re-export cookies.txt from an account that can "
                "view it and retry")
        return f"{lead} (routes: {summary})"

    def _post_info(self, post: Dict[str, Any], url: str) -> Dict[str, Any]:
        media = post["media"]
        photos = [entry for entry in media if entry["kind"] == "photo"]
        videos = [entry for entry in media if entry["kind"] == "video"]
        formats = []
        if photos:
            formats.append({
                "format_id": "photos",
                "ext": _ext_from_url(photos[0]["url"], "photo"),
                "width": photos[0].get("width"),
                "height": photos[0].get("height"),
                "filesize": None,
                "photo_count": len(photos),
            })
        seen_variants = set()
        for video in videos:
            for variant in _order_variants(video["variants"], "best"):
                height = variant.get("height")
                width = variant.get("width")
                short_side = min(width, height) if width and height \
                    else height
                format_id = f"{short_side}p" if short_side else "video"
                if format_id in seen_variants and len(videos) == 1:
                    continue
                seen_variants.add(format_id)
                formats.append({
                    "format_id": format_id,
                    "ext": "mp4",
                    "width": variant.get("width"),
                    "height": height,
                    "filesize": None,
                    "bitrate": variant.get("bitrate"),
                })
        author = post["author"]
        caption = post["caption"]
        title = caption.splitlines()[0] if caption else (
            f"@{author}" if author else "Instagram post")
        return {
            "title": title,
            "description": caption,
            "formats": formats,
            "uploader": author,
            "duration": post.get("duration") or 0,
            "photo_count": len(photos),
            "video_count": len(videos),
            "media_count": len(media),
            "media_types": [entry["kind"] for entry in media],
            "thumbnail_only": bool(post.get("thumbnail_only")),
            "partial": bool(post.get("partial")),
            "id": post["code"],
            "webpage_url": url,
            "thumbnail": post.get("thumbnail"),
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
                "noplaylist": True,
            }
            target = impersonation.api_target()
            if target is not None:
                ydl_opts["impersonate"] = target
            if cookies_path and os.path.exists(str(cookies_path)):
                ydl_opts["cookiefile"] = str(cookies_path)
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)
            entries = [entry for entry in (info.get("entries") or [])
                       if entry]
            photo_count = 0
            video_count = 0
            if entries:
                for entry in entries:
                    if entry.get("formats"):
                        video_count += 1
                    else:
                        photo_count += 1
            elif info.get("formats"):
                video_count = 1
            return {
                "title": info.get("title", "Instagram post"),
                "description": info.get("description", ""),
                "formats": self._normalize_formats(info.get("formats", [])),
                "uploader": info.get("uploader") or info.get("channel", ""),
                "duration": info.get("duration", 0),
                "photo_count": photo_count,
                "video_count": video_count,
                "media_count": photo_count + video_count,
                "media_types": (["photo"] * photo_count
                                + ["video"] * video_count),
                "id": str(info.get("id") or ""),
                "webpage_url": url,
                "thumbnail": info.get("thumbnail"),
            }
        except Exception as exc:
            return {"error": str(exc), "formats": []}

    def extract_info(self, url: str, cookies_path: Optional[str] = None,
                     **kwargs) -> Dict[str, Any]:
        if cookies_path is None:
            cookies_path = kwargs.get("cookies")
        post, routes = self._fetch_post(url, cookies_path)
        if post and post["media"]:
            return self._post_info(post, url)
        result = self._extract_info_ytdlp(url, cookies_path)
        if not result.get("error"):
            return result
        return {
            "error": (
                f"{self._unavailable_error(routes, cookies_path)} "
                f"(yt-dlp fallback also failed: "
                f"{str(result['error'])[:200]})"),
            "formats": [],
        }

    def _normalize_formats(self, formats: list) -> list:
        normalized = []
        for fmt in formats:
            normalized.append({
                "format_id": fmt.get("format_id", ""),
                "ext": fmt.get("ext", "mp4"),
                "height": fmt.get("height"),
                "width": fmt.get("width"),
                "filesize": fmt.get("filesize"),
                "bitrate": fmt.get("tbr"),
            })
        return normalized

    def get_default_format(self) -> str:
        return "best"

    def download(self, url: str, outdir: str, fmt: str = "best",
                 cookies=None, progress_cb=None, **kwargs):
        cookies_path = cookies or kwargs.get("cookies_path")
        try:
            os.makedirs(outdir, exist_ok=True)
            post, routes = self._fetch_post(url, cookies_path)
            if post and post["media"]:
                return self._download_media(post, outdir, fmt, progress_cb)
            direct_error = self._unavailable_error(routes, cookies_path)
            author = post["author"] if post else ""
            ok, message = self._download_ytdlp(
                url, outdir, fmt, cookies_path, progress_cb, author=author)
            if ok:
                return True, message
            return False, (
                f"{direct_error} (yt-dlp fallback also failed: "
                f"{message[:200]})")
        except InterruptedError:
            return False, "cancelled"
        except Exception as exc:
            return False, f"instagram download failed: {exc}"

    def _folder_name(self, post: Dict[str, Any]) -> str:
        author = _safe_component(post["author"], "instagram")
        code = _safe_component(post["code"], "post")
        return f"{author}_{code}"

    def _download_media(self, post: Dict[str, Any], outdir: str,
                        fmt: str, progress_cb) -> Tuple[bool, str]:
        folder_name = self._folder_name(post)
        folder = os.path.join(outdir, folder_name)
        os.makedirs(folder, exist_ok=True)
        media = post["media"]
        total = len(media)
        saved = 0
        skipped = 0
        completed_bytes = 0
        failed: List[int] = []
        last_error = None
        for index, entry in enumerate(media, 1):
            try:
                size, was_existing, _name = self._download_one(
                    entry, folder, index, total, completed_bytes,
                    fmt, progress_cb)
            except InterruptedError:
                raise
            except Exception as exc:
                failed.append(index)
                last_error = str(exc)
                continue
            saved += 1
            if was_existing:
                skipped += 1
            completed_bytes += size
            if progress_cb:
                progress_cb(
                    round(100.0 * index / total, 1),
                    f"{index}/{total} file(s)", None,
                    completed_bytes,
                    completed_bytes if index == total else None)
        photos = sum(1 for entry in media if entry["kind"] == "photo")
        videos = total - photos
        kinds = []
        if photos:
            kinds.append(f"{photos} photo(s)")
        if videos:
            kinds.append(f"{videos} video(s)")
        kind_text = ", ".join(kinds)
        if saved == 0:
            return False, (
                "Could not download Instagram media — the CDN was "
                f"unreachable from this server (last error: {last_error}). "
                "Download in a normal browser instead.")
        if failed:
            return False, (
                f"Downloaded {saved}/{total} file(s) ({kind_text}) to "
                f"{folder_name}/; {len(failed)} failed (item "
                f"{', '.join(str(number) for number in failed)}) — "
                f"retry to fetch the rest (last error: {last_error})")
        if progress_cb:
            progress_cb(100.0, "downloaded", None,
                        completed_bytes, completed_bytes)
        message = (
            f"Downloaded {saved}/{total} file(s) ({kind_text}) "
            f"to {folder_name}/")
        if skipped:
            message += f" ({skipped} already present)"
        if post.get("thumbnail_only"):
            message += " (thumbnail only — full media was gated)"
        elif post.get("partial"):
            message += " (partial: page metadata only)"
        return True, message

    def _download_one(self, entry: Dict[str, Any], folder: str,
                      index: int, total: int, completed_bytes: int,
                      fmt: str, progress_cb) -> Tuple[int, bool, str]:
        tier, _cap = _format_tier(fmt)
        kind = entry["kind"]
        if tier == "audio" and kind == "video":
            existing = _existing_file(folder, index, AUDIO_EXTENSIONS)
            if existing:
                return os.path.getsize(existing), True, os.path.basename(
                    existing)
            urls = [variant["url"] for variant in _order_variants(
                entry["variants"], "worst")]
            source, _size = self._stream_file(
                urls, folder, f"{index:02d}.audio-src", "video",
                index, total, completed_bytes, progress_cb)
            dest = os.path.join(folder, f"{index:02d}.mp3")
            try:
                proc = subprocess.run(
                    ["ffmpeg", "-y", "-i", source, "-vn",
                     "-codec:a", "libmp3lame", "-q:a", "2", dest],
                    capture_output=True, text=True, timeout=600)
                if proc.returncode != 0 or not (
                        os.path.isfile(dest) and os.path.getsize(dest) > 0):
                    raise RuntimeError(
                        (proc.stderr or "ffmpeg failed").strip()[-200:])
            except BaseException:
                try:
                    os.remove(dest)
                except OSError:
                    pass
                raise
            finally:
                try:
                    os.remove(source)
                except OSError:
                    pass
            return os.path.getsize(dest), False, os.path.basename(dest)
        extensions = IMAGE_EXTENSIONS if kind == "photo" \
            else VIDEO_EXTENSIONS
        existing = _existing_file(folder, index, extensions)
        if existing:
            return os.path.getsize(existing), True, os.path.basename(existing)
        if kind == "video":
            urls = [variant["url"] for variant in _order_variants(
                entry["variants"], fmt)]
        else:
            urls = list(entry["urls"])
        dest, size = self._stream_file(
            urls, folder, f"{index:02d}", kind, index, total,
            completed_bytes, progress_cb)
        return size, False, os.path.basename(dest)

    def _stream_file(self, urls: List[str], folder: str, stem: str,
                     kind: str, index: int, total: int,
                     completed_bytes: int,
                     progress_cb) -> Tuple[str, int]:
        headers = {
            "User-Agent": BROWSER_UA,
            "Accept": ("image/avif,image/webp,image/png,image/jpeg,*/*;q=0.8"
                       if kind == "photo" else "video/*,*/*;q=0.8"),
            "Referer": "https://www.instagram.com/",
        }
        last_error = None
        for media_url in urls:
            part_path = None
            try:
                request = Request(media_url, headers=headers)
                with urlopen(request, timeout=30) as response:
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
                        table = CONTENT_TYPE_EXTENSIONS if kind == "photo" \
                            else VIDEO_CONTENT_TYPE_EXTENSIONS
                        ext = table.get(media_type)
                        if ext is None and media_type not in (
                                "application/octet-stream",
                                "binary/octet-stream", ""):
                            raise ValueError(
                                f"CDN returned {media_type} instead of "
                                f"{kind}")
                    dest = os.path.join(
                        folder, f"{stem}.{ext or _ext_from_url(media_url, kind)}")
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
                                    fraction = (
                                        downloaded / content_length
                                        if content_length else 0.0)
                                    fraction = min(fraction, 1.0)
                                    elapsed = max(now - started, 0.001)
                                    progress_cb(
                                        round(
                                            100.0 * ((index - 1) + fraction)
                                            / total, 1),
                                        _speed_label(downloaded / elapsed),
                                        None,
                                        completed_bytes + downloaded, None)
                if downloaded == 0:
                    raise ValueError("CDN returned an empty file")
                if content_length is not None \
                        and downloaded != content_length:
                    raise ValueError(
                        f"incomplete transfer ({downloaded}/"
                        f"{content_length} bytes)")
                os.replace(part_path, dest)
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

    def _download_ytdlp(self, url, outdir, fmt, cookies, progress_cb,
                        author: str = ""):
        _kind, code, author_hint = _parse_post_url(url)
        author = author or author_hint or ""
        if author and code:
            folder = os.path.join(
                outdir,
                f"{_safe_component(author, 'instagram')}_"
                f"{_safe_component(code, 'post')}")
            outtpl = os.path.join(folder, "01.%(ext)s")
        else:
            outtpl = os.path.join(
                outdir, "%(uploader)s_%(id)s", "01.%(ext)s")
        selector = fmt or "best"
        cmd = ["yt-dlp", "--newline", "-o", outtpl, "-f", selector,
               "--socket-timeout", "30", "--continue", "--no-playlist",
               "--retries", "10", "--fragment-retries", "10",
               "--concurrent-fragments", "4"]
        tier, _cap = _format_tier(selector)
        if tier == "audio":
            cmd += ["--extract-audio", "--audio-format", "mp3"]
        if cookies and os.path.exists(str(cookies)):
            cmd += ["--cookies", str(cookies)]
        cmd += impersonation.cli_args()
        if shutil.which("node"):
            cmd += ["--js-runtimes", "node"]
        cmd += [url]

        def _line(line):
            if progress_cb:
                pct, speed, downloaded, total = _parse_progress(line)
                if pct is not None or downloaded is not None:
                    progress_cb(pct, speed, None, downloaded, total)

        rc, lines, timed_out = _run_streaming(cmd, timeout=900, line_cb=_line)
        if timed_out:
            return False, "yt-dlp timed out after 900 seconds"
        if rc == 0:
            return True, "Downloaded via yt-dlp"
        err_line = next((line for line in reversed(lines)
                         if "ERROR" in line),
                        lines[-1] if lines else "see logs")
        return False, f"yt-dlp failed: {err_line[:200]}"
