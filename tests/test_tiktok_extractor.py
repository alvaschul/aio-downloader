import json
import os
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse

from extractors.registry import ExtractorRegistry
from extractors.sites import tiktok
from extractors.sites.tiktok import TikTokExtractor

PHOTO_URL = "https://www.tiktok.com/@joseandrade87717/photo/7714212528582167815"
VIDEO_URL = "https://www.tiktok.com/@someone/video/7300000000000000001"
SHORT_URL = "https://vt.tiktok.com/ZSGcy9F2H/"


def make_item(desc="hello photos", author="joseandrade87717",
              post_id="7714212528582167815", images=None):
    if images is None:
        images = [
            {"imageURL": {"urlList": [
                "https://p16-common-sign.tiktokcdn-us.com/a~tplv-photomode-image.jpeg?x=1",
                "https://p19-common-sign.tiktokcdn-us.com/a~tplv-photomode-image.jpeg?x=1",
            ]}, "imageWidth": 1080, "imageHeight": 1350},
            {"imageURL": {"urlList": [
                "https://p16-common-sign.tiktokcdn-us.com/b~tplv-photomode-image.jpeg?x=1",
                "https://p19-common-sign.tiktokcdn-us.com/b~tplv-photomode-image.jpeg?x=1",
            ]}, "imageWidth": 1080, "imageHeight": 1350},
            {"imageURL": {"urlList": [
                "https://p16-common-sign.tiktokcdn-us.com/c~tplv-photomode-image.webp?x=1",
            ]}, "imageWidth": 1080, "imageHeight": 1350},
        ]
    return {
        "id": post_id,
        "desc": desc,
        "author": {"uniqueId": author, "nickname": "josjes"},
        "imagePost": {"images": images, "title": ""},
        "music": {"id": "1", "title": "song",
                  "playUrl": "https://example.invalid/song.mp3"},
        "video": {"id": post_id, "duration": 0},
    }


def universal_html(item, detail_key="webapp.reflow.video.detail",
                   status_code=0, status_message=""):
    data = {"__DEFAULT_SCOPE__": {
        "webapp.reflow.global.shareUser": {
            "statusCode": 10202, "statusMessage": "no share user"},
        detail_key: {
            "statusCode": status_code,
            "statusMessage": status_message,
            "itemInfo": {"itemStruct": item} if item else {},
        },
    }}
    return (
        '<html><script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" '
        'type="application/json">' + json.dumps(data) + "</script></html>")


def sigi_html(item):
    data = {"ItemModule": {item["id"]: item}, "UserModule": {"users": {}}}
    return ('<html><script id="SIGI_STATE" type="application/json">'
            + json.dumps(data) + "</script></html>")


