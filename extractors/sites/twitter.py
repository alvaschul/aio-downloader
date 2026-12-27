import html as html_lib
import json
import math
import os
import re
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from urllib.request import Request, urlopen

from .. import impersonation
from ..base import BaseExtractor, ExtractorInfo

API_UA = "aio-downloader/1.0"
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
HOSTS = frozenset({
    "x.com", "www.x.com", "mobile.x.com",
    "twitter.com", "www.twitter.com", "mobile.twitter.com",
})
IMAGE_EXTENSIONS = frozenset({"jpg", "png", "webp", "gif"})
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
AUDIO_EXTENSIONS = frozenset({"mp3", "m4a", "aac", "ogg", "wav"})
_CHUNK = 64 * 1024
_BASE36 = "0123456789abcdefghijklmnopqrstuvwxyz"


def _host(url: str) -> str:
    return (urlparse(url or "").hostname or "").lower().rstrip(".")


def _parse_status_url(url: str) -> Tuple[Optional[str], Optional[str]]:
    if _host(url) not in HOSTS:
        return None, None
    path = urlparse(url or "").path or ""
    match = re.match(r"^/([A-Za-z0-9_]{1,15})/status/(\d+)", path)
    if match:
        author = match.group(1)
        return (None if author == "i" else author), match.group(2)
    match = re.match(r"^/i/(?:web/)?status/(\d+)", path)
    if match:
        return None, match.group(1)
    return None, None


def _syndication_token(tweet_id: str) -> str:
    value = (float(tweet_id) / 1e15) * math.pi
    integer = int(value)
    fraction = value - integer
    int_digits = []
    number = integer
    if number == 0:
        int_digits = [0]
    while number > 0:
        int_digits.append(number % 36)
        number //= 36
    int_digits.reverse()
    frac_digits = []
    if fraction > 0:
        delta = math.ulp(value) / 2
        while fraction > delta and len(frac_digits) < 40:
            fraction *= 36
            delta *= 36
            digit = int(fraction)
            frac_digits.append(digit)
            fraction -= digit
        if frac_digits and (fraction > 0.5 or (
                fraction == 0.5 and frac_digits[-1] % 2 == 1)):
            index = len(frac_digits) - 1
            while index >= 0 and frac_digits[index] == 35:
                frac_digits[index] = 0
                index -= 1
            if index >= 0:
                frac_digits[index] += 1
            else:
                index = len(int_digits) - 1
                while index >= 0 and int_digits[index] == 35:
                    int_digits[index] = 0
                    index -= 1
                if index >= 0:
                    int_digits[index] += 1
                else:
                    int_digits.insert(0, 1)
        while frac_digits and frac_digits[-1] == 0:
            frac_digits.pop()
    text = "".join(_BASE36[digit] for digit in int_digits)
    if frac_digits:
        text += "." + "".join(_BASE36[digit] for digit in frac_digits)
    return re.sub(r"0+|\.", "", text)


def _as_int(value: Any) -> Optional[int]:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _clean_text(value: Any) -> str:
    return html_lib.unescape(str(value or "")).strip()


def _safe_component(value: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "")).strip("._")
    return cleaned or fallback


def _short_status(text: Any, limit: int = 140) -> str:
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(cleaned) > limit:
        cleaned = cleaned[:limit - 1].rstrip() + "…"
    return cleaned or "failed"


def _routes_summary(routes: List[Tuple[str, str]]) -> str:
    return "; ".join(f"{name}: {status}" for name, status in routes)


def _photo_alternates(url: str) -> List[str]:
    parsed = urlparse(url or "")
    if (parsed.hostname or "").lower() != "pbs.twimg.com":
        return [url] if url else []
    query = dict(parse_qsl(parsed.query))
    fmt = (query.get("format") or "").lower()
    if fmt not in IMAGE_EXTENSIONS:
        match = re.search(r"\.([A-Za-z0-9]+)$", parsed.path or "")
        fmt = match.group(1).lower() if match else "jpg"
        if fmt == "jpeg":
            fmt = "jpg"
        if fmt not in IMAGE_EXTENSIONS:
            fmt = "jpg"
    alternates = []
    for name in ("orig", "large"):
        upgraded = urlunparse(parsed._replace(
            query=urlencode({"format": fmt, "name": name})))
        if upgraded not in alternates:
            alternates.append(upgraded)
    if url not in alternates:
        alternates.append(url)
    return alternates


