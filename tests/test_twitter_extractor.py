import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from extractors.registry import ExtractorRegistry
from extractors.sites import twitter
from extractors.sites.twitter import TwitterExtractor

PHOTO_URL = "https://x.com/aliyaacantikk/status/2135378319327875181"
VIDEO_URL = "https://x.com/Prefet971/status/910031516746514432"
JPEG = b"\xff\xd8\xff\xe0" + b"fake-jpeg-body" * 8
PNG = b"\x89PNG\r\n\x1a\n" + b"fake-png-body" * 8
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"fake-mp4-body" * 8


def syndication_photo():
    return {
        "__typename": "Tweet",
        "id_str": "2135378319327875181",
        "text": "hello photos",
        "user": {"screen_name": "aliyaacantikk", "name": "Aliya"},
        "mediaDetails": [
            {
                "id_str": "111",
                "type": "photo",
                "media_url_https": "https://pbs.twimg.com/media/AAA.jpg",
                "original_info": {"width": 720, "height": 1280},
            },
            {
                "id_str": "112",
                "type": "photo",
                "media_url_https": "https://pbs.twimg.com/media/BBB.png",
                "original_info": {"width": 800, "height": 600},
            },
        ],
        "entities": {"media": [{
            "id_str": "111",
            "type": "photo",
            "media_url_https": "https://pbs.twimg.com/media/AAA.jpg",
        }]},
    }


def syndication_video():
    return {
        "__typename": "Tweet",
        "id_str": "910031516746514432",
        "text": "storm video",
        "user": {"screen_name": "Prefet971", "name": "Prefet"},
        "mediaDetails": [{
            "id_str": "910030238373089285",
            "type": "video",
            "media_url_https": "https://pbs.twimg.com/thumb.jpg",
            "original_info": {"width": 1280, "height": 720},
            "video_info": {
                "duration_millis": 47480,
                "variants": [
                    {"content_type": "application/x-mpegURL",
                     "url": "https://video.twimg.com/pl/x.m3u8"},
                    {"bitrate": 256000, "content_type": "video/mp4",
                     "url": "https://video.twimg.com/vid/320x180/a.mp4"},
                    {"bitrate": 2176000, "content_type": "video/mp4",
                     "url": "https://video.twimg.com/vid/1280x720/c.mp4"},
                    {"bitrate": 832000, "content_type": "video/mp4",
                     "url": "https://video.twimg.com/vid/640x360/b.mp4"},
                ],
            },
        }],
    }


def fx_photo():
    return {
        "code": 200,
        "message": "OK",
        "tweet": {
            "id": "266031293945503744",
            "text": "Four more years.",
            "author": {"screen_name": "BarackObama",
                       "name": "Barack Obama", "protected": False},
            "possibly_sensitive": False,
            "media": {
                "all": [{
                    "id": "266031293949698048", "type": "photo",
                    "url": "https://pbs.twimg.com/media/A7EiDWcCYAAZT1D.jpg?name=orig",
                    "width": 800, "height": 532,
                }],
                "photos": [{
                    "id": "266031293949698048", "type": "photo",
                    "url": "https://pbs.twimg.com/media/A7EiDWcCYAAZT1D.jpg?name=orig",
                    "width": 800, "height": 532,
                }],
            },
        },
    }


def fx_video():
    return {
        "code": 200,
        "message": "OK",
        "tweet": {
            "id": "910031516746514432",
            "text": "storm video",
            "author": {"screen_name": "Prefet971", "name": "Prefet",
                       "protected": False},
            "media": {"videos": [{
                "id": "910030238373089285", "type": "video",
                "url": "https://video.twimg.com/vid/1280x720/c.mp4",
                "width": 1280, "height": 720, "duration": 47.48,
                "thumbnail_url": "https://pbs.twimg.com/thumb.jpg",
                "variants": [
                    {"bitrate": 0,
                     "content_type": "application/x-mpegURL",
                     "url": "https://video.twimg.com/pl/x.m3u8"},
                    {"bitrate": 256000, "content_type": "video/mp4",
                     "url": "https://video.twimg.com/vid/320x180/a.mp4"},
                    {"bitrate": 2176000, "content_type": "video/mp4",
                     "url": "https://video.twimg.com/vid/1280x720/c.mp4"},
                ],
            }]},
        },
    }