class FakeResponse:
    def __init__(self, body=b"", url="", headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self._body = body
        self._url = url
        self._offset = 0
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def geturl(self):
        return self._url

    def read(self, size=-1):
        if size is None or size < 0:
            chunk = self._body[self._offset:]
            self._offset = len(self._body)
            return chunk
        chunk = self._body[self._offset:self._offset + size]
        self._offset += len(chunk)
        return chunk


def image_response(body, url, content_type="image/jpeg"):
    return FakeResponse(body, url=url, headers={
        "Content-Type": content_type,
        "Content-Length": str(len(body)),
    })


def make_opener(handler, calls):
    def _open(request, timeout=None):
        calls.append({
            "url": request.full_url,
            "method": request.get_method(),
            "ua": request.get_header("User-agent") or "",
            "cookie": request.get_header("Cookie"),
            "referer": request.get_header("Referer"),
        })
        return handler(request)
    return _open



def make_video_item(desc="hello video #fyp", author="someone",
                    post_id="7300000000000000001", music=True):
    item = {
        "id": post_id,
        "desc": desc,
        "author": {"uniqueId": author, "nickname": "Some One"},
        "stats": {"playCount": 12345},
        "video": {
            "id": post_id,
            "duration": 21,
            "width": 1080,
            "height": 1920,
            "ratio": "1080x1920",
            "cover": "https://p16-sign.tiktokcdn-us.com/cover.jpeg?x=1",
            "playAddr": "https://v16-webapp-prime.tiktokcdn-us.com/play-1080.mp4?x=1",
            "downloadAddr": "https://v16-webapp-prime.tiktokcdn-us.com/download-1080.mp4?x=1",
            "bitrateInfo": [
                {"Bitrate": 400000, "CodecType": "h264",
                 "GearName": "normal_540_0",
                 "PlayAddr": {"DataSize": "1000000", "Width": 540,
                              "Height": 960,
                              "UrlList": [
                                  "https://v16-webapp-prime.tiktokcdn-us.com/v540.mp4?x=1",
                                  "https://v19-webapp-prime.tiktokcdn-us.com/v540.mp4?x=1"]}},
                {"Bitrate": 900000, "CodecType": "h264",
                 "GearName": "normal_720_0",
                 "PlayAddr": {"DataSize": "2000000", "Width": 720,
                              "Height": 1280,
                              "UrlList": [
                                  "https://v16-webapp-prime.tiktokcdn-us.com/v720.mp4?x=1"]}},
                {"Bitrate": 1800000, "CodecType": "bytevc1",
                 "GearName": "normal_1080_0",
                 "PlayAddr": {"DataSize": "4000000", "Width": 1080,
                              "Height": 1920,
                              "UrlList": [
                                  "https://v16-webapp-prime.tiktokcdn-us.com/v1080-hevc.mp4?x=1"]}},
                {"Bitrate": 9999999, "CodecType": "h264", "Format": "dash",
                 "GearName": "normal_1440_0",
                 "PlayAddr": {"DataSize": "9000000", "Width": 1440,
                              "Height": 2560,
                              "UrlList": [
                                  "https://v16-webapp-prime.tiktokcdn-us.com/v1440.mpd?x=1"]}},
            ],
        },
    }
    if music:
        item["music"] = {
            "id": "42", "title": "song", "duration": 21,
            "playUrl": "https://sf16-ies-music.tiktokcdn-us.com/song.mp3?x=1",
        }
    return item


def video_response(body, url, content_type="video/mp4"):
    return FakeResponse(body, url=url, headers={
        "Content-Type": content_type,
        "Content-Length": str(len(body)),
    })

class ParseTests(unittest.TestCase):
    def test_universal_reflow_item(self):
        item, error = tiktok._parse_item(
            universal_html(make_item()), "7714212528582167815")
        self.assertIsNone(error)
        self.assertEqual(item["author"]["uniqueId"], "joseandrade87717")
        self.assertEqual(len(tiktok._image_url_lists(item)), 3)
        self.assertEqual(len(tiktok._image_url_lists(item)[0]), 2)

    def test_universal_video_detail_item(self):
        video_item = make_item()
        del video_item["imagePost"]
        item, error = tiktok._parse_item(
            universal_html(video_item, detail_key="webapp.video-detail"),
            video_item["id"])
        self.assertIsNone(error)
        self.assertEqual(tiktok._image_url_lists(item), [])

    def test_universal_recursive_item_struct(self):
        data = {"nested": {"deeper": [{"itemStruct": make_item()}]}}
        html = ('<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">'
                + json.dumps(data) + "</script>")
        item, error = tiktok._parse_item(html)
        self.assertIsNone(error)
        self.assertEqual(item["id"], "7714212528582167815")

    def test_sigi_item_module_string_author(self):
        item_data = make_item()
        item_data["author"] = "joseandrade87717"
        item, error = tiktok._parse_item(sigi_html(item_data), item_data["id"])
        self.assertIsNone(error)
        self.assertEqual(tiktok._author_name(item), "joseandrade87717")
        self.assertEqual(len(tiktok._image_url_lists(item)), 3)

    def test_login_wall_status_code_error(self):
        item, error = tiktok._parse_item(universal_html(
            None, status_code=10204,
            status_message="login required to view this post"))
        self.assertIsNone(item)
        self.assertIn("statusCode 10204", error)
        self.assertIn("login required", error)
        self.assertIn("cookies.txt", error)

    def test_no_page_data_login_wall_error(self):
        item, error = tiktok._parse_item("<html>Log in to TikTok</html>")
        self.assertIsNone(item)
        self.assertIn("login wall", error)
        self.assertIn("cookies.txt", error)

    def test_ext_from_url_and_content_type(self):
        self.assertEqual(tiktok._ext_from_url(
            "https://cdn.example/a~tplv-photomode-image.jpeg?x=1"), "jpg")
        self.assertEqual(tiktok._ext_from_url(
            "https://cdn.example/a.webp?x=1"), "webp")
        self.assertEqual(tiktok._ext_from_url(
            "https://cdn.example/a.PNG"), "png")
        self.assertIsNone(tiktok._ext_from_url("https://cdn.example/a"))
        self.assertIsNone(tiktok._ext_from_url("https://cdn.example/a.mp4"))
        self.assertEqual(
            tiktok._ext_from_content_type("image/webp; charset=binary"),
            "webp")
        self.assertEqual(
            tiktok._ext_from_content_type("image/jpeg"), "jpg")
        self.assertIsNone(tiktok._ext_from_content_type("text/html"))

    def test_folder_naming(self):
        self.assertEqual(
            tiktok._folder_name(make_item(), PHOTO_URL),
            "joseandrade87717_7714212528582167815")
        weird = make_item(author="@bad/name with spaces", post_id="")
        self.assertEqual(
            tiktok._folder_name(weird, PHOTO_URL),
            "bad_name_with_spaces_7714212528582167815")
        anonymous = {"id": "123", "author": {}}
        self.assertEqual(tiktok._folder_name(anonymous), "tiktok_123")

    def test_cookie_header_filters_domains_and_expired(self):
        with tempfile.NamedTemporaryFile(
                "w", suffix=".txt", delete=False) as fh:
            fh.write("# Netscape HTTP Cookie File\n")
            fh.write(".tiktok.com\tTRUE\t/\tTRUE\t9999999999\tsessionid\tabc123\n")
            fh.write("#HttpOnly_.tiktok.com\tTRUE\t/\tTRUE\t0\tttwid\txyz\n")
            fh.write(".example.com\tTRUE\t/\tTRUE\t9999999999\tother\tnope\n")
            fh.write(".tiktok.com\tTRUE\t/\tTRUE\t1000000000\tstale\told\n")
            path = fh.name
        try:
            header = tiktok._cookie_header(path)
        finally:
            os.unlink(path)
        self.assertIn("sessionid=abc123", header)
        self.assertIn("ttwid=xyz", header)
        self.assertNotIn("other=", header)
        self.assertNotIn("stale=", header)
        self.assertIsNone(tiktok._cookie_header(None))
        self.assertIsNone(tiktok._cookie_header("/no/such/cookies.txt"))

    def test_can_extract_host_specific(self):
        ext = TikTokExtractor()
        self.assertTrue(ext.can_extract(PHOTO_URL))
        self.assertTrue(ext.can_extract(SHORT_URL))
        self.assertTrue(ext.can_extract("https://www.tiktok.com/t/AbC123"))
        self.assertFalse(ext.can_extract("https://example.com/tiktok.com/x"))
        self.assertFalse(ext.can_extract("https://nottiktok.com/@a/photo/1"))
        self.assertEqual(
            ExtractorRegistry.find_extractor(PHOTO_URL).info.name, "tiktok")
        self.assertEqual(
            ExtractorRegistry.find_extractor(SHORT_URL).info.name, "tiktok")


class ResolveTests(unittest.TestCase):
    def setUp(self):
        self.ext = TikTokExtractor()

    def test_short_link_get_resolves(self):
        calls = []

        def handler(request):
            return FakeResponse(b"", url=PHOTO_URL)

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, calls)):
            self.assertEqual(self.ext._resolve_url(SHORT_URL), PHOTO_URL)
        self.assertEqual(calls[0]["method"], "GET")
        self.assertIn("iPhone", calls[0]["ua"])

    def test_short_link_head_fallback(self):
        calls = []

        def handler(request):
            if request.get_method() == "GET":
                raise URLError("get blocked")
            return FakeResponse(b"", url=PHOTO_URL)

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, calls)):
            self.assertEqual(
                self.ext._resolve_url("https://vm.tiktok.com/Zabc/"),
                PHOTO_URL)
        self.assertEqual([call["method"] for call in calls], ["GET", "HEAD"])

    def test_t_link_is_short_and_plain_url_untouched(self):
        calls = []

        def handler(request):
            return FakeResponse(b"", url=VIDEO_URL)

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, calls)):
            self.assertEqual(
                self.ext._resolve_url("https://www.tiktok.com/t/Zabc123"),
                VIDEO_URL)
            self.assertEqual(self.ext._resolve_url(PHOTO_URL), PHOTO_URL)
        self.assertEqual(len(calls), 1)


class ExtractInfoTests(unittest.TestCase):
    def setUp(self):
        self.ext = TikTokExtractor()

    def test_photo_info_from_short_link(self):
        calls = []

        def handler(request):
            if request.full_url == SHORT_URL:
                return FakeResponse(b"", url=PHOTO_URL)
            if request.full_url == PHOTO_URL:
                return FakeResponse(universal_html(make_item()), url=PHOTO_URL)
            raise AssertionError(request.full_url)

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, calls)), \
                patch.object(self.ext, "_extract_info_ytdlp",
                             side_effect=AssertionError("yt-dlp called")):
            info = self.ext.extract_info(SHORT_URL)
        self.assertEqual(info["title"], "hello photos")
        self.assertEqual(info["photo_count"], 3)
        self.assertEqual(info["uploader"], "joseandrade87717")
        self.assertEqual(info["formats"][0]["format_id"], "photos")
        self.assertEqual(info["formats"][0]["photo_count"], 3)
        page_calls = [c for c in calls if c["url"] == PHOTO_URL]
        self.assertIn("iPhone", page_calls[0]["ua"])

    def test_photo_info_title_falls_back_to_author(self):
        def handler(request):
            return FakeResponse(
                universal_html(make_item(desc="")), url=PHOTO_URL)

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, [])):
            info = self.ext.extract_info(PHOTO_URL)
        self.assertEqual(info["title"], "@joseandrade87717")
        self.assertEqual(info["photo_count"], 3)

    def test_video_mislabel_with_image_post_is_photo_info(self):
        def handler(request):
            return FakeResponse(universal_html(
                make_item(post_id="7300000000000000001")), url=VIDEO_URL)

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, [])), \
                patch.object(self.ext, "_extract_info_ytdlp",
                             side_effect=AssertionError("yt-dlp called")):
            info = self.ext.extract_info(VIDEO_URL)
        self.assertEqual(info["photo_count"], 3)
        self.assertEqual(info["formats"][0]["format_id"], "photos")

    def test_video_without_image_post_uses_ytdlp(self):
        video_item = make_item(post_id="7300000000000000001")
        del video_item["imagePost"]

        def handler(request):
            return FakeResponse(universal_html(video_item), url=VIDEO_URL)

        seen = []

        def fake_ytdlp(url, cookies_path=None):
            seen.append(url)
            return {"title": "a video", "formats": [
                {"format_id": "best", "ext": "mp4"}],
                "uploader": "someone", "duration": 12}

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, [])), \
                patch.object(self.ext, "_extract_info_ytdlp", fake_ytdlp):
            info = self.ext.extract_info(VIDEO_URL)
        self.assertEqual(info["title"], "a video")
        self.assertEqual(seen, [VIDEO_URL])

    def test_ytdlp_unsupported_plus_image_post_is_photo_info(self):
        share_url = "https://www.tiktok.com/share/7714212528582167815"

        def handler(request):
            if request.full_url == SHORT_URL:
                return FakeResponse(b"", url=share_url)
            return FakeResponse(universal_html(make_item()), url=share_url)

        def fake_ytdlp(url, cookies_path=None):
            return {"error": f"ERROR: Unsupported URL: {url}", "formats": []}

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, [])), \
                patch.object(self.ext, "_extract_info_ytdlp", fake_ytdlp):
            info = self.ext.extract_info(SHORT_URL)
        self.assertEqual(info["photo_count"], 3)
        self.assertEqual(info["formats"][0]["format_id"], "photos")

    def test_photo_login_wall_info_error(self):
        def handler(request):
            return FakeResponse(universal_html(
                None, status_code=10204,
                status_message="login required"), url=PHOTO_URL)

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, [])):
            info = self.ext.extract_info(PHOTO_URL)
        self.assertIn("statusCode 10204", info["error"])
        self.assertEqual(info["formats"], [])