def _photo_ext(url: str) -> str:
    parsed = urlparse(url or "")
    fmt = (dict(parse_qsl(parsed.query)).get("format") or "").lower()
    if fmt == "jpeg":
        fmt = "jpg"
    if fmt in IMAGE_EXTENSIONS:
        return fmt
    match = re.search(r"\.([A-Za-z0-9]+)$", parsed.path or "")
    if match:
        ext = match.group(1).lower()
        if ext == "jpeg":
            ext = "jpg"
        if ext in IMAGE_EXTENSIONS:
            return ext
    return "jpg"


def _variant_dims(url: str) -> Tuple[Optional[int], Optional[int]]:
    match = re.search(r"/(\d+)x(\d+)/", url or "")
    if match:
        return int(match.group(1)), int(match.group(2))
    return None, None


def _normalize_variants(raw_variants: Any, fallback_url: str = "",
                        width: Any = None, height: Any = None
                        ) -> List[Dict[str, Any]]:
    variants = []
    seen = set()
    if isinstance(raw_variants, list):
        for entry in raw_variants:
            if not isinstance(entry, dict):
                continue
            url = str(entry.get("url") or "").strip()
            content_type = str(
                entry.get("content_type") or entry.get("contentType")
                or "").lower()
            if not url.startswith(("http://", "https://")) or url in seen:
                continue
            if content_type and not content_type.startswith("video/"):
                continue
            if ".m3u8" in urlparse(url).path.lower():
                continue
            seen.add(url)
            var_width, var_height = _variant_dims(url)
            variants.append({
                "url": url,
                "bitrate": _as_int(entry.get("bitrate")),
                "width": var_width,
                "height": var_height,
            })
    if not variants and fallback_url.startswith(("http://", "https://")):
        var_width, var_height = _variant_dims(fallback_url)
        variants.append({
            "url": fallback_url,
            "bitrate": None,
            "width": var_width or _as_int(width),
            "height": var_height or _as_int(height),
        })
    for variant in variants:
        if variant["width"] is None:
            variant["width"] = _as_int(width)
        if variant["height"] is None:
            variant["height"] = _as_int(height)
    return variants


def _empty_tweet() -> Dict[str, Any]:
    return {
        "id": "",
        "author": "",
        "author_name": "",
        "text": "",
        "photos": [],
        "videos": [],
        "quoted": None,
        "protected": False,
        "sensitive": False,
    }


def _add_media(tweet: Dict[str, Any], media_type: str, url: str,
               width: Any = None, height: Any = None,
               variants: Optional[List[Dict[str, Any]]] = None,
               duration: Any = None, thumbnail: str = "",
               media_id: str = "") -> None:
    if not url.startswith(("http://", "https://")):
        return
    kind = str(media_type or "").lower()
    if kind in ("photo", "image"):
        if any(photo["url"] == url for photo in tweet["photos"]):
            return
        if media_id and any(
                photo.get("media_id") == media_id
                for photo in tweet["photos"]):
            return
        tweet["photos"].append({
            "url": url,
            "width": _as_int(width),
            "height": _as_int(height),
            "media_id": media_id,
        })
    elif kind in ("video", "animated_gif", "gif"):
        if any(video["url"] == url for video in tweet["videos"]):
            return
        if media_id and any(
                video.get("media_id") == media_id
                for video in tweet["videos"]):
            return
        tweet["videos"].append({
            "url": url,
            "width": _as_int(width),
            "height": _as_int(height),
            "variants": variants or _normalize_variants(
                None, url, width, height),
            "duration": duration,
            "thumbnail": thumbnail,
            "gif": kind in ("animated_gif", "gif"),
            "media_id": media_id,
        })


