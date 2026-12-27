import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs

from extractors.registry import ExtractorRegistry
from extractors.sites import instagram
from extractors.sites.instagram import InstagramExtractor

PHOTO_URL = "https://www.instagram.com/p/DgYTAdgFOsI/?img_index=2"
REEL_URL = "https://www.instagram.com/reel/C8example/"
JPEG = b"\xff\xd8\xff\xe0" + b"fake-jpeg-body" * 8
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"fake-mp4-body" * 8
CDN = "https://scontent.cdninstagram.com/v/t51.82787-15"


def graphql_carousel():
    return {
        "data": {
            "shortcode_media": {
                "__typename": "GraphSidecar",
                "shortcode": "DgYTAdgFOsI",
                "owner": {"username": "o.shinbi", "full_name": "Shinbi",
                          "is_private": False},
                "edge_media_to_caption": {"edges": [
                    {"node": {"text": "slow stretch day"}}]},
                "edge_sidecar_to_children": {"edges": [
                    {"node": {
                        "__typename": "GraphImage",
                        "shortcode": "child1",
                        "display_url": f"{CDN}/one.jpg",
                        "display_resources": [
                            {"src": f"{CDN}/one-small.jpg",
                             "config_width": 640, "config_height": 640},
                            {"src": f"{CDN}/one.jpg",
                             "config_width": 1080, "config_height": 1350},
                        ],
                        "dimensions": {"width": 1080, "height": 1350},
                    }},
                    {"node": {
                        "__typename": "GraphVideo",
                        "shortcode": "child2",
                        "is_video": True,
                        "video_url": f"{CDN}/two.mp4",
                        "display_url": f"{CDN}/two.jpg",
                        "dimensions": {"width": 720, "height": 1280},
                        "video_duration": 12.5,
                    }},
                    {"node": {
                        "__typename": "GraphImage",
                        "shortcode": "child3",
                        "display_url": f"{CDN}/three.jpg",
                        "dimensions": {"width": 1080, "height": 1080},
                    }},
                ]},
            },
        },
    }


def product_carousel():
    return {
        "items": [{
            "code": "DgYTAdgFOsI",
            "user": {"username": "o.shinbi", "full_name": "Shinbi"},
            "caption": {"text": "carousel caption"},
            "carousel_media": [
                {
                    "media_type": 1,
                    "image_versions2": {"candidates": [
                        {"url": f"{CDN}/p1-small.jpg",
                         "width": 640, "height": 640},
                        {"url": f"{CDN}/p1.jpg",
                         "width": 1080, "height": 1350},
                    ]},
                    "original_width": 1080,
                    "original_height": 1350,
                },
                {
                    "media_type": 2,
                    "image_versions2": {"candidates": [
                        {"url": f"{CDN}/p2.jpg",
                         "width": 720, "height": 1280},
                    ]},
                    "video_versions": [
                        {"url": f"{CDN}/p2-360.mp4",
                         "width": 360, "height": 640},
                        {"url": f"{CDN}/p2-1080.mp4",
                         "width": 1080, "height": 1920},
                        {"url": f"{CDN}/p2-720.mp4",
                         "width": 720, "height": 1280},
                    ],
                    "video_duration": 9.0,
                },
            ],
        }],
        "status": "ok",
    }


def product_reel():
    return {
        "data": {
            "xig_polaris_media": {
                "code": "C8example",
                "if_not_gated_logged_out": {
                    "code": "C8example",
                    "user": {"username": "reeler"},
                    "caption": {"text": "reel caption"},
                    "image_versions2": {"candidates": [
                        {"url": f"{CDN}/reel.jpg",
                         "width": 720, "height": 1280},
                    ]},
                    "video_versions": [
                        {"url": f"{CDN}/reel-360.mp4",
                         "width": 360, "height": 640},
                        {"url": f"{CDN}/reel-1080.mp4",
                         "width": 1080, "height": 1920},
                        {"url": f"{CDN}/reel-720.mp4",
                         "width": 720, "height": 1280},
                    ],
                    "video_duration": 15.0,
                },
            },
        },
    }


class FakeResponse:
    def __init__(self, body=b"", headers=None, url=""):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self._body = body
        self._offset = 0
        self.headers = headers or {}
        self._url = url
        self.status = 200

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