class DownloadPhotoTests(unittest.TestCase):
    def setUp(self):
        self.ext = TikTokExtractor()
        self.tmp = tempfile.TemporaryDirectory()
        self.outdir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _handler(self, item=None, image_bodies=None, fail_urls=()):
        item = item or make_item()
        bodies = image_bodies or {}

        def handler(request):
            url = request.full_url
            if url == SHORT_URL:
                return FakeResponse(b"", url=PHOTO_URL)
            if "/photo/" in url or "/video/" in url:
                return FakeResponse(universal_html(item), url=url)
            if url in fail_urls:
                raise HTTPError(url, 403, "Forbidden", hdrs=None, fp=None)
            body = bodies.get(url, b"\xff\xd8\xff" + url.encode()[-8:])
            content_type = "image/webp" if ".webp" in url else "image/jpeg"
            return image_response(body, url, content_type)
        return handler

    def test_download_photos_into_author_post_folder(self):
        calls = []
        progress = []
        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(self._handler(), calls)):
            ok, message = self.ext.download(
                SHORT_URL, self.outdir, "best", None,
                progress_cb=lambda *args: progress.append(args))
        self.assertTrue(ok, message)
        folder = os.path.join(
            self.outdir, "joseandrade87717_7714212528582167815")
        self.assertEqual(sorted(os.listdir(folder)),
                         ["01.jpg", "02.jpg", "03.webp"])
        self.assertEqual(sorted(os.listdir(self.outdir)),
                         ["joseandrade87717_7714212528582167815"])
        self.assertFalse(any("song" in call["url"] for call in calls))
        self.assertFalse(any(name.endswith(".part")
                             for name in os.listdir(folder)))
        total_bytes = sum(
            os.path.getsize(os.path.join(folder, name))
            for name in os.listdir(folder))
        self.assertTrue(all(len(call) == 5 for call in progress))
        downloaded = [call[3] for call in progress]
        self.assertEqual(downloaded, sorted(downloaded))
        self.assertEqual(progress[-1][0], 100.0)
        self.assertEqual(progress[-1][3], total_bytes)
        self.assertEqual(progress[-1][4], total_bytes)

    def test_alternate_url_and_content_type_ext_fallback(self):
        item = make_item(images=[
            {"imageURL": {"urlList": [
                "https://cdn.example/first.jpeg",
                "https://cdn.example/first-alt.webp",
            ]}},
            {"imageURL": {"urlList": ["https://cdn.example/second"]}},
        ])
        bodies = {
            "https://cdn.example/first-alt.webp": b"webp-bytes",
            "https://cdn.example/second": b"second-bytes",
        }

        def handler(request):
            url = request.full_url
            if "/photo/" in url:
                return FakeResponse(universal_html(item), url=url)
            if url == "https://cdn.example/first.jpeg":
                raise HTTPError(url, 403, "Forbidden", hdrs=None, fp=None)
            content_type = ("image/webp" if url.endswith("second")
                            else "image/webp")
            return image_response(bodies[url], url, content_type)

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, [])):
            ok, message = self.ext.download(PHOTO_URL, self.outdir)
        self.assertTrue(ok, message)
        folder = os.path.join(
            self.outdir, "joseandrade87717_7714212528582167815")
        self.assertEqual(sorted(os.listdir(folder)), ["01.webp", "02.webp"])
        with open(os.path.join(folder, "01.webp"), "rb") as fh:
            self.assertEqual(fh.read(), b"webp-bytes")

    def test_skip_existing_complete_and_redo_empty(self):
        folder = os.path.join(
            self.outdir, "joseandrade87717_7714212528582167815")
        os.makedirs(folder)
        with open(os.path.join(folder, "01.jpg"), "wb") as fh:
            fh.write(b"already-complete")
        with open(os.path.join(folder, "02.jpg"), "wb"):
            pass
        calls = []
        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(self._handler(), calls)):
            ok, message = self.ext.download(PHOTO_URL, self.outdir)
        self.assertTrue(ok, message)
        self.assertIn("1 already present", message)
        with open(os.path.join(folder, "01.jpg"), "rb") as fh:
            self.assertEqual(fh.read(), b"already-complete")
        self.assertGreater(os.path.getsize(os.path.join(folder, "02.jpg")), 0)
        image_calls = [c["url"] for c in calls if "tiktokcdn" in c["url"]]
        self.assertFalse(any("/a~" in url for url in image_calls))
        self.assertTrue(any("/b~" in url for url in image_calls))

    def test_partial_failure_then_retry_skips_saved(self):
        item = make_item()
        bad_urls = {
            "https://p16-common-sign.tiktokcdn-us.com/b~tplv-photomode-image.jpeg?x=1",
            "https://p19-common-sign.tiktokcdn-us.com/b~tplv-photomode-image.jpeg?x=1",
        }
        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(self._handler(item, fail_urls=bad_urls), [])):
            ok, message = self.ext.download(PHOTO_URL, self.outdir)
        self.assertFalse(ok)
        self.assertIn("2/3", message)
        self.assertIn("retry", message)
        folder = os.path.join(
            self.outdir, "joseandrade87717_7714212528582167815")
        self.assertEqual(sorted(os.listdir(folder)), ["01.jpg", "03.webp"])
        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(self._handler(item), [])):
            ok, message = self.ext.download(PHOTO_URL, self.outdir)
        self.assertTrue(ok, message)
        self.assertIn("2 already present", message)
        self.assertEqual(sorted(os.listdir(folder)),
                         ["01.jpg", "02.jpg", "03.webp"])

    def test_desktop_fallback_after_mobile_login_wall(self):
        calls = []

        def handler(request):
            url = request.full_url
            if "/photo/" in url:
                ua = request.get_header("User-agent") or ""
                if "iPhone" in ua:
                    return FakeResponse(universal_html(
                        None, status_code=10204,
                        status_message="login required"), url=url)
                return FakeResponse(
                    universal_html(make_item()), url=url)
            return image_response(b"img-bytes", url)

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, calls)):
            ok, message = self.ext.download(PHOTO_URL, self.outdir)
        self.assertTrue(ok, message)
        page_uas = [c["ua"] for c in calls if "/photo/" in c["url"]]
        self.assertIn("iPhone", page_uas[0])
        self.assertIn("Windows", page_uas[1])

    def test_cookies_sent_to_page_not_image_cdn(self):
        cookies = os.path.join(self.outdir, "cookies.txt")
        with open(cookies, "w") as fh:
            fh.write(".tiktok.com\tTRUE\t/\tTRUE\t9999999999\tsessionid\tabc123\n")
            fh.write(".example.com\tTRUE\t/\tTRUE\t9999999999\tother\tnope\n")
        calls = []
        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(self._handler(), calls)):
            ok, message = self.ext.download(
                PHOTO_URL, self.outdir, "best", cookies)
        self.assertTrue(ok, message)
        page_calls = [c for c in calls if "/photo/" in c["url"]]
        image_calls = [c for c in calls if "tiktokcdn" in c["url"]]
        self.assertIn("sessionid=abc123", page_calls[0]["cookie"])
        self.assertNotIn("other=", page_calls[0]["cookie"])
        self.assertTrue(all(c["cookie"] is None for c in image_calls))

    def test_photo_login_wall_download_error(self):
        def handler(request):
            return FakeResponse(universal_html(
                None, status_code=10204,
                status_message="login required"), url=PHOTO_URL)

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, [])):
            ok, message = self.ext.download(PHOTO_URL, self.outdir)
        self.assertFalse(ok)
        self.assertIn("statusCode 10204", message)
        self.assertIn("cookies.txt", message)
        self.assertEqual(os.listdir(self.outdir), [])