def _parse_syndication_media(tweet: Dict[str, Any], node: Dict[str, Any]
                             ) -> None:
    media_lists = []
    details = node.get("mediaDetails")
    if isinstance(details, list):
        media_lists.append(details)
    for key in ("extended_entities", "entities"):
        container = node.get(key)
        if isinstance(container, dict) and isinstance(
                container.get("media"), list):
            media_lists.append(container["media"])
    for media_list in media_lists:
        for entry in media_list:
            if not isinstance(entry, dict):
                continue
            original = entry.get("original_info")
            if not isinstance(original, dict):
                original = {}
            sizes = entry.get("sizes")
            large = sizes.get("large") if isinstance(sizes, dict) else None
            if not isinstance(large, dict):
                large = {}
            width = original.get("width") or large.get("w")
            height = original.get("height") or large.get("h")
            video_info = entry.get("video_info")
            if not isinstance(video_info, dict):
                video_info = {}
            duration = None
            millis = _as_int(video_info.get("duration_millis"))
            if millis:
                duration = round(millis / 1000, 3)
            _add_media(
                tweet,
                str(entry.get("type") or ""),
                str(entry.get("media_url_https")
                    or entry.get("media_url") or ""),
                width=width,
                height=height,
                variants=_normalize_variants(
                    video_info.get("variants"), "", width, height),
                duration=duration,
                thumbnail=str(entry.get("media_url_https") or ""),
                media_id=str(entry.get("id_str") or entry.get("id") or ""),
            )


def _parse_syndication(node: Any) -> Tuple[Optional[Dict[str, Any]], str]:
    if not isinstance(node, dict) or not node:
        return None, "unexpected response"
    typename = str(node.get("__typename") or "")
    if typename and typename != "Tweet":
        tombstone = node.get("tombstone")
        text = ""
        if isinstance(tombstone, dict):
            rich = tombstone.get("text")
            if isinstance(rich, dict):
                text = _clean_text(rich.get("text"))
            else:
                text = _clean_text(rich)
        detail = f": {text}" if text else ""
        return None, _short_status(
            f"post unavailable ({typename}){detail} — it may be "
            "deleted, protected, or from a suspended account")
    tweet = _empty_tweet()
    tweet["id"] = str(node.get("id_str") or node.get("id") or "")
    user = node.get("user")
    if isinstance(user, dict):
        tweet["author"] = str(user.get("screen_name") or "").lstrip("@")
        tweet["author_name"] = _clean_text(user.get("name"))
        tweet["protected"] = bool(user.get("protected"))
    tweet["text"] = _clean_text(
        node.get("full_text") or node.get("text"))
    tweet["sensitive"] = bool(node.get("possibly_sensitive"))
    _parse_syndication_media(tweet, node)
    for key in ("quoted_tweet", "quoted_status"):
        quoted_node = node.get(key)
        if isinstance(quoted_node, dict) and quoted_node:
            quoted, _status = _parse_syndication(quoted_node)
            if quoted:
                tweet["quoted"] = quoted
            break
    if not tweet["id"] and not tweet["text"] and not _has_media(tweet):
        return None, "no post data in response"
    return tweet, "ok"


def _parse_fx(node: Any) -> Tuple[Optional[Dict[str, Any]], str]:
    if not isinstance(node, dict):
        return None, "unexpected response"
    code = _as_int(node.get("code"))
    raw = node.get("tweet")
    if not isinstance(raw, dict) or not raw:
        message = _clean_text(node.get("message"))
        detail = f" {message}" if message else ""
        if code == 401:
            return None, _short_status(
                f"protected post (FxTwitter {code}{detail})")
        if code == 404:
            return None, _short_status(
                f"not found (FxTwitter {code}{detail}) — deleted, "
                "protected, or sensitive post")
        return None, _short_status(
            f"no post data (FxTwitter {code or '?'}{detail})")
    tweet = _parse_fx_tweet(raw)
    return tweet, "ok"