def cdn_opener(calls, fail_urls=()):
    def _open(request, timeout=30):
        url = request.full_url
        calls.append(request)
        if url in fail_urls:
            raise HTTPError(url, 404, "not found", None, io.BytesIO(b""))
        if url.endswith(".mp4"):
            body, content_type = MP4, "video/mp4"
        else:
            body, content_type = JPEG, "image/jpeg"
        return FakeResponse(body, {
            "Content-Type": content_type,
            "Content-Length": str(len(body)),
        }, url=url)
    return _open


class UrlAndCookieTests(unittest.TestCase):
    def setUp(self):
        self.ext = InstagramExtractor()

    def test_can_extract_post_kinds(self):
        for url in (
                PHOTO_URL,
                REEL_URL,
                "https://www.instagram.com/reels/C8example/",
                "https://www.instagram.com/tv/C8example/",
                "https://instagram.com/o.shinbi/p/DgYTAdgFOsI/",
                "https://m.instagram.com/reel/C8example/",
                "https://instagr.am/p/DgYTAdgFOsI/"):
            self.assertTrue(self.ext.can_extract(url), url)
        for url in (
                "https://www.instagram.com/o.shinbi/",
                "https://www.instagram.com/explore/",
                "https://example.com/p/DgYTAdgFOsI/"):
            self.assertFalse(self.ext.can_extract(url), url)
        self.assertEqual(
            ExtractorRegistry.find_extractor(PHOTO_URL).info.name,
            "instagram")

    def test_parse_post_url_ignores_img_index(self):
        self.assertEqual(
            instagram._parse_post_url(PHOTO_URL),
            ("p", "DgYTAdgFOsI", None))
        self.assertEqual(
            instagram._parse_post_url(
                "https://www.instagram.com/o.shinbi/reel/C8example/"),
            ("reel", "C8example", "o.shinbi"))

    def test_shortcode_to_pk(self):
        self.assertEqual(
            instagram._shortcode_to_pk("DgYTAdgFOsI"),
            "4042064260125485832")

    def test_cookie_pairs_domain_scoped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cookies.txt")
            with open(path, "w") as fh:
                fh.write("# Netscape HTTP Cookie File\n")
                fh.write(".instagram.com\tTRUE\t/\tTRUE\t9999999999\t"
                         "sessionid\tSECRETSESSION\n")
                fh.write("#HttpOnly_.instagram.com\tTRUE\t/\tTRUE\t"
                         "9999999999\tds_user_id\t123\n")
                fh.write(".tiktok.com\tTRUE\t/\tTRUE\t9999999999\t"
                         "sessionid\tTIKTOKSECRET\n")
                fh.write(".instagram.com\tTRUE\t/\tTRUE\t1000000000\t"
                         "expired\tgone\n")
                fh.write("evilinstagram.com\tTRUE\t/\tTRUE\t9999999999\t"
                         "sessionid\tEVIL\n")
            pairs = instagram._cookie_pairs(path)
        self.assertEqual(pairs, {"sessionid": "SECRETSESSION",
                                 "ds_user_id": "123"})

    def test_cookie_header_only_for_instagram_host(self):
        self.ext._session_cookies = {"sessionid": "SECRETSESSION"}
        ig_headers = self.ext._headers(
            "https://www.instagram.com/p/DgYTAdgFOsI/")
        cdn_headers = self.ext._headers(f"{CDN}/one.jpg")
        self.assertIn("sessionid=SECRETSESSION", ig_headers["Cookie"])
        self.assertNotIn("Cookie", cdn_headers)