def fx_quoted():
    data = fx_photo()
    inner = data["tweet"]
    data["tweet"] = {
        "id": "999",
        "text": "look at this",
        "author": {"screen_name": "quoter", "name": "Quoter",
                   "protected": False},
        "quote": inner,
    }
    return data


def vx_photo():
    return {
        "tweetID": "2135378319327875181",
        "text": "hello photos",
        "user_screen_name": "aliyaacantikk",
        "user_name": "Aliya",
        "possibly_sensitive": True,
        "hasMedia": True,
        "mediaURLs": ["https://pbs.twimg.com/media/HaJjQw6akAA6exh.jpg"],
        "media_extended": [{
            "id_str": "2135378312986005504",
            "type": "image",
            "url": "https://pbs.twimg.com/media/HaJjQw6akAA6exh.jpg",
            "size": {"width": 720, "height": 1280},
            "thumbnail_url": "https://pbs.twimg.com/media/HaJjQw6akAA6exh.jpg",
        }],
        "qrt": None,
    }


def vx_video():
    return {
        "tweetID": "910031516746514432",
        "text": "storm video",
        "user_screen_name": "Prefet971",
        "user_name": "Prefet",
        "hasMedia": True,
        "mediaURLs": ["https://video.twimg.com/vid/1280x720/c.mp4"],
        "media_extended": [{
            "id_str": "910030238373089285",
            "type": "video",
            "url": "https://video.twimg.com/vid/1280x720/c.mp4",
            "size": {"width": 1280, "height": 720},
            "duration_millis": 47480,
            "thumbnail_url": "https://pbs.twimg.com/thumb.jpg",
        }],
        "qrt": None,
    }


def vx_quoted():
    data = vx_photo()
    inner = dict(data)
    data = {
        "tweetID": "999",
        "text": "look at this",
        "user_screen_name": "quoter",
        "user_name": "Quoter",
        "hasMedia": False,
        "mediaURLs": [],
        "media_extended": [],
        "qrt": inner,
    }
    return data


class FakeResponse:
    def __init__(self, body=b"", headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self._body = body
        self._offset = 0
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, size=-1):
        if size is None or size < 0:
            chunk = self._body[self._offset:]
            self._offset = len(self._body)
            return chunk
        chunk = self._body[self._offset:self._offset + size]
        self._offset += len(chunk)
        return chunk


def json_response(data):
    return FakeResponse(json.dumps(data),
                        {"Content-Type": "application/json"})


def http_error(url, code, body=b""):
    return HTTPError(url, code, "error", {},
                     io.BytesIO(body))


class Router:
    def __init__(self, handlers):
        self.handlers = handlers
        self.requests = []

    def __call__(self, request, timeout=None):
        url = request.full_url
        self.requests.append((url, dict(request.headers)))
        for needle, handler in self.handlers:
            if needle in url:
                result = handler(url) if callable(handler) else handler
                if isinstance(result, Exception):
                    raise result
                return result
        raise AssertionError(f"unexpected request: {url}")


class TokenTests(unittest.TestCase):
    def test_known_tokens(self):
        self.assertEqual(
            twitter._syndication_token("2135378319327875181"),
            "56chljcjw7")
        self.assertEqual(twitter._syndication_token("20"), "6dq1a2xwd93")
        self.assertEqual(
            twitter._syndication_token("910031516746514432"),
            "27ey5164axl")