def _parse_fx_tweet(raw: Dict[str, Any]) -> Dict[str, Any]:
    tweet = _empty_tweet()
    tweet["id"] = str(raw.get("id") or "")
    author = raw.get("author")
    if isinstance(author, dict):
        tweet["author"] = str(author.get("screen_name") or "").lstrip("@")
        tweet["author_name"] = _clean_text(author.get("name"))
        tweet["protected"] = bool(author.get("protected"))
    tweet["text"] = _clean_text(raw.get("text"))
    tweet["sensitive"] = bool(raw.get("possibly_sensitive"))
    media = raw.get("media")
    if isinstance(media, dict):
        entries = media.get("all")
        if not isinstance(entries, list) or not entries:
            entries = []
            for key in ("photos", "videos", "gifs"):
                value = media.get(key)
                if isinstance(value, list):
                    entries.extend(value)
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            duration = entry.get("duration")
            try:
                duration = float(duration) if duration is not None else None
            except (TypeError, ValueError):
                duration = None
            _add_media(
                tweet,
                str(entry.get("type") or ""),
                str(entry.get("url") or ""),
                width=entry.get("width"),
                height=entry.get("height"),
                variants=_normalize_variants(
                    entry.get("variants"), str(entry.get("url") or ""),
                    entry.get("width"), entry.get("height")),
                duration=duration,
                thumbnail=str(entry.get("thumbnail_url") or ""),
                media_id=str(entry.get("id") or ""),
            )
    quoted_raw = raw.get("quote")
    if isinstance(quoted_raw, dict) and quoted_raw:
        tweet["quoted"] = _parse_fx_tweet(quoted_raw)
    return tweet


def _parse_vx(node: Any) -> Tuple[Optional[Dict[str, Any]], str]:
    if not isinstance(node, dict) or not node:
        return None, "unexpected response"
    if node.get("error") and not node.get("tweetID"):
        return None, _short_status(
            f"not found (VxTwitter: {_clean_text(node.get('error'))}) — "
            "deleted, protected, or sensitive post")
    tweet = _parse_vx_tweet(node)
    if not tweet["id"] and not tweet["text"] and not _has_media(tweet):
        return None, "no post data in response"
    return tweet, "ok"


def _parse_vx_tweet(raw: Dict[str, Any]) -> Dict[str, Any]:
    tweet = _empty_tweet()
    tweet["id"] = str(raw.get("tweetID") or raw.get("conversationID") or "")
    tweet["author"] = str(raw.get("user_screen_name") or "").lstrip("@")
    tweet["author_name"] = _clean_text(raw.get("user_name"))
    tweet["text"] = _clean_text(raw.get("text"))
    tweet["sensitive"] = bool(raw.get("possibly_sensitive"))
    extended = raw.get("media_extended")
    if isinstance(extended, list):
        for entry in extended:
            if not isinstance(entry, dict):
                continue
            size = entry.get("size")
            if not isinstance(size, dict):
                size = {}
            duration = None
            millis = _as_int(entry.get("duration_millis"))
            if millis:
                duration = round(millis / 1000, 3)
            _add_media(
                tweet,
                str(entry.get("type") or ""),
                str(entry.get("url") or ""),
                width=size.get("width"),
                height=size.get("height"),
                duration=duration,
                thumbnail=str(entry.get("thumbnail_url") or ""),
                media_id=str(entry.get("id_str") or entry.get("id") or ""),
            )
    if not _has_media(tweet):
        urls = raw.get("mediaURLs")
        if isinstance(urls, list):
            for url in urls:
                url = str(url or "")
                if "video.twimg.com" in url or url.endswith(".mp4"):
                    _add_media(tweet, "video", url)
                elif url:
                    _add_media(tweet, "photo", url)
    quoted_raw = raw.get("qrt")
    if isinstance(quoted_raw, dict) and quoted_raw:
        tweet["quoted"] = _parse_vx_tweet(quoted_raw)
    return tweet


def _has_media(tweet: Optional[Dict[str, Any]]) -> bool:
    return bool(tweet and (tweet["photos"] or tweet["videos"]))


def _effective_media(tweet: Dict[str, Any]
                     ) -> Tuple[List[Dict[str, Any]],
                                List[Dict[str, Any]], bool]:
    if tweet["photos"] or tweet["videos"]:
        return tweet["photos"], tweet["videos"], False
    quoted = tweet.get("quoted")
    if quoted and (quoted["photos"] or quoted["videos"]):
        return quoted["photos"], quoted["videos"], True
    return [], [], False


def _format_tier(fmt: Optional[str]) -> Tuple[str, Optional[int]]:
    value = (fmt or "best").strip().lower()
    if value in ("audio", "bestaudio", "worstaudio"):
        return "audio", None
    if value.startswith("bestaudio") and "height" not in value:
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
        eligible = [variant for variant in variants
                    if (variant.get("height") or 0) <= cap]
        above = [variant for variant in variants
                 if (variant.get("height") or 0) > cap]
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