class DownloadRoutingTests(unittest.TestCase):
    def setUp(self):
        self.ext = TikTokExtractor()
        self.tmp = tempfile.TemporaryDirectory()
        self.outdir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_video_mislabel_downloads_photos_not_ytdlp(self):
        def handler(request):
            url = request.full_url
            if "/video/" in url:
                return FakeResponse(universal_html(
                    make_item(post_id="7300000000000000001")), url=url)
            return image_response(b"img", url)

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, [])), \
                patch.object(self.ext, "_download_video",
                             side_effect=AssertionError("yt-dlp called")):
            ok, message = self.ext.download(VIDEO_URL, self.outdir)
        self.assertTrue(ok, message)
        folder = os.path.join(
            self.outdir, "joseandrade87717_7300000000000000001")
        self.assertEqual(len(os.listdir(folder)), 3)

    def test_photo_mislabel_without_image_post_uses_ytdlp_video(self):
        video_item = make_item()
        del video_item["imagePost"]

        def handler(request):
            return FakeResponse(universal_html(video_item), url=PHOTO_URL)

        seen = []

        def fake_video(url, outdir, fmt, cookies_path, progress_cb):
            seen.append(url)
            return True, "Downloaded"

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, [])), \
                patch.object(self.ext, "_download_video", fake_video):
            ok, message = self.ext.download(PHOTO_URL, self.outdir)
        self.assertTrue(ok, message)
        self.assertEqual(seen, [
            "https://www.tiktok.com/@joseandrade87717/video/"
            "7714212528582167815"])

    def test_video_without_image_post_uses_ytdlp(self):
        video_item = make_item(post_id="7300000000000000001")
        del video_item["imagePost"]

        def handler(request):
            return FakeResponse(universal_html(video_item), url=VIDEO_URL)

        seen = []

        def fake_video(url, outdir, fmt, cookies_path, progress_cb):
            seen.append(url)
            return True, "Downloaded"

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, [])), \
                patch.object(self.ext, "_download_video", fake_video):
            ok, _message = self.ext.download(VIDEO_URL, self.outdir)
        self.assertTrue(ok)
        self.assertEqual(seen, [VIDEO_URL])

    def test_video_page_failure_still_uses_ytdlp(self):
        def handler(request):
            raise URLError("page blocked")

        def fake_video(url, outdir, fmt, cookies_path, progress_cb):
            return True, "Downloaded"

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, [])), \
                patch.object(self.ext, "_download_video", fake_video):
            ok, _message = self.ext.download(VIDEO_URL, self.outdir)
        self.assertTrue(ok)

    def test_unknown_short_type_unsupported_then_photos(self):
        share_url = "https://www.tiktok.com/share/7714212528582167815"

        def handler(request):
            url = request.full_url
            if url == SHORT_URL:
                return FakeResponse(b"", url=share_url)
            if url == share_url:
                return FakeResponse(universal_html(make_item()), url=url)
            return image_response(b"img", url)

        def fake_video(url, outdir, fmt, cookies_path, progress_cb):
            return False, f"yt-dlp failed: ERROR: Unsupported URL: {url}"

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, [])), \
                patch.object(self.ext, "_download_video", fake_video):
            ok, message = self.ext.download(SHORT_URL, self.outdir)
        self.assertTrue(ok, message)
        folder = os.path.join(
            self.outdir, "joseandrade87717_7714212528582167815")
        self.assertEqual(len(os.listdir(folder)), 3)



