import unittest
from unittest.mock import patch

from extractors.registry import ExtractorRegistry
from extractors.sites._videq import (
    _extract_direct_url,
    _extract_iframe_url,
    _extract_stream_page,
    download_resolved,
    resolve_video,
)
from extractors.sites.detikwatch import DetikwatchExtractor
from extractors.sites.jwplyr import JwplyrExtractor
from extractors.sites.vidovr import VidovrExtractor


class VideqExtractorTests(unittest.TestCase):
    def test_host_detection_is_specific(self):
        self.assertTrue(VidovrExtractor().can_extract("https://vidovr.com/d/hv5livk13y4r"))
        self.assertTrue(JwplyrExtractor().can_extract("https://jwplyr.com/d/zpdpprdapi8v"))
        self.assertTrue(DetikwatchExtractor().can_extract("https://detik.watch/d/mlc5scgi93bg"))
        self.assertFalse(VidovrExtractor().can_extract("https://notvidovr.com/d/example"))
        self.assertFalse(JwplyrExtractor().can_extract("https://jwplyr.com/watch/example"))
        self.assertFalse(DetikwatchExtractor().can_extract("https://notdetik.watch/d/example"))
        self.assertFalse(DetikwatchExtractor().can_extract("https://detik.watch/watch/example"))

    def test_embed_chain_parsing(self):
        page_url = "https://vidovr.com/d/example"
        page = '<iframe id="videq_iframe" src="/ip129jk?id=1&amp;t=abc"></iframe>'
        iframe = _extract_iframe_url(page_url, page)
        self.assertEqual(iframe, "https://vidovr.com/ip129jk?id=1&t=abc")

        player = 'const playerPath = "https://vidovr.com/stream.php?bucket=vidoycdn\\u0026id=example";'
        self.assertEqual(
            _extract_stream_page(player),
            "https://vidovr.com/stream.php?bucket=vidoycdn&id=example",
        )
        source = '<video><source src="https://mp4-09.overfetch.video/file-token" /></video>'
        self.assertEqual(_extract_direct_url(source), "https://mp4-09.overfetch.video/file-token")

    @patch("extractors.sites._videq._fetch_html")
    def test_resolve_video_follows_all_three_pages(self, fetch):
        fetch.side_effect = [
            '<title>Landing</title><iframe src="/ip129jk?id=1&amp;t=abc"></iframe>',
            'const playerPath = "https://vidovr.com/stream.php?bucket=vidoycdn\\u0026id=example";',
            '<title>Example video.mp4</title><video><source src="https://mp4-09.overfetch.video/file-token"></video>',
        ]
        direct, title, iframe = resolve_video("https://vidovr.com/d/example")
        self.assertEqual(direct, "https://mp4-09.overfetch.video/file-token")
        self.assertEqual(title, "Example video.mp4")
        self.assertEqual(iframe, "https://vidovr.com/ip129jk?id=1&t=abc")
        self.assertEqual(fetch.call_count, 3)

    @patch("extractors.sites._videq._fetch_html")
    def test_resolve_video_detikwatch_script_set_iframe(self, fetch):
        # detik.watch sets the iframe src from an inline script on play
        # instead of a static src attribute.
        fetch.side_effect = [
            "<script>document.getElementById('videq_iframe').src = "
            "'/ip129jk?id=abc123&amp;t=tok.en';</script>",
            'var playerPath = "https://detik.watch/stream.php?bucket=vidoycdn\\u0026id=mlc5scgi93bg";',
            '<title>Detik Example</title><video><source src="https://mp4-09.overfetch.video/file-token"></video>',
        ]
        direct, title, iframe = resolve_video("https://detik.watch/d/mlc5scgi93bg")
        self.assertEqual(direct, "https://mp4-09.overfetch.video/file-token")
        self.assertEqual(title, "Detik Example")
        self.assertEqual(iframe, "https://detik.watch/ip129jk?id=abc123&t=tok.en")
        self.assertEqual(fetch.call_count, 3)

    @patch("extractors.sites._videq.subprocess.run")
    @patch("extractors.sites._videq.resolve_video")
    def test_download_resolved_sends_site_origin_referer(self, resolve, run):
        resolve.return_value = (
            "https://mp4-09.overfetch.video/file-token",
            "Detik Example",
            "https://detik.watch/ip129jk?id=abc123&t=tok.en",
        )
        run.return_value.returncode = 0
        run.return_value.stdout = ""
        run.return_value.stderr = ""
        ok, _ = download_resolved("https://detik.watch/d/mlc5scgi93bg", "/tmp/out")
        self.assertTrue(ok)
        command = run.call_args[0][0]
        self.assertEqual(
            command[command.index("--referer") + 1],
            "https://detik.watch/",
        )
        self.assertEqual(command[-1], "https://mp4-09.overfetch.video/file-token")

    def test_registry_maps_both_domains(self):
        import extractors.sites  # noqa: F401
        self.assertEqual(ExtractorRegistry.find_extractor("https://vidovr.com/d/example").info.name, "vidovr")
        self.assertEqual(ExtractorRegistry.find_extractor("https://jwplyr.com/d/example").info.name, "jwplyr")
        self.assertEqual(ExtractorRegistry.find_extractor("https://detik.watch/d/example").info.name, "detikwatch")


if __name__ == "__main__":
    unittest.main()