class ParserTests(unittest.TestCase):
    def test_graphql_sidecar_carousel_mixed(self):
        post, status = instagram._parse_payload(
            graphql_carousel(), "DgYTAdgFOsI")
        self.assertEqual(status, "ok")
        self.assertEqual(post["author"], "o.shinbi")
        self.assertEqual(post["caption"], "slow stretch day")
        self.assertEqual([m["kind"] for m in post["media"]],
                         ["photo", "video", "photo"])
        self.assertEqual(post["media"][0]["url"], f"{CDN}/one.jpg")
        self.assertEqual(post["media"][1]["url"], f"{CDN}/two.mp4")
        self.assertEqual(post["duration"], 12.5)

    def test_product_carousel_media(self):
        post, status = instagram._parse_payload(
            product_carousel(), "DgYTAdgFOsI")
        self.assertEqual(status, "ok")
        self.assertEqual([m["kind"] for m in post["media"]],
                         ["photo", "video"])
        self.assertEqual(post["media"][0]["url"], f"{CDN}/p1.jpg")
        self.assertEqual(len(post["media"][1]["variants"]), 3)

    def test_polaris_reel_variants(self):
        post, status = instagram._parse_payload(product_reel(), "C8example")
        self.assertEqual(status, "ok")
        self.assertEqual(post["author"], "reeler")
        self.assertEqual(post["media"][0]["kind"], "video")
        ordered = instagram._order_variants(
            post["media"][0]["variants"], "best")
        self.assertEqual(ordered[0]["url"], f"{CDN}/reel-1080.mp4")
        capped = instagram._order_variants(
            post["media"][0]["variants"],
            "bestvideo[height<=720]+bestaudio/best[height<=720]/best")
        self.assertEqual(capped[0]["url"], f"{CDN}/reel-720.mp4")

    def test_gated_polaris_reports_age_restriction(self):
        data = {"data": {"xig_polaris_media": {
            "code": "DgYTAdgFOsI",
            "if_not_gated_logged_out": None,
            "gating_ruling": {
                "title": "Age-restricted content",
                "description": "This content is age-restricted.",
            },
        }}}
        post, status = instagram._parse_payload(data, "DgYTAdgFOsI")
        self.assertEqual(post["media"], [])
        self.assertIn("Age-restricted", status)

    def test_embed_additional_data(self):
        payload = {"graphql": graphql_carousel()["data"]}
        page = (
            "<html><script>window.__additionalDataLoaded("
            "'/p/DgYTAdgFOsI/embed/captioned/', "
            + json.dumps(payload) + ");</script></html>")
        post, status = instagram._parse_html_post(page, "DgYTAdgFOsI")
        self.assertEqual(status, "ok")
        self.assertEqual(len(post["media"]), 3)

    def test_page_shared_data(self):
        payload = {"entry_data": {"PostPage": [{
            "graphql": graphql_carousel()["data"]}]}}
        page = ("<html><script>window._sharedData = "
                + json.dumps(payload) + ";</script></html>")
        post, status = instagram._parse_html_post(page, "DgYTAdgFOsI")
        self.assertEqual(status, "ok")
        self.assertEqual(post["author"], "o.shinbi")

    def test_page_data_sjs_polaris(self):
        blob = {"require": [["RelayPrefetchedStreamCache", None, None, {
            "__bbox": {"result": {"data": product_reel()["data"]}}}]]}
        page = ('<html><script type="application/json" data-sjs>'
                + json.dumps(blob) + "</script></html>")
        post, status = instagram._parse_html_post(page, "C8example")
        self.assertEqual(status, "ok")
        self.assertEqual(post["media"][0]["kind"], "video")

    def test_meta_partial_fallback(self):
        page = (
            '<html><head>'
            '<meta property="og:title" content="Shinbi (@o.shinbi) '
            'on Instagram">'
            f'<meta property="og:image" content="{CDN}/og.jpg">'
            '</head></html>')
        post, status = instagram._parse_html_post(page, "DgYTAdgFOsI")
        self.assertTrue(post["partial"])
        self.assertEqual(post["author"], "o.shinbi")
        self.assertEqual(len(post["media"]), 1)
        self.assertIn("partial", status)

    def test_error_page_detection(self):
        page = ('<html><script type="application/json" data-sjs>'
                '{"require":[["PolarisErrorRoot.react",null,null,'
                '{"props":{"page_type":"httpErrorPage"}}]]}'
                '</script></html>')
        post, status = instagram._parse_html_post(page, "DgYTAdgFOsI")
        self.assertIsNone(post)
        self.assertIn("error page", status)

    def test_oembed_thumbnail_and_geoblock(self):
        post, status = instagram._parse_oembed({
            "author_name": "o.shinbi",
            "title": "caption",
            "thumbnail_url": f"{CDN}/thumb.jpg",
            "thumbnail_width": 640,
            "thumbnail_height": 640,
        }, "DgYTAdgFOsI")
        self.assertTrue(post["thumbnail_only"])
        self.assertEqual(post["media"][0]["kind"], "photo")
        post, status = instagram._parse_oembed({
            "message": "geoblock_required",
            "status": "fail",
        }, "DgYTAdgFOsI")
        self.assertIsNone(post)
        self.assertIn("geoblock", status)


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.ext = InstagramExtractor()
        self.tmp = tempfile.TemporaryDirectory()
        self.outdir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def cookies_file(self, with_session=True):
        path = os.path.join(self.outdir, "cookies.txt")
        with open(path, "w") as fh:
            fh.write(".instagram.com\tTRUE\t/\tTRUE\t9999999999\t"
                     "csrftoken\tCSRFVALUE\n")
            if with_session:
                fh.write(".instagram.com\tTRUE\t/\tTRUE\t9999999999\t"
                         "sessionid\tSECRETSESSION\n")
        return path

    def test_route_order_all_fail(self):
        calls = []

        def fake_http(url, headers, data=None, timeout=25):
            calls.append(url)
            if "oembed" in url:
                return json.dumps({"message": "geoblock_required",
                                   "status": "fail"}), url, 400, "HTTP 400"
            if "graphql" in url or "__a=1" in url:
                return "<!DOCTYPE html><html></html>", url, 200, None
            return "<html>loginForm</html>", url, 200, None

        with patch.object(self.ext, "_http_request", fake_http):
            post, routes = self.ext._fetch_post(
                PHOTO_URL, self.cookies_file())
        self.assertIsNone(post)
        self.assertEqual([name for name, _s in routes],
                         ["embed", "page", "graphql", "__a=1", "oembed"])
        self.assertIn("/embed/captioned/", calls[0])
        self.assertIn("__a=1&__d=dis", calls[3])
        self.assertIn("oembed", calls[4])

    def test_embed_success_stops_chain(self):
        payload = {"graphql": graphql_carousel()["data"]}
        page = ("<script>window.__additionalDataLoaded('/x/', "
                + json.dumps(payload) + ");</script>")
        calls = []

        def fake_http(url, headers, data=None, timeout=25):
            calls.append(url)
            return page, url, 200, None

        with patch.object(self.ext, "_http_request", fake_http):
            post, routes = self.ext._fetch_post(PHOTO_URL)
        self.assertEqual(len(post["media"]), 3)
        self.assertEqual(routes, [("embed", "ok")])
        self.assertEqual(len(calls), 1)

    def test_partial_page_continues_to_graphql_full(self):
        meta_page = (
            '<meta property="og:title" content="(@o.shinbi)">'
            f'<meta property="og:image" content="{CDN}/og.jpg">'
            '<script>["LSD",[],{"token":"LSDVALUE"},1]</script>')
        seen = {}

        def fake_http(url, headers, data=None, timeout=25):
            if "embed" in url:
                return "<html>loginForm</html>", url, 200, None
            if "graphql" in url:
                seen["headers"] = headers
                seen["form"] = parse_qs(data.decode("utf-8"))
                return json.dumps(graphql_carousel()), url, 200, None
            return meta_page, url, 200, None

        with patch.object(self.ext, "_http_request", fake_http):
            post, routes = self.ext._fetch_post(
                PHOTO_URL, self.cookies_file())
        self.assertEqual(len(post["media"]), 3)
        self.assertFalse(post["partial"])
        self.assertEqual([name for name, _s in routes],
                         ["embed", "page", "graphql"])
        self.assertEqual(seen["headers"]["X-IG-App-ID"], "936619743392459")
        self.assertIn("sessionid=SECRETSESSION",
                      seen["headers"]["Cookie"])
        self.assertEqual(seen["form"]["doc_id"], ["27130156389949648"])
        variables = json.loads(seen["form"]["variables"][0])
        self.assertEqual(variables["media_id"], "4042064260125485832")
        self.assertEqual(seen["form"]["lsd"], ["LSDVALUE"])

    def test_a1_route_parses_items(self):
        def fake_http(url, headers, data=None, timeout=25):
            if "__a=1" in url:
                return json.dumps(product_carousel()), url, 200, None
            if "graphql" in url:
                return "<!DOCTYPE html>", url, 200, None
            return "<html>loginForm</html>", url, 200, None

        with patch.object(self.ext, "_http_request", fake_http):
            post, routes = self.ext._fetch_post(PHOTO_URL)
        self.assertEqual(len(post["media"]), 2)
        self.assertEqual(routes[-1], ("__a=1", "ok"))

    def test_oembed_thumbnail_is_last_resort(self):
        def fake_http(url, headers, data=None, timeout=25):
            if "oembed" in url:
                return json.dumps({
                    "author_name": "o.shinbi",
                    "thumbnail_url": f"{CDN}/thumb.jpg",
                }), url, 200, None
            return "<html>loginForm</html>", url, 200, None

        with patch.object(self.ext, "_http_request", fake_http):
            post, routes = self.ext._fetch_post(PHOTO_URL)
        self.assertTrue(post["thumbnail_only"])
        self.assertEqual(routes[-1][0], "oembed")