class VideoParseTests(unittest.TestCase):
    def test_variants_from_bitrate_info_and_play_addr(self):
        variants = tiktok._video_variants(make_video_item())
        self.assertEqual(len(variants), 4)
        by_gear = {v["gear"]: v for v in variants if v["gear"]}
        self.assertEqual(by_gear["normal_720_0"]["width"], 720)
        self.assertEqual(by_gear["normal_720_0"]["height"], 1280)
        self.assertEqual(by_gear["normal_720_0"]["bitrate"], 900000)
        self.assertEqual(by_gear["normal_720_0"]["size"], 2000000)
        self.assertNotIn("normal_1440_0", by_gear)
        play = [v for v in variants if v["source"] == "play"][0]
        self.assertEqual(len(play["urls"]), 2)
        self.assertIn("play-1080.mp4", play["urls"][0])
        self.assertIn("download-1080.mp4", play["urls"][1])
        self.assertEqual(tiktok._short_side(play), 1080)

    def test_variants_lowercase_and_dict_addrs(self):
        item = make_video_item()
        item["video"] = {
            "duration": 15000,
            "playAddr": {"urlList": ["https://cdn.example/play.mp4"]},
            "downloadAddr": {"UrlList": ["https://cdn.example/dl.mp4"]},
            "bitrateInfo": {"bitrate": 500000, "codecType": "h264",
                            "gearName": "normal_720_0",
                            "playAddr": {"width": 720, "height": 1280,
                                         "dataSize": 123,
                                         "urlList": [
                                             "https://cdn.example/v720.mp4"]}},
        }
        variants = tiktok._video_variants(item)
        self.assertEqual(len(variants), 2)
        self.assertEqual(tiktok._duration_seconds(item), 15)
        self.assertEqual(
            tiktok._music_urls(item),
            ["https://sf16-ies-music.tiktokcdn-us.com/song.mp3?x=1"])

    def test_format_tier_parsing(self):
        self.assertEqual(tiktok._format_tier("best"), ("best", None))
        self.assertEqual(tiktok._format_tier("1080p"), ("cap", 1080))
        self.assertEqual(tiktok._format_tier("720p"), ("cap", 720))
        self.assertEqual(
            tiktok._format_tier(
                "bestvideo[height<=720]+bestaudio/best[height<=720]/best"),
            ("cap", 720))
        self.assertEqual(tiktok._format_tier("audio"), ("audio", None))
        self.assertEqual(tiktok._format_tier("bestaudio/best"), ("audio", None))
        self.assertEqual(
            tiktok._format_tier("bestvideo+bestaudio/best"), ("best", None))
        self.assertEqual(tiktok._format_tier("worst"), ("worst", None))
        self.assertEqual(tiktok._format_tier(None), ("best", None))

    def test_variant_selection_by_tier(self):
        variants = tiktok._video_variants(make_video_item())
        best = tiktok._order_variants(variants, "best")[0]
        self.assertIn("play-1080.mp4", best["urls"][0])
        capped = tiktok._order_variants(
            variants,
            "bestvideo[height<=720]+bestaudio/best[height<=720]/best")[0]
        self.assertIn("v720.mp4", capped["urls"][0])
        capped_1080 = tiktok._order_variants(variants, "1080p")[0]
        self.assertEqual(tiktok._short_side(capped_1080), 1080)
        small_cap = tiktok._order_variants(variants, "480p")[0]
        self.assertIn("v540.mp4", small_cap["urls"][0])
        worst = tiktok._order_variants(variants, "worst")[0]
        self.assertIn("v540.mp4", worst["urls"][0])

    def test_status_error_mappings(self):
        region = tiktok._status_error({
            "statusCode": 10231,
            "statusMsg": "content_classification,cross_border_violation"})
        self.assertIn("region-locked", region)
        self.assertIn("10231", region)
        self.assertIn("cookies.txt", region)
        login = tiktok._status_error({"statusCode": 10222})
        self.assertIn("requires login", login)
        unavailable = tiktok._status_error({"statusCode": 10204})
        self.assertIn("10204", unavailable)
        self.assertIn("cookies.txt", unavailable)
        self.assertIsNone(tiktok._status_error({"statusCode": 0}))


class VideoInfoTests(unittest.TestCase):
    def setUp(self):
        self.ext = TikTokExtractor()

    def test_video_info_from_short_link_no_ytdlp(self):
        def handler(request):
            if request.full_url == SHORT_URL:
                return FakeResponse(b"", url=VIDEO_URL)
            return FakeResponse(
                universal_html(make_video_item()), url=VIDEO_URL)

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, [])), \
                patch.object(self.ext, "_extract_info_ytdlp",
                             side_effect=AssertionError("yt-dlp called")):
            info = self.ext.extract_info(SHORT_URL)
        self.assertEqual(info["title"], "hello video #fyp")
        self.assertEqual(info["uploader"], "someone")
        self.assertEqual(info["duration"], 21)
        self.assertEqual(info["id"], "7300000000000000001")
        self.assertEqual(info["webpage_url"], VIDEO_URL)
        self.assertIn("cover.jpeg", info["thumbnail"])
        self.assertEqual(info["view_count"], 12345)
        heights = [f["height"] for f in info["formats"]]
        self.assertEqual(heights[:4], [1920, 1920, 1280, 960])
        self.assertEqual(info["formats"][-1]["format_id"], "audio")
        self.assertEqual(info["formats"][-1]["ext"], "mp3")

    def test_region_wall_info_falls_back_then_clear_error(self):
        def handler(request):
            return FakeResponse(universal_html(
                None, status_code=10231,
                status_message="cross_border_violation"), url=VIDEO_URL)

        def fake_ytdlp(url, cookies_path=None):
            return {"error": "Your IP address is blocked", "formats": []}

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, [])), \
                patch.object(self.ext, "_extract_info_ytdlp", fake_ytdlp):
            info = self.ext.extract_info(VIDEO_URL)
        self.assertIn("region-locked", info["error"])
        self.assertIn("10231", info["error"])
        self.assertIn("yt-dlp fallback also failed", info["error"])
        self.assertIn("IP address is blocked", info["error"])

    def test_wrong_post_item_is_not_used(self):
        def handler(request):
            return FakeResponse(universal_html(
                make_video_item(post_id="7999999999999999999")), url=VIDEO_URL)

        def fake_ytdlp(url, cookies_path=None):
            return {"title": "from ytdlp", "formats": []}

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, [])), \
                patch.object(self.ext, "_extract_info_ytdlp", fake_ytdlp):
            info = self.ext.extract_info(VIDEO_URL)
        self.assertEqual(info["title"], "from ytdlp")