class UrlTests(unittest.TestCase):
    def setUp(self):
        self.ext = TwitterExtractor()

    def test_can_extract(self):
        for url in (
                PHOTO_URL,
                "https://twitter.com/BarackObama/status/266031293945503744",
                "https://www.x.com/BarackObama/status/266031293945503744/photo/1",
                "https://mobile.twitter.com/BarackObama/status/266031293945503744?s=20",
                "https://x.com/i/web/status/266031293945503744",
                "https://x.com/i/status/266031293945503744"):
            self.assertTrue(self.ext.can_extract(url), url)

    def test_rejects_non_status(self):
        for url in (
                "https://x.com/BarackObama",
                "https://x.com/home",
                "https://example.com/BarackObama/status/266031293945503744",
                "https://notx.com/BarackObama/status/266031293945503744"):
            self.assertFalse(self.ext.can_extract(url), url)

    def test_registry_finds_twitter(self):
        extractor = ExtractorRegistry.find_extractor(PHOTO_URL)
        self.assertIsNotNone(extractor)
        self.assertEqual(extractor.info.name, "twitter")


class ParserTests(unittest.TestCase):
    def test_syndication_photo_dedupes_entities(self):
        tweet, status = twitter._parse_syndication(syndication_photo())
        self.assertEqual(status, "ok")
        self.assertEqual(tweet["author"], "aliyaacantikk")
        self.assertEqual(len(tweet["photos"]), 2)
        self.assertEqual(tweet["photos"][0]["width"], 720)

    def test_syndication_video_variants_skip_hls(self):
        tweet, status = twitter._parse_syndication(syndication_video())
        self.assertEqual(status, "ok")
        variants = tweet["videos"][0]["variants"]
        self.assertEqual(len(variants), 3)
        self.assertEqual(
            [v["height"] for v in
             twitter._order_variants(variants, "best")],
            [720, 360, 180])

    def test_syndication_tombstone(self):
        tweet, status = twitter._parse_syndication({
            "__typename": "TweetTombstone",
            "tombstone": {"text": {"text": "This post is unavailable."}},
        })
        self.assertIsNone(tweet)
        self.assertIn("unavailable", status)

    def test_fx_photo(self):
        tweet, status = twitter._parse_fx(fx_photo())
        self.assertEqual(status, "ok")
        self.assertEqual(tweet["author"], "BarackObama")
        self.assertEqual(len(tweet["photos"]), 1)

    def test_fx_video(self):
        tweet, status = twitter._parse_fx(fx_video())
        self.assertEqual(status, "ok")
        self.assertEqual(len(tweet["videos"][0]["variants"]), 2)
        self.assertEqual(tweet["videos"][0]["duration"], 47.48)

    def test_fx_quoted_media(self):
        tweet, status = twitter._parse_fx(fx_quoted())
        self.assertEqual(status, "ok")
        photos, videos, from_quoted = twitter._effective_media(tweet)
        self.assertTrue(from_quoted)
        self.assertEqual(len(photos), 1)
        self.assertEqual(videos, [])

    def test_fx_not_found_and_protected(self):
        tweet, status = twitter._parse_fx(
            {"code": 404, "message": "NOT_FOUND", "tweet": None})
        self.assertIsNone(tweet)
        self.assertIn("not found", status)
        tweet, status = twitter._parse_fx(
            {"code": 401, "message": "UNAUTHORIZED", "tweet": None})
        self.assertIsNone(tweet)
        self.assertIn("protected", status)

    def test_vx_photo_sensitive(self):
        tweet, status = twitter._parse_vx(vx_photo())
        self.assertEqual(status, "ok")
        self.assertTrue(tweet["sensitive"])
        self.assertEqual(len(tweet["photos"]), 1)
        self.assertEqual(tweet["photos"][0]["height"], 1280)

    def test_vx_video(self):
        tweet, status = twitter._parse_vx(vx_video())
        self.assertEqual(status, "ok")
        variants = tweet["videos"][0]["variants"]
        self.assertEqual(len(variants), 1)
        self.assertEqual(variants[0]["height"], 720)

    def test_vx_quoted_media(self):
        tweet, status = twitter._parse_vx(vx_quoted())
        self.assertEqual(status, "ok")
        photos, _videos, from_quoted = twitter._effective_media(tweet)
        self.assertTrue(from_quoted)
        self.assertEqual(len(photos), 1)

    def test_vx_error(self):
        tweet, status = twitter._parse_vx({"error": "Tweet not found"})
        self.assertIsNone(tweet)
        self.assertIn("not found", status)

    def test_photo_alternates_upgrade_and_keep_png(self):
        self.assertEqual(
            twitter._photo_alternates(
                "https://pbs.twimg.com/media/AAA.jpg"),
            ["https://pbs.twimg.com/media/AAA.jpg?format=jpg&name=orig",
             "https://pbs.twimg.com/media/AAA.jpg?format=jpg&name=large",
             "https://pbs.twimg.com/media/AAA.jpg"])
        self.assertEqual(
            twitter._photo_alternates(
                "https://pbs.twimg.com/media/BBB.png?name=small")[0],
            "https://pbs.twimg.com/media/BBB.png?format=png&name=orig")
        self.assertEqual(
            twitter._photo_alternates("https://example.com/a.jpg"),
            ["https://example.com/a.jpg"])

    def test_variant_tiers(self):
        tweet, _status = twitter._parse_syndication(syndication_video())
        variants = tweet["videos"][0]["variants"]
        self.assertEqual(
            twitter._order_variants(variants, "720p")[0]["height"], 720)
        self.assertEqual(
            twitter._order_variants(
                variants,
                "bestvideo[height<=480]+bestaudio/best[height<=480]/best"
            )[0]["height"], 360)
        self.assertEqual(
            twitter._order_variants(variants, "worst")[0]["height"], 180)
        self.assertEqual(
            twitter._order_variants(variants, "bestaudio/best")[0]["height"],
            180)


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.ext = TwitterExtractor()

    def test_route_order_and_vx_fallback_for_sensitive(self):
        router = Router([
            ("cdn.syndication.twimg.com",
             http_error("https://cdn.syndication.twimg.com/x", 403,
                        b'{"error":"Forbidden."}')),
            ("api.fxtwitter.com",
             json_response({"code": 404, "message": "NOT_FOUND",
                            "tweet": None})),
            ("api.vxtwitter.com", json_response(vx_photo())),
        ])
        with patch.object(twitter, "urlopen", router):
            tweet, routes = self.ext._fetch_tweet(PHOTO_URL)
        self.assertIsNotNone(tweet)
        self.assertEqual(len(tweet["photos"]), 1)
        self.assertEqual([name for name, _s in routes],
                         ["syndication", "fxtwitter", "vxtwitter"])
        self.assertIn("403", routes[0][1])
        self.assertIn("not found", routes[1][1])
        self.assertEqual(routes[2][1], "ok")

    def test_syndication_success_stops_chain(self):
        router = Router([
            ("cdn.syndication.twimg.com",
             json_response(syndication_photo())),
        ])
        with patch.object(twitter, "urlopen", router):
            tweet, routes = self.ext._fetch_tweet(PHOTO_URL)
        self.assertEqual(len(tweet["photos"]), 2)
        self.assertEqual(len(router.requests), 1)
        url, headers = router.requests[0]
        self.assertIn("token=56chljcjw7", url)
        self.assertEqual(headers.get("Origin"),
                         "https://platform.twitter.com")

    def test_no_cookies_sent_to_routes_or_media(self):
        with tempfile.TemporaryDirectory() as tmp:
            cookies = os.path.join(tmp, "cookies.txt")
            with open(cookies, "w", encoding="utf-8") as fh:
                fh.write(".x.com\tTRUE\t/\tTRUE\t9999999999\t"
                         "auth_token\tsecretvalue\n")
            router = Router([
                ("cdn.syndication.twimg.com",
                 http_error("https://cdn.syndication.twimg.com/x", 403,
                            b'{"error":"Forbidden."}')),
                ("api.fxtwitter.com", json_response(fx_photo())),
                ("pbs.twimg.com",
                 FakeResponse(JPEG, {"Content-Type": "image/jpeg",
                                     "Content-Length": str(len(JPEG))})),
            ])
            url = ("https://x.com/BarackObama/status/"
                   "266031293945503744")
            with patch.object(twitter, "urlopen", router):
                ok, _message = self.ext.download(
                    url, tmp, "best", cookies_path=cookies)
            self.assertTrue(ok)
            for _url, headers in router.requests:
                self.assertNotIn("Cookie", headers)
                self.assertNotIn("secretvalue", json.dumps(headers))

    def test_extract_info_photo_count_and_author(self):
        router = Router([
            ("cdn.syndication.twimg.com",
             json_response(syndication_photo())),
        ])
        with patch.object(twitter, "urlopen", router):
            info = self.ext.extract_info(PHOTO_URL)
        self.assertEqual(info["photo_count"], 2)
        self.assertEqual(info["uploader"], "aliyaacantikk")
        self.assertEqual(info["formats"][0]["format_id"], "photos")
        self.assertEqual(info["formats"][0]["photo_count"], 2)
        self.assertEqual(info["title"], "hello photos")

    def test_extract_info_video_formats(self):
        router = Router([
            ("cdn.syndication.twimg.com",
             http_error("https://cdn.syndication.twimg.com/x", 403,
                        b'{"error":"Forbidden."}')),
            ("api.fxtwitter.com", json_response(fx_video())),
        ])
        with patch.object(twitter, "urlopen", router):
            info = self.ext.extract_info(VIDEO_URL)
        self.assertEqual(info["photo_count"], 0)
        self.assertEqual(
            [fmt["format_id"] for fmt in info["formats"]],
            ["720p", "180p"])

    def test_unavailable_error_has_routes_diagnostic(self):
        router = Router([
            ("cdn.syndication.twimg.com",
             http_error("https://cdn.syndication.twimg.com/x", 403,
                        b'{"error":"Forbidden."}')),
            ("api.fxtwitter.com",
             json_response({"code": 404, "message": "NOT_FOUND",
                            "tweet": None})),
            ("api.vxtwitter.com",
             http_error("https://api.vxtwitter.com/x", 404,
                        b'{"error":"Tweet not found"}')),
        ])
        with patch.object(twitter, "urlopen", router), \
                patch.object(self.ext, "_download_ytdlp",
                             return_value=(False, "yt-dlp failed: nope")):
            ok, message = self.ext.download(PHOTO_URL, tempfile.mkdtemp())
        self.assertFalse(ok)
        self.assertIn("protected, deleted, sensitive", message)
        self.assertIn("syndication:", message)
        self.assertIn("fxtwitter:", message)
        self.assertIn("vxtwitter:", message)
        self.assertIn("yt-dlp fallback also failed", message)


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.ext = TwitterExtractor()

    def test_download_photos_folder_progress_and_skip_existing(self):
        def media(url):
            body = PNG if "BBB" in url else JPEG
            ctype = "image/png" if "BBB" in url else "image/jpeg"
            return FakeResponse(body, {"Content-Type": ctype,
                                       "Content-Length": str(len(body))})
        router = Router([
            ("cdn.syndication.twimg.com",
             json_response(syndication_photo())),
            ("pbs.twimg.com", media),
        ])
        progress = []
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(twitter, "urlopen", router):
                ok, message = self.ext.download(
                    PHOTO_URL, tmp, "best",
                    progress_cb=lambda *args: progress.append(args))
            self.assertTrue(ok, message)
            folder = os.path.join(
                tmp, "aliyaacantikk_2135378319327875181")
            self.assertEqual(sorted(os.listdir(folder)),
                             ["01.jpg", "02.png"])
            with open(os.path.join(folder, "01.jpg"), "rb") as fh:
                self.assertEqual(fh.read(), JPEG)
            self.assertTrue(any(call[0] == 100.0 for call in progress))
            media_requests = [url for url, _h in router.requests
                              if "pbs.twimg.com" in url]
            self.assertTrue(all("name=orig" in url
                                for url in media_requests))
            router2 = Router([
                ("cdn.syndication.twimg.com",
                 json_response(syndication_photo())),
            ])
            with patch.object(twitter, "urlopen", router2):
                ok, message = self.ext.download(PHOTO_URL, tmp, "best")
            self.assertTrue(ok, message)
            self.assertIn("already present", message)
            self.assertEqual(len(router2.requests), 1)

    def test_download_photo_alt_fallback_orig_to_large(self):
        def media(url):
            if "name=orig" in url:
                raise http_error(url, 404, b"nope")
            return FakeResponse(JPEG, {"Content-Type": "image/jpeg",
                                       "Content-Length": str(len(JPEG))})
        router = Router([
            ("cdn.syndication.twimg.com",
             http_error("https://cdn.syndication.twimg.com/x", 403,
                        b'{"error":"Forbidden."}')),
            ("api.fxtwitter.com",
             json_response({"code": 404, "message": "NOT_FOUND",
                            "tweet": None})),
            ("api.vxtwitter.com", json_response(vx_photo())),
            ("pbs.twimg.com", media),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(twitter, "urlopen", router):
                ok, message = self.ext.download(PHOTO_URL, tmp, "best")
            self.assertTrue(ok, message)
            folder = os.path.join(
                tmp, "aliyaacantikk_2135378319327875181")
            self.assertEqual(os.listdir(folder), ["01.jpg"])
            media_urls = [url for url, _h in router.requests
                          if "pbs.twimg.com" in url]
            self.assertIn("name=orig", media_urls[0])
            self.assertIn("name=large", media_urls[1])

    def test_download_photo_partial_failure_keeps_saved(self):
        def media(url):
            if "BBB" in url:
                raise http_error(url, 500, b"boom")
            return FakeResponse(JPEG, {"Content-Type": "image/jpeg",
                                       "Content-Length": str(len(JPEG))})
        router = Router([
            ("cdn.syndication.twimg.com",
             json_response(syndication_photo())),
            ("pbs.twimg.com", media),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(twitter, "urlopen", router):
                ok, message = self.ext.download(PHOTO_URL, tmp, "best")
            self.assertFalse(ok)
            self.assertIn("Downloaded 1/2", message)
            folder = os.path.join(
                tmp, "aliyaacantikk_2135378319327875181")
            self.assertEqual(os.listdir(folder), ["01.jpg"])

    def test_download_video_direct_best_and_cap(self):
        def media(url):
            return FakeResponse(MP4, {"Content-Type": "video/mp4",
                                      "Content-Length": str(len(MP4))})
        for fmt, expected in (
                ("best", "1280x720"),
                ("bestvideo[height<=480]+bestaudio/best[height<=480]/best",
                 "640x360")):
            router = Router([
                ("cdn.syndication.twimg.com",
                 json_response(syndication_video())),
                ("video.twimg.com", media),
            ])
            with tempfile.TemporaryDirectory() as tmp:
                with patch.object(twitter, "urlopen", router):
                    ok, message = self.ext.download(VIDEO_URL, tmp, fmt)
                self.assertTrue(ok, message)
                self.assertEqual(
                    os.listdir(tmp), ["Prefet971_910031516746514432.mp4"])
                media_urls = [url for url, _h in router.requests
                              if "video.twimg.com" in url]
                self.assertIn(expected, media_urls[0])

    def test_download_text_only_post_clear_error(self):
        data = fx_photo()
        del data["tweet"]["media"]
        router = Router([
            ("cdn.syndication.twimg.com",
             http_error("https://cdn.syndication.twimg.com/x", 403,
                        b'{"error":"Forbidden."}')),
            ("api.fxtwitter.com", json_response(data)),
            ("api.vxtwitter.com",
             http_error("https://api.vxtwitter.com/x", 404,
                        b'{"error":"Tweet not found"}')),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(twitter, "urlopen", router):
                ok, message = self.ext.download(
                    "https://x.com/BarackObama/status/266031293945503744",
                    tmp, "best")
        self.assertFalse(ok)
        self.assertIn("no photos or video", message)


if __name__ == "__main__":
    unittest.main()
