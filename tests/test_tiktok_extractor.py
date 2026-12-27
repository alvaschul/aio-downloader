import json
import os
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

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
        })
        return handler(request)
    return _open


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
            return FakeResponse(universal_html(make_item()), url=VIDEO_URL)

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
                return FakeResponse(universal_html(make_item()), url=url)
            return image_response(b"img", url)

        with patch("extractors.sites.tiktok.urlopen",
                   make_opener(handler, [])), \
                patch.object(self.ext, "_download_video",
                             side_effect=AssertionError("yt-dlp called")):
            ok, message = self.ext.download(VIDEO_URL, self.outdir)
        self.assertTrue(ok, message)
        folder = os.path.join(
            self.outdir, "joseandrade87717_7714212528582167815")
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


if __name__ == "__main__":
    unittest.main()