class DownloadVideoTests(unittest.TestCase):
    def setUp(self):
        self.ext = TikTokExtractor()
        self.tmp = tempfile.TemporaryDirectory()
        self.outdir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _handler(self, item=None, fail_urls=(), bodies=None,
                 page_headers=None):
        item = item or make_video_item()
        bodies = bodies or {}

        def handler(request):
            url = request.full_url
            if url == SHORT_URL:
                return FakeResponse(b"", url=VIDEO_URL)
            if "/video/" in url or "/photo/" in url:
                return FakeResponse(
                    universal_html(item), url=url, headers=page_headers or {})
            if url in fail_urls:
                raise HTTPError(url, 403, "Forbidden", hdrs=None, fp=None)
            body = bodies.get(url, b"mp4-bytes:" + url.encode()[-24:])
            content_type = "audio/mpeg" if ".mp3" in url else "video/mp4"
            return video_response(body, url, content_type)
        return handler

    def test_download_best_direct_mp4_with_page_cookies(self):
        calls = []
        progress = []
        handler = self._handler(page_headers={
            "Set-Cookie": "ttwid=page-cookie; Path=/; HttpOnly"})
        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, calls)), \
                patch.object(self.ext, "_download_video",
                             side_effect=AssertionError("yt-dlp called")):
            ok, message = self.ext.download(
                SHORT_URL, self.outdir, "best", None,
                progress_cb=lambda *args: progress.append(args))
        self.assertTrue(ok, message)
        names = os.listdir(self.outdir)
        self.assertEqual(names, ["hello video #fyp [7300000000000000001].mp4"])
        cdn_calls = [c for c in calls if "tiktokcdn" in c["url"]]
        self.assertEqual(len(cdn_calls), 1)
        self.assertIn("play-1080.mp4", cdn_calls[0]["url"])
        self.assertIn("iPhone", cdn_calls[0]["ua"])
        self.assertEqual(cdn_calls[0]["referer"], VIDEO_URL)
        self.assertIn("ttwid=page-cookie", cdn_calls[0]["cookie"])
        self.assertTrue(all(len(call) == 5 for call in progress))
        self.assertEqual(progress[-1][0], 100.0)
        size = os.path.getsize(os.path.join(self.outdir, names[0]))
        self.assertEqual(progress[-1][3], size)
        self.assertEqual(progress[-1][4], size)

    def test_download_720_selector_picks_720_variant(self):
        calls = []
        selector = "bestvideo[height<=720]+bestaudio/best[height<=720]/best"
        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(self._handler(), calls)):
            ok, message = self.ext.download(VIDEO_URL, self.outdir, selector)
        self.assertTrue(ok, message)
        cdn_calls = [c for c in calls if "tiktokcdn" in c["url"]]
        self.assertIn("v720.mp4", cdn_calls[0]["url"])

    def test_download_audio_uses_music_track(self):
        calls = []
        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(self._handler(), calls)):
            ok, message = self.ext.download(
                VIDEO_URL, self.outdir, "bestaudio/best")
        self.assertTrue(ok, message)
        self.assertEqual(
            os.listdir(self.outdir),
            ["hello video #fyp [7300000000000000001].mp3"])
        cdn_calls = [c for c in calls if "tiktokcdn" in c["url"]]
        self.assertIn("song.mp3", cdn_calls[0]["url"])

    def test_download_audio_without_music_extracts_with_ffmpeg(self):
        item = make_video_item(music=False)
        calls = []

        class FakeProc:
            returncode = 0
            stderr = ""

        def fake_run(cmd, capture_output=None, text=None, timeout=None):
            calls.append(cmd)
            with open(cmd[-1], "wb") as fh:
                fh.write(b"extracted-mp3")
            return FakeProc()

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(self._handler(item), [])), \
                patch("extractors.sites.tiktok.subprocess.run", fake_run):
            ok, message = self.ext.download(VIDEO_URL, self.outdir, "audio")
        self.assertTrue(ok, message)
        self.assertEqual(
            os.listdir(self.outdir),
            ["hello video #fyp [7300000000000000001].mp3"])
        self.assertEqual(calls[0][0], "ffmpeg")
        self.assertIn("audio-src", calls[0][3])

    def test_alternate_cdn_url_after_403_and_html(self):
        item = make_video_item()
        item["video"]["bitrateInfo"] = []
        fail = {"https://v16-webapp-prime.tiktokcdn-us.com/play-1080.mp4?x=1"}
        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(self._handler(item, fail_urls=fail), [])):
            ok, message = self.ext.download(VIDEO_URL, self.outdir, "best")
        self.assertTrue(ok, message)
        name = os.listdir(self.outdir)[0]
        with open(os.path.join(self.outdir, name), "rb") as fh:
            self.assertIn(b"download-1080", fh.read())

    def test_existing_video_file_skipped(self):
        name = "hello video #fyp [7300000000000000001].mp4"
        with open(os.path.join(self.outdir, name), "wb") as fh:
            fh.write(b"already-here")
        calls = []
        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(self._handler(), calls)):
            ok, message = self.ext.download(VIDEO_URL, self.outdir, "best")
        self.assertTrue(ok, message)
        self.assertIn("already present", message)
        self.assertFalse(any("tiktokcdn" in c["url"] for c in calls))

    def test_direct_cdn_failure_falls_back_to_ytdlp(self):
        item = make_video_item()
        all_cdn = [url for variant in tiktok._video_variants(item)
                   for url in variant["urls"]]

        def fake_video(url, outdir, fmt, cookies_path, progress_cb):
            return True, "Downloaded"

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(self._handler(item, fail_urls=set(all_cdn)),
                               [])), \
                patch.object(self.ext, "_download_video", fake_video):
            ok, message = self.ext.download(VIDEO_URL, self.outdir, "best")
        self.assertTrue(ok, message)
        self.assertEqual(os.listdir(self.outdir), [])

    def test_direct_and_ytdlp_failure_combined_error(self):
        item = make_video_item()
        all_cdn = [url for variant in tiktok._video_variants(item)
                   for url in variant["urls"]]

        def fake_video(url, outdir, fmt, cookies_path, progress_cb):
            return False, "yt-dlp failed: Your IP address is blocked"

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(self._handler(item, fail_urls=set(all_cdn)),
                               [])), \
                patch.object(self.ext, "_download_video", fake_video):
            ok, message = self.ext.download(VIDEO_URL, self.outdir, "best")
        self.assertFalse(ok)
        self.assertIn("Could not download the TikTok video", message)
        self.assertIn("yt-dlp fallback also failed", message)
        self.assertIn("IP address is blocked", message)

    def test_region_wall_download_clear_error_after_ytdlp_fails(self):
        def handler(request):
            return FakeResponse(universal_html(
                None, status_code=10231,
                status_message="cross_border_violation"), url=VIDEO_URL)

        def fake_video(url, outdir, fmt, cookies_path, progress_cb):
            return False, "yt-dlp failed: Your IP address is blocked"

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, [])), \
                patch.object(self.ext, "_download_video", fake_video):
            ok, message = self.ext.download(VIDEO_URL, self.outdir, "best")
        self.assertFalse(ok)
        self.assertIn("region-locked", message)
        self.assertIn("10231", message)
        self.assertIn("cookies.txt", message)

    def test_unresolved_short_link_still_fetches_post_page(self):
        item = make_video_item()
        seen = {"short": 0}

        def handler(request):
            url = request.full_url
            if url == SHORT_URL:
                seen["short"] += 1
                if seen["short"] <= 2:
                    raise URLError("resolve blocked")
                return FakeResponse(universal_html(item), url=VIDEO_URL)
            return video_response(b"mp4-bytes", url)

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, [])), \
                patch.object(self.ext, "_download_video",
                             side_effect=AssertionError("yt-dlp called")):
            ok, message = self.ext.download(SHORT_URL, self.outdir, "best")
        self.assertTrue(ok, message)
        self.assertEqual(len(os.listdir(self.outdir)), 1)




def make_aweme_video(desc="app video #fyp", author="someone",
                     post_id="7300000000000000001"):
    return {
        "aweme_id": post_id,
        "desc": desc,
        "author": {"unique_id": author, "nickname": "Some One",
                   "uid": "123"},
        "statistics": {"play_count": 54321, "digg_count": 10},
        "music": {"id": 42, "title": "song", "duration": 21,
                  "play_url": {"url_list": [
                      "https://sf16-ies-music.tiktokcdn-us.com/song.mp3?x=1"]}},
        "video": {
            "duration": 21000,
            "width": 1080,
            "height": 1920,
            "cover": {"url_list": [
                "https://p16-sign.tiktokcdn-us.com/cover.jpeg?x=1"]},
            "play_addr": {"width": 1080, "height": 1920,
                          "data_size": 4000000,
                          "url_list": [
                              "https://v16-webapp-prime.tiktokcdn-us.com/app-play.mp4?x=1"]},
            "download_addr": {"width": 1080, "height": 1920,
                              "data_size": 4000000,
                              "url_list": [
                                  "https://v16-webapp-prime.tiktokcdn-us.com/app-download.mp4?x=1"]},
            "bit_rate": [
                {"bit_rate": 900000, "gear_name": "normal_720_0",
                 "format": "mp4", "codec_type": "h264",
                 "play_addr": {"width": 720, "height": 1280,
                               "data_size": 2000000,
                               "url_list": [
                                   "https://v16-webapp-prime.tiktokcdn-us.com/app-v720.mp4?x=1"]}},
                {"bit_rate": 1800000, "gear_name": "normal_1080_0",
                 "format": "mp4", "codec_type": "h264",
                 "play_addr": {"width": 1080, "height": 1920,
                               "data_size": 4000000,
                               "url_list": [
                                   "https://v16-webapp-prime.tiktokcdn-us.com/app-v1080.mp4?x=1"]}},
            ],
        },
    }