class InfoAndDownloadTests(unittest.TestCase):
    def setUp(self):
        self.ext = InstagramExtractor()
        self.tmp = tempfile.TemporaryDirectory()
        self.outdir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def fetch_returns(self, post):
        return patch.object(
            self.ext, "_fetch_post",
            return_value=(post, [("embed", "ok")]))

    def test_extract_info_carousel_counts_and_types(self):
        post, _status = instagram._parse_payload(
            graphql_carousel(), "DgYTAdgFOsI")
        with self.fetch_returns(post):
            info = self.ext.extract_info(PHOTO_URL)
        self.assertEqual(info["photo_count"], 2)
        self.assertEqual(info["video_count"], 1)
        self.assertEqual(info["media_count"], 3)
        self.assertEqual(info["media_types"],
                         ["photo", "video", "photo"])
        self.assertEqual(info["uploader"], "o.shinbi")
        self.assertEqual(info["formats"][0]["photo_count"], 2)

    def test_extract_info_reel_formats(self):
        post, _status = instagram._parse_payload(product_reel(), "C8example")
        with self.fetch_returns(post):
            info = self.ext.extract_info(REEL_URL)
        self.assertEqual(info["photo_count"], 0)
        self.assertEqual(info["video_count"], 1)
        self.assertEqual(info["formats"][0]["format_id"], "1080p")

    def test_download_carousel_folder_and_skip_existing(self):
        post, _status = instagram._parse_payload(
            graphql_carousel(), "DgYTAdgFOsI")
        calls = []
        progress = []
        with self.fetch_returns(post), \
                patch("extractors.sites.instagram.urlopen",
                      cdn_opener(calls)):
            ok, msg = self.ext.download(
                PHOTO_URL, self.outdir, "best", None,
                progress_cb=lambda *a: progress.append(a))
        self.assertTrue(ok, msg)
        folder = os.path.join(self.outdir, "o.shinbi_DgYTAdgFOsI")
        self.assertEqual(sorted(os.listdir(folder)),
                         ["01.jpg", "02.mp4", "03.jpg"])
        self.assertIn("3/3 file(s) (2 photo(s), 1 video(s))", msg)
        self.assertEqual(progress[-1][0], 100.0)
        for request in calls:
            self.assertNotIn("Cookie", request.headers)
        calls.clear()
        with self.fetch_returns(post), \
                patch("extractors.sites.instagram.urlopen",
                      cdn_opener(calls)):
            ok, msg = self.ext.download(PHOTO_URL, self.outdir)
        self.assertTrue(ok, msg)
        self.assertIn("3 already present", msg)
        self.assertEqual(calls, [])

    def test_download_reel_best_and_capped_variant(self):
        post, _status = instagram._parse_payload(product_reel(), "C8example")
        calls = []
        with self.fetch_returns(post), \
                patch("extractors.sites.instagram.urlopen",
                      cdn_opener(calls)):
            ok, msg = self.ext.download(REEL_URL, self.outdir, "best")
        self.assertTrue(ok, msg)
        self.assertTrue(calls[0].full_url.endswith("reel-1080.mp4"))
        folder = os.path.join(self.outdir, "reeler_C8example")
        self.assertEqual(os.listdir(folder), ["01.mp4"])
        os.remove(os.path.join(folder, "01.mp4"))
        calls.clear()
        with self.fetch_returns(post), \
                patch("extractors.sites.instagram.urlopen",
                      cdn_opener(calls)):
            ok, msg = self.ext.download(
                REEL_URL, self.outdir,
                "bestvideo[height<=720]+bestaudio/best[height<=720]/best")
        self.assertTrue(ok, msg)
        self.assertTrue(calls[0].full_url.endswith("reel-720.mp4"))

    def test_download_partial_failure_then_retry(self):
        post, _status = instagram._parse_payload(
            graphql_carousel(), "DgYTAdgFOsI")
        calls = []
        opener = cdn_opener(calls, fail_urls={f"{CDN}/two.mp4"})
        with self.fetch_returns(post), \
                patch("extractors.sites.instagram.urlopen", opener):
            ok, msg = self.ext.download(PHOTO_URL, self.outdir)
        self.assertFalse(ok)
        self.assertIn("Downloaded 2/3", msg)
        self.assertIn("retry", msg)
        calls.clear()
        with self.fetch_returns(post), \
                patch("extractors.sites.instagram.urlopen",
                      cdn_opener(calls)):
            ok, msg = self.ext.download(PHOTO_URL, self.outdir)
        self.assertTrue(ok, msg)
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].full_url.endswith("two.mp4"))

    def test_failure_error_names_missing_sessionid_and_routes(self):
        cookies = os.path.join(self.outdir, "cookies.txt")
        with open(cookies, "w") as fh:
            fh.write(".instagram.com\tTRUE\t/\tTRUE\t9999999999\t"
                     "ds_user_id\t123\n")
        routes = [("embed", "error page"), ("page", "error page"),
                  ("graphql", "Age-restricted content"),
                  ("__a=1", "HTTP 404"), ("oembed", "geoblock_required")]
        runner_calls = []

        def fake_run(command, timeout=900, line_cb=None):
            runner_calls.append(list(command))
            return 1, ["ERROR: [Instagram] DgYTAdgFOsI: Failed to "
                       "parse JSON DOCTYPE"], False

        with patch.object(self.ext, "_fetch_post",
                          return_value=(None, routes)), \
                patch("extractors.sites.instagram._run_streaming",
                      fake_run):
            ok, msg = self.ext.download(
                PHOTO_URL, self.outdir, "best", cookies)
        self.assertFalse(ok)
        self.assertIn("geoblocked or age/audience-gated", msg)
        self.assertIn("routes: embed: error page", msg)
        self.assertIn("yt-dlp fallback also failed", msg)
        self.assertIn("--cookies", runner_calls[0])
        self.assertIn("--no-playlist", runner_calls[0])

    def test_failure_error_without_sessionid_no_geoblock(self):
        cookies = os.path.join(self.outdir, "cookies.txt")
        with open(cookies, "w") as fh:
            fh.write(".instagram.com\tTRUE\t/\tTRUE\t9999999999\t"
                     "ds_user_id\t123\n")
        routes = [("embed", "login wall"), ("oembed", "login required")]
        with patch.object(self.ext, "_fetch_post",
                          return_value=(None, routes)), \
                patch.object(self.ext, "_extract_info_ytdlp",
                             return_value={"error": "login required",
                                           "formats": []}):
            info = self.ext.extract_info(PHOTO_URL, cookies)
        self.assertIn("no sessionid cookie", info["error"])
        self.assertIn("routes:", info["error"])

    def test_ytdlp_fallback_success_and_progress_sizes(self):
        lines = ["[download]  50.0% of   10.00MiB at    1.00MiB/s ETA 00:05"]
        progress = []

        def fake_run(command, timeout=900, line_cb=None):
            for line in lines:
                line_cb(line)
            return 0, lines, False

        with patch.object(self.ext, "_fetch_post",
                          return_value=(None, [("embed", "login wall")])), \
                patch("extractors.sites.instagram._run_streaming",
                      fake_run):
            ok, msg = self.ext.download(
                REEL_URL, self.outdir, "best", None,
                progress_cb=lambda *a: progress.append(a))
        self.assertTrue(ok)
        self.assertIn("yt-dlp", msg)
        pct, _speed, _err, downloaded, total = progress[-1]
        self.assertEqual(pct, 50.0)
        self.assertEqual(total, 10 * 1024 * 1024)
        self.assertEqual(downloaded, 5 * 1024 * 1024)

    def test_cancel_during_cdn_download(self):
        post, _status = instagram._parse_payload(product_reel(), "C8example")

        def cancel_cb(*_args):
            raise InterruptedError("cancelled")

        with self.fetch_returns(post), \
                patch("extractors.sites.instagram.urlopen",
                      cdn_opener([])):
            ok, msg = self.ext.download(
                REEL_URL, self.outdir, "best", None,
                progress_cb=cancel_cb)
        self.assertFalse(ok)
        self.assertEqual(msg, "cancelled")


if __name__ == "__main__":
    unittest.main()