class TwitterExtractor(BaseExtractor):

    info = ExtractorInfo(
        name="twitter",
        domains=["twitter.com", "x.com", "www.twitter.com", "www.x.com"],
        requires_auth=False,
        supports_playlists=False,
        description="Twitter/X photo & video extractor"
    )

    def can_extract(self, url: str) -> bool:
        _author, tweet_id = _parse_status_url(url)
        return tweet_id is not None

    def _http_get_json(self, url: str, headers: Dict[str, str],
                       timeout: int = 20
                       ) -> Tuple[Optional[Any], Optional[str]]:
        try:
            request = Request(url, headers=headers)
            with urlopen(request, timeout=timeout) as response:
                body = response.read(5_000_001)
        except HTTPError as exc:
            try:
                body = exc.read(5_000_001)
            except Exception:
                body = b""
            if body:
                try:
                    return json.loads(body.decode("utf-8", "ignore")), \
                        f"HTTP {exc.code}"
                except ValueError:
                    pass
            return None, f"HTTP {exc.code}"
        except Exception as exc:
            return None, _short_status(exc)
        if len(body) > 5_000_000:
            return None, "response too large"
        try:
            return json.loads(body.decode("utf-8", "ignore")), None
        except ValueError:
            return None, "non-JSON response (bot challenge or block page)"

    def _route_syndication(self, tweet_id: str
                           ) -> Tuple[Optional[Dict[str, Any]], str]:
        query = urlencode({
            "id": tweet_id,
            "lang": "en",
            "token": _syndication_token(tweet_id),
        })
        url = f"https://cdn.syndication.twimg.com/tweet-result?{query}"
        headers = {
            "User-Agent": BROWSER_UA,
            "Accept": "application/json",
            "Origin": "https://platform.twitter.com",
            "Referer": "https://platform.twitter.com/",
        }
        data, http_error = self._http_get_json(url, headers)
        if data is None:
            return None, http_error or "empty response"
        if isinstance(data, dict) and data.get("error") and not (
                data.get("id_str") or data.get("__typename")):
            status = _short_status(
                f"{http_error + '; ' if http_error else ''}"
                f"{_clean_text(data.get('error'))}")
            return None, status
        tweet, status = _parse_syndication(data)
        if tweet and _has_media(tweet):
            return tweet, "ok"
        if http_error and status == "ok":
            status = http_error
        return tweet, _short_status(status)

    def _route_fx(self, tweet_id: str
                  ) -> Tuple[Optional[Dict[str, Any]], str]:
        url = f"https://api.fxtwitter.com/status/{tweet_id}"
        headers = {"User-Agent": API_UA, "Accept": "application/json"}
        data, http_error = self._http_get_json(url, headers)
        if data is None:
            return None, http_error or "empty response"
        tweet, status = _parse_fx(data)
        if tweet and _has_media(tweet):
            return tweet, "ok"
        if http_error and status == "ok":
            status = http_error
        return tweet, _short_status(status)

    def _route_vx(self, author: Optional[str], tweet_id: str
                  ) -> Tuple[Optional[Dict[str, Any]], str]:
        url = (f"https://api.vxtwitter.com/{author or 'i'}"
               f"/status/{tweet_id}")
        headers = {"User-Agent": API_UA, "Accept": "application/json"}
        data, http_error = self._http_get_json(url, headers)
        if data is None:
            return None, http_error or "empty response"
        tweet, status = _parse_vx(data)
        if tweet and _has_media(tweet):
            return tweet, "ok"
        if http_error and status == "ok":
            status = http_error
        return tweet, _short_status(status)

    def _fetch_tweet(self, url: str
                     ) -> Tuple[Optional[Dict[str, Any]],
                                List[Tuple[str, str]]]:
        author, tweet_id = _parse_status_url(url)
        if not tweet_id:
            return None, [("url", "not an X/Twitter status URL")]
        route_calls = [
            ("syndication", lambda: self._route_syndication(tweet_id)),
            ("fxtwitter", lambda: self._route_fx(tweet_id)),
            ("vxtwitter", lambda: self._route_vx(author, tweet_id)),
        ]
        routes: List[Tuple[str, str]] = []
        fallback = None
        for name, call in route_calls:
            try:
                tweet, status = call()
            except Exception as exc:
                tweet, status = None, _short_status(exc)
            if tweet:
                if not tweet["id"]:
                    tweet["id"] = tweet_id
                if not tweet["author"] and author:
                    tweet["author"] = author
                photos, videos, _quoted = _effective_media(tweet)
                if photos or videos:
                    routes.append((name, "ok"))
                    return tweet, routes
                if fallback is None:
                    fallback = tweet
                routes.append((name, "ok (no media in post)"))
                continue
            routes.append((name, status))
        return fallback, routes

    def _unavailable_error(self, routes: List[Tuple[str, str]]) -> str:
        return (
            "Could not load this X/Twitter post — it may be protected, "
            "deleted, sensitive, or from a suspended account; a "
            "cookies.txt from an account that can view it may help "
            f"for video posts (routes: {_routes_summary(routes)})")

    def _tweet_info(self, tweet: Dict[str, Any], url: str
                    ) -> Dict[str, Any]:
        photos, videos, from_quoted = _effective_media(tweet)
        author = tweet["author"]
        text = tweet["text"]
        if not text and from_quoted and tweet.get("quoted"):
            text = tweet["quoted"]["text"]
        title = text or (f"@{author}" if author else "X post")
        formats = []
        if photos:
            formats.append({
                "format_id": "photos",
                "ext": _photo_ext(photos[0]["url"]),
                "width": photos[0].get("width"),
                "height": photos[0].get("height"),
                "filesize": None,
                "photo_count": len(photos),
            })
        for video in videos:
            for variant in _order_variants(video["variants"], "best"):
                height = variant.get("height")
                bitrate = variant.get("bitrate")
                formats.append({
                    "format_id": (
                        f"{height}p" if height
                        else f"{bitrate // 1000}k" if bitrate else "video"),
                    "ext": "mp4",
                    "width": variant.get("width"),
                    "height": height,
                    "filesize": None,
                    "bitrate": bitrate,
                })
        thumbnail = None
        if photos:
            thumbnail = _photo_alternates(photos[0]["url"])[-1]
        elif videos:
            thumbnail = videos[0].get("thumbnail") or None
        duration = 0
        if videos and videos[0].get("duration"):
            duration = videos[0]["duration"]
        return {
            "title": title,
            "description": text,
            "formats": formats,
            "uploader": author,
            "duration": duration,
            "photo_count": len(photos),
            "id": tweet["id"],
            "webpage_url": url,
            "thumbnail": thumbnail,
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
                "title": info.get("title", "Twitter Video"),
                "description": info.get("description", ""),
                "formats": self._normalize_formats(info.get("formats", [])),
                "uploader": info.get("uploader", ""),
                "duration": info.get("duration", 0),
                "photo_count": 0,
                "id": str(info.get("id") or ""),
                "webpage_url": url,
                "thumbnail": info.get("thumbnail"),
            }
        except Exception as exc:
            return {"error": str(exc), "formats": []}

    def extract_info(self, url: str, cookies_path: Optional[str] = None,
                     **kwargs) -> Dict[str, Any]:
        tweet, routes = self._fetch_tweet(url)
        if tweet:
            return self._tweet_info(tweet, url)
        result = self._extract_info_ytdlp(url, cookies_path)
        if not result.get("error"):
            return result
        return {
            "error": (
                f"{self._unavailable_error(routes)} "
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
                "bitrate": fmt.get("tbr"),
            })
        return normalized

    def get_default_format(self) -> str:
        return "best"

    def download(self, url: str, outdir: str, fmt: str = "best",
                 cookies_path: Optional[str] = None,
                 progress_cb=None, **kwargs) -> Tuple[bool, str]:
        os.makedirs(outdir, exist_ok=True)
        tweet, routes = self._fetch_tweet(url)
        if tweet:
            photos, videos, _from_quoted = _effective_media(tweet)
            if photos and not videos:
                return self._download_photos(
                    tweet, photos, outdir, progress_cb)
            if videos and not photos:
                ok, message = self._download_videos(
                    tweet, videos, outdir, fmt, progress_cb)
                if ok:
                    return ok, message
                direct_error = message
            elif photos and videos:
                return self._download_mixed(
                    tweet, photos, videos, outdir, fmt, progress_cb)
            else:
                return False, (
                    "This X/Twitter post has no photos or video to "
                    f"download (routes: {_routes_summary(routes)})")
        else:
            direct_error = self._unavailable_error(routes)
        ok, message = self._download_ytdlp(
            url, outdir, fmt, cookies_path, progress_cb)
        if ok:
            return ok, message
        return False, (
            f"{direct_error} (yt-dlp fallback also failed: "
            f"{message[:200]})")

    def _folder_name(self, tweet: Dict[str, Any]) -> str:
        author = _safe_component(tweet["author"], "x")
        tweet_id = _safe_component(tweet["id"], "post")
        return f"{author}_{tweet_id}"

    def _download_photos(self, tweet: Dict[str, Any],
                         photos: List[Dict[str, Any]], outdir: str,
                         progress_cb) -> Tuple[bool, str]:
        folder_name = self._folder_name(tweet)
        folder = os.path.join(outdir, folder_name)
        os.makedirs(folder, exist_ok=True)
        total = len(photos)
        saved = 0
        skipped = 0
        completed_bytes = 0
        failed: List[int] = []
        last_error = None
        for index, photo in enumerate(photos, 1):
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
            for image_url in _photo_alternates(photo["url"]):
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
                "Could not download X/Twitter photos — the image CDN "
                f"was unreachable from this server (last error: "
                f"{last_error}). Download in a normal browser instead.")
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
            "User-Agent": API_UA,
            "Accept": "image/avif,image/webp,image/png,image/jpeg,*/*;q=0.8",
            "Referer": "https://x.com/",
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
                    media_type = content_type.split(
                        ";", 1)[0].strip().lower()
                    if not media_type.startswith("image/") and media_type \
                            not in ("application/octet-stream",
                                    "binary/octet-stream"):
                        raise ValueError(
                            f"image CDN returned "
                            f"{media_type or 'unknown content'}")
                ext = (CONTENT_TYPE_EXTENSIONS.get(
                    (content_type or "").split(";", 1)[0].strip().lower())
                    or _photo_ext(image_url))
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
                                    100.0 * ((index - 1) + fraction)
                                    / total, 1),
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

    def _stream_video(self, urls: List[str], outdir: str, stem: str,
                      progress_cb) -> Tuple[str, int]:
        headers = {
            "User-Agent": API_UA,
            "Accept": "video/*,*/*;q=0.8",
            "Referer": "https://x.com/",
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
                        ext = VIDEO_CONTENT_TYPE_EXTENSIONS.get(media_type)
                        if ext is None and media_type not in (
                                "application/octet-stream",
                                "binary/octet-stream", ""):
                            raise ValueError(
                                f"video CDN returned {media_type} "
                                "instead of video")
                    if ext is None:
                        match = re.search(
                            r"\.([A-Za-z0-9]+)$",
                            urlparse(media_url).path or "")
                        if match and match.group(1).lower() in (
                                "mp4", "mov", "webm"):
                            ext = match.group(1).lower()
                    dest = os.path.join(outdir, f"{stem}.{ext or 'mp4'}")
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
                    raise ValueError("video CDN returned an empty file")
                if content_length is not None \
                        and downloaded != content_length:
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
        raise RuntimeError(str(last_error or "no video URL worked"))

    def _download_one_video(self, video: Dict[str, Any], outdir: str,
                            stem: str, fmt: str,
                            progress_cb) -> Tuple[bool, str]:
        tier, _cap = _format_tier(fmt)
        if tier == "audio":
            existing = self._existing_media(outdir, stem, AUDIO_EXTENSIONS)
            if existing:
                size = os.path.getsize(existing)
                if progress_cb:
                    progress_cb(100.0, "downloaded", None, size, size)
                return True, (
                    f"Downloaded {os.path.basename(existing)} "
                    "(already present)")
            ordered = _order_variants(video["variants"], "worst")
            urls = [variant["url"] for variant in ordered]
            temp_stem = stem + ".audio-src"
            try:
                def scaled_cb(pct, speed, err, downloaded=None, total=None):
                    if progress_cb:
                        progress_cb(
                            round(pct * 0.95, 1) if pct is not None
                            else None,
                            speed, err, downloaded, total)
                source, _size = self._stream_video(
                    urls, outdir, temp_stem, scaled_cb)
            except InterruptedError:
                raise
            except Exception as exc:
                return False, (
                    "Could not download X/Twitter audio from the CDN "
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
                return False, f"Could not extract X/Twitter audio: {exc}"
            finally:
                try:
                    os.remove(source)
                except OSError:
                    pass
            size = os.path.getsize(dest)
            if progress_cb:
                progress_cb(100.0, "downloaded", None, size, size)
            return True, f"Downloaded {os.path.basename(dest)}"
        existing = self._existing_media(
            outdir, stem, VIDEO_CONTENT_TYPE_EXTENSIONS.values())
        if existing:
            size = os.path.getsize(existing)
            if progress_cb:
                progress_cb(100.0, "downloaded", None, size, size)
            return True, (
                f"Downloaded {os.path.basename(existing)} "
                "(already present)")
        ordered = _order_variants(video["variants"], fmt)
        urls = [variant["url"] for variant in ordered]
        try:
            dest, _size = self._stream_video(
                urls, outdir, stem, progress_cb)
        except InterruptedError:
            raise
        except Exception as exc:
            return False, (
                "Could not download the X/Twitter video from the CDN "
                f"(last error: {exc})")
        return True, f"Downloaded {os.path.basename(dest)}"

    def _download_videos(self, tweet: Dict[str, Any],
                         videos: List[Dict[str, Any]], outdir: str,
                         fmt: str, progress_cb) -> Tuple[bool, str]:
        stem = self._folder_name(tweet)
        messages = []
        for index, video in enumerate(videos, 1):
            video_stem = stem if len(videos) == 1 else f"{stem}_{index}"
            ok, message = self._download_one_video(
                video, outdir, video_stem, fmt, progress_cb)
            if not ok:
                return False, message
            messages.append(message)
        return True, "; ".join(messages)

    def _download_mixed(self, tweet: Dict[str, Any],
                        photos: List[Dict[str, Any]],
                        videos: List[Dict[str, Any]], outdir: str,
                        fmt: str, progress_cb) -> Tuple[bool, str]:
        folder_name = self._folder_name(tweet)
        folder = os.path.join(outdir, folder_name)
        ok, photo_message = self._download_photos(
            tweet, photos, outdir, progress_cb)
        if not ok:
            return ok, photo_message
        messages = [photo_message]
        for index, video in enumerate(videos, 1):
            stem = (folder_name if len(videos) == 1
                    else f"{folder_name}_{index}")
            ok, message = self._download_one_video(
                video, folder, stem, fmt, progress_cb)
            if not ok:
                return False, (
                    f"{photo_message}; video failed: {message} — "
                    "retry to fetch the rest")
            messages.append(message)
        return True, "; ".join(messages)

    def _parse_progress(self, line):
        match = re.search(r"[\[]?\s*([\d.]+)\s*%[\]]?", line)
        pct = float(match.group(1)) if match else None
        speed = None
        speed_match = re.search(r"at\s+([\d.]+[A-Za-z]*/s)", line)
        if speed_match:
            speed = speed_match.group(1).strip()
        return pct, speed

    def _download_ytdlp(self, url: str, outdir: str, fmt: str = "best",
                        cookies_path: Optional[str] = None,
                        progress_cb=None) -> Tuple[bool, str]:
        outtpl = os.path.join(outdir, "%(title)s.%(ext)s")
        selector = fmt or "best"
        cmd = ["yt-dlp", "--newline", "-o", outtpl, "-f", selector,
               "--socket-timeout", "30", "--no-playlist"]
        tier, _cap = _format_tier(selector)
        if tier == "audio":
            cmd += ["--extract-audio", "--audio-format", "mp3"]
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
                return False, (
                    f"yt-dlp failed: {(err_line or 'see logs')[:200]}")
            return True, "Downloaded"
        except subprocess.TimeoutExpired:
            return False, "yt-dlp download timed out after 10 minutes"
        except FileNotFoundError:
            return False, "yt-dlp not found on PATH"
        except InterruptedError:
            raise
        except Exception as exc:
            return False, f"yt-dlp failed: {exc}"