def make_aweme_photo(post_id="7714212528582167815"):
    return {
        "aweme_id": post_id,
        "desc": "app photos",
        "author": {"unique_id": "joseandrade87717", "nickname": "josjes"},
        "image_post": {
            "title": "",
            "images": [
                {"display_image": {"width": 1080, "height": 1350,
                                   "url_list": [
                                       "https://p16-common-sign.tiktokcdn-us.com/a.jpeg?x=1",
                                       "https://p19-common-sign.tiktokcdn-us.com/a.jpeg?x=1"]},
                 "thumbnail": {"url_list": [
                     "https://p16-common-sign.tiktokcdn-us.com/a-thumb.jpeg?x=1"]}},
                {"display_image": {"width": 1080, "height": 1350,
                                   "url_list": [
                                       "https://p16-common-sign.tiktokcdn-us.com/b.webp?x=1"]}},
            ],
        },
        "music": {"id": 1, "title": "song", "duration": 10,
                  "play_url": {"url_list": ["https://example.invalid/s.mp3"]}},
        "video": {"duration": 0},
    }


def frontier_html(aweme):
    data = {"data": {"aweme_detail": aweme}}
    return ('<html><script id="__FRONTIER__" type="application/json">'
            + json.dumps(data) + "</script></html>")


def wall_html():
    return universal_html(
        None, status_code=10204, status_message="login required")


