import unittest
from unittest.mock import patch

from extractors.registry import ExtractorRegistry
from extractors.sites._videq import (
    _extract_direct_url,
    _extract_iframe_url,
    _extract_stream_page,
    resolve_video,
)
from extractors.sites.jwplyr import JwplyrExtractor
from extractors.sites.vidovr import VidovrExtractor


class VideqExtractorTests(unittest.TestCase):
    def test_host_detection_is_specific(self):
        self.assertTrue(VidovrExtractor().can_extract("https://vidovr.com/d/hv5livk13y4r"))
        self.assertTrue(JwplyrExtractor().can_extract("https://jwplyr.com/d/zpdpprdapi8v"))
        self.assertFalse(VidovrExtractor().can_extract("https://notvidovr.com/d/example"))
        self.assertFalse(JwplyrExtractor().can_extract("https://jwplyr.com/watch/example"))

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

    def test_registry_maps_both_domains(self):
        import extractors.sites  # noqa: F401
        self.assertEqual(ExtractorRegistry.find_extractor("https://vidovr.com/d/example").info.name, "vidovr")
        self.assertEqual(ExtractorRegistry.find_extractor("https://jwplyr.com/d/example").info.name, "jwplyr")


if __name__ == "__main__":
    unittest.main()