class FallbackRouteTests(unittest.TestCase):
    def setUp(self):
        self.ext = TikTokExtractor()
        self.tmp = tempfile.TemporaryDirectory()
        self.outdir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _cookies_file(self):
        path = os.path.join(self.outdir, "cookies.txt")
        with open(path, "w") as fh:
            fh.write(".tiktok.com\tTRUE\t/\tTRUE\t9999999999\t"
                     "sessionid\tabc123\n")
        return path

    def _handler(self, embed=None, web=None, app16=None, app22=None,
                 oembed=None):
        def handler(request):
            url = request.full_url
            if "/embed/v2/" in url:
                if embed is None:
                    raise HTTPError(url, 403, "Forbidden", hdrs=None, fp=None)
                return embed(request)
            if "/api/item/detail/" in url:
                if web is None:
                    return FakeResponse(b"", url=url)
                return web(request)
            if "api16-normal-c-useast1a.tiktokv.com" in url:
                if app16 is None:
                    return FakeResponse(json.dumps(
                        {"status_code": 5, "status_msg": "blocked"}),
                        url=url)
                return app16(request)
            if "api22-normal-c-useast2a.tiktokv.com" in url:
                if app22 is None:
                    return FakeResponse(b"<html>blocked</html>", url=url)
                return app22(request)
            if "/oembed" in url:
                if oembed is None:
                    raise HTTPError(url, 404, "Not Found", hdrs=None, fp=None)
                return oembed(request)
            if "tiktokcdn" in url:
                content_type = ("image/jpeg" if ".jpeg" in url
                                else "video/mp4")
                body = b"media-bytes:" + url.encode()[-20:]
                return FakeResponse(
                    body, url=url,
                    headers={"Content-Type": content_type,
                             "Content-Length": str(len(body))})
            return FakeResponse(wall_html(), url=url)
        return handler

    def test_embed_frontier_after_www_wall(self):
        calls = []
        handler = self._handler(embed=lambda request: FakeResponse(
            frontier_html(make_aweme_video()), url=request.full_url))
        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, calls)), \
                patch.object(self.ext, "_extract_info_ytdlp",
                             side_effect=AssertionError("yt-dlp called")):
            info = self.ext.extract_info(
                VIDEO_URL, cookies_path=self._cookies_file())
        self.assertEqual(info["title"], "app video #fyp")
        self.assertEqual(info["uploader"], "someone")
        self.assertEqual(info["duration"], 21)
        self.assertEqual(info["view_count"], 54321)
        embed_calls = [c for c in calls if "/embed/v2/" in c["url"]]
        self.assertEqual(
            embed_calls[0]["url"],
            "https://www.tiktok.com/embed/v2/7300000000000000001")
        self.assertIn("sessionid=abc123", embed_calls[0]["cookie"])
        self.assertEqual(
            [name for name, _status in self.ext._last_routes],
            ["www", "embed", "oembed"])
        self.assertIn("10204", self.ext._last_routes[0][1])
        self.assertEqual(self.ext._last_routes[1][1], "ok")

    def test_embed_regex_video_urls_and_meta(self):
        page = (
            '<html><head>'
            '<meta property="og:description" content="regex desc">'
            '<meta property="og:image" '
            'content="https://cdn.example/cover.jpeg">'
            '<meta name="twitter:creator" content="@someone">'
            '<meta property="og:video" '
            'content="https://cdn.example/og.mp4?x=1&amp;y=2">'
            '</head><body><script>var x = {"playAddr":'
            '"https:\\/\\/cdn.example\\/play.mp4?x=1\\u0026y=2"};'
            "</script></body></html>")
        item, status = tiktok._parse_embed(page, "7300000000000000001")
        self.assertEqual(status, "ok")
        self.assertEqual(item["desc"], "regex desc")
        self.assertEqual(tiktok._author_name(item), "someone")
        urls = tiktok._video_variants(item)[0]["urls"]
        self.assertIn("https://cdn.example/og.mp4?x=1&y=2", urls)
        self.assertIn("https://cdn.example/play.mp4?x=1&y=2", urls)
        assignment = ("<script>window.__FRONTIER__ = "
                      + json.dumps({"aweme_detail": make_aweme_video()})
                      + ";</script>")
        item, status = tiktok._parse_embed(
            assignment, "7300000000000000001")
        self.assertEqual(status, "ok")
        self.assertEqual(item["desc"], "app video #fyp")

    def test_web_api_after_embed_fails(self):
        calls = []
        payload = {"status_code": 0, "itemInfo": {
            "itemStruct": make_video_item()}}

        def web(request):
            return FakeResponse(json.dumps(payload), url=request.full_url)

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(self._handler(web=web), calls)), \
                patch.object(self.ext, "_extract_info_ytdlp",
                             side_effect=AssertionError("yt-dlp called")):
            info = self.ext.extract_info(
                VIDEO_URL, cookies_path=self._cookies_file())
        self.assertEqual(info["title"], "hello video #fyp")
        web_calls = [c for c in calls if "/api/item/detail/" in c["url"]]
        query = parse_qs(urlparse(web_calls[0]["url"]).query)
        self.assertEqual(query["itemId"], ["7300000000000000001"])
        self.assertEqual(query["aid"], ["1988"])
        self.assertEqual(query["app_name"], ["tiktok_web"])
        self.assertIn("sessionid=abc123", web_calls[0]["cookie"])
        self.assertEqual(
            [name for name, _status in self.ext._last_routes],
            ["www", "embed", "web-api", "oembed"])
        self.assertIn("HTTP 403", self.ext._last_routes[1][1])

    def test_app_api16_aweme_list_no_cookies_to_tiktokv(self):
        calls = []
        payload = {"status_code": 0, "aweme_list": [make_aweme_video()]}

        def app16(request):
            return FakeResponse(json.dumps(payload), url=request.full_url)

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(self._handler(app16=app16), calls)), \
                patch.object(self.ext, "_extract_info_ytdlp",
                             side_effect=AssertionError("yt-dlp called")):
            info = self.ext.extract_info(
                VIDEO_URL, cookies_path=self._cookies_file())
        self.assertEqual(info["title"], "app video #fyp")
        self.assertEqual(info["duration"], 21)
        self.assertIn("cover.jpeg", info["thumbnail"])
        gear_ids = [f["format_id"] for f in info["formats"]]
        self.assertIn("normal_720_0", gear_ids)
        self.assertIn("normal_1080_0", gear_ids)
        app_calls = [c for c in calls if "tiktokv.com" in c["url"]]
        self.assertEqual(len(app_calls), 1)
        self.assertIn("api16-normal-c-useast1a.tiktokv.com/aweme/v1/feed/",
                      app_calls[0]["url"])
        query = parse_qs(urlparse(app_calls[0]["url"]).query)
        self.assertEqual(query["aweme_id"], ["7300000000000000001"])
        self.assertEqual(query["aid"], ["1233"])
        self.assertIsNone(app_calls[0]["cookie"])
        self.assertIn("com.zhiliaoapp.musically", app_calls[0]["ua"])
        web_calls = [c for c in calls if "/api/item/detail/" in c["url"]]
        self.assertIn("sessionid=abc123", web_calls[0]["cookie"])
        self.assertEqual(
            [name for name, _status in self.ext._last_routes],
            ["www", "embed", "web-api", "app-api-16", "oembed"])
        self.assertIn("empty response", self.ext._last_routes[2][1])

    def test_app_api22_image_post_after_app16_fails(self):
        calls = []
        payload = {"status_code": 0, "aweme_detail": make_aweme_photo()}

        def app22(request):
            return FakeResponse(json.dumps(payload), url=request.full_url)

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(self._handler(app22=app22), calls)), \
                patch.object(self.ext, "_extract_info_ytdlp",
                             side_effect=AssertionError("yt-dlp called")):
            info = self.ext.extract_info(
                PHOTO_URL, cookies_path=self._cookies_file())
        self.assertEqual(info["title"], "app photos")
        self.assertEqual(info["photo_count"], 2)
        self.assertEqual(info["uploader"], "joseandrade87717")
        app_calls = [c for c in calls if "tiktokv.com" in c["url"]]
        self.assertEqual(len(app_calls), 2)
        self.assertIn("api22-normal-c-useast2a.tiktokv.com", app_calls[1]["url"])
        self.assertTrue(all(c["cookie"] is None for c in app_calls))
        self.assertIn("statusCode 5", self.ext._last_routes[3][1])
        self.assertEqual(self.ext._last_routes[4], ("app-api-22", "ok"))

    def test_app_route_downloads_direct_video(self):
        payload = {"status_code": 0, "aweme_list": [make_aweme_video()]}

        def app16(request):
            return FakeResponse(json.dumps(payload), url=request.full_url)

        def handler(request):
            url = request.full_url
            if "tiktokcdn" in url:
                body = b"app-mp4-bytes"
                return video_response(body, url)
            return self._handler(app16=app16)(request)

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, [])), \
                patch.object(self.ext, "_download_video",
                             side_effect=AssertionError("yt-dlp called")):
            ok, message = self.ext.download(VIDEO_URL, self.outdir, "best")
        self.assertTrue(ok, message)
        self.assertEqual(
            os.listdir(self.outdir),
            ["app video #fyp [7300000000000000001].mp4"])

    def test_oembed_enriches_embed_metadata(self):
        page = ('<html><head><meta property="og:video" '
                'content="https://cdn.example/og.mp4?x=1"></head></html>')
        oembed_payload = {
            "title": "oembed title",
            "author_name": "Some One",
            "author_url": "https://www.tiktok.com/@someone",
            "thumbnail_url": "https://cdn.example/thumb.jpeg",
            "html": '<blockquote data-video-id="7300000000000000001">',
        }
        handler = self._handler(
            embed=lambda request: FakeResponse(page, url=request.full_url),
            oembed=lambda request: FakeResponse(
                json.dumps(oembed_payload), url=request.full_url))
        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, [])), \
                patch.object(self.ext, "_extract_info_ytdlp",
                             side_effect=AssertionError("yt-dlp called")):
            info = self.ext.extract_info(VIDEO_URL)
        self.assertEqual(info["title"], "oembed title")
        self.assertEqual(info["uploader"], "someone")
        self.assertEqual(info["thumbnail"], "https://cdn.example/thumb.jpeg")
        self.assertEqual(self.ext._last_routes[-1],
                         ("oembed", "ok (metadata)"))

    def test_all_routes_fail_diagnostics(self):
        def fake_ytdlp(url, cookies_path=None):
            return {"error": "Your IP address is blocked", "formats": []}

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(self._handler(), [])), \
                patch.object(self.ext, "_extract_info_ytdlp", fake_ytdlp):
            info = self.ext.extract_info(VIDEO_URL)
        error = info["error"]
        self.assertIn("statusCode 10204", error)
        self.assertIn("Routes tried:", error)
        for fragment in ("www:", "embed: HTTP 403",
                         "web-api: empty response",
                         "app-api-16: statusCode 5 blocked",
                         "app-api-22: non-JSON response",
                         "oembed: HTTP 404",
                         "yt-dlp fallback also failed"):
            self.assertIn(fragment, error)
        positions = [error.index(name) for name in (
            "www:", "embed:", "web-api:", "app-api-16:", "app-api-22:",
            "oembed:")]
        self.assertEqual(positions, sorted(positions))

    def test_oembed_metadata_only_in_diagnostics(self):
        oembed_payload = {
            "title": "only metadata",
            "author_url": "https://www.tiktok.com/@someone",
            "thumbnail_url": "https://cdn.example/thumb.jpeg",
        }
        handler = self._handler(
            oembed=lambda request: FakeResponse(
                json.dumps(oembed_payload), url=request.full_url))

        def fake_video(url, outdir, fmt, cookies_path, progress_cb):
            return False, "yt-dlp failed: blocked"

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, [])), \
                patch.object(self.ext, "_download_video", fake_video):
            ok, message = self.ext.download(VIDEO_URL, self.outdir, "best")
        self.assertFalse(ok)
        self.assertIn("oembed: ok (metadata only, no media urls)", message)
        self.assertIn("Routes tried:", message)

    def test_wrong_aweme_id_rejected(self):
        payload = {"status_code": 0, "aweme_list": [
            make_aweme_video(post_id="7999999999999999999")]}

        def app16(request):
            return FakeResponse(json.dumps(payload), url=request.full_url)

        def fake_ytdlp(url, cookies_path=None):
            return {"title": "from ytdlp", "formats": []}

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(self._handler(app16=app16), [])), \
                patch.object(self.ext, "_extract_info_ytdlp", fake_ytdlp):
            info = self.ext.extract_info(VIDEO_URL)
        self.assertEqual(info["title"], "from ytdlp")
        self.assertIn("no post data", self.ext._last_routes[3][1])

    def test_normalize_aweme_variants_and_images(self):
        item = tiktok._normalize_aweme(make_aweme_video())
        variants = tiktok._video_variants(item)
        self.assertEqual(tiktok._duration_seconds(item), 21)
        self.assertEqual(tiktok._author_name(item), "someone")
        urls = [url for variant in variants for url in variant["urls"]]
        self.assertTrue(any("app-play.mp4" in url for url in urls))
        self.assertTrue(any("app-download.mp4" in url for url in urls))
        self.assertTrue(any("app-v720.mp4" in url for url in urls))
        self.assertEqual(
            tiktok._music_urls(item),
            ["https://sf16-ies-music.tiktokcdn-us.com/song.mp3?x=1"])
        photo = tiktok._normalize_aweme(make_aweme_photo())
        image_lists = tiktok._image_url_lists(photo)
        self.assertEqual(len(image_lists), 2)
        self.assertEqual(len(image_lists[0]), 2)
        self.assertIn("a.jpeg", image_lists[0][0])


if __name__ == "__main__":
    unittest.main()
