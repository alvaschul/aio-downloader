import unittest

from extractors.registry import ExtractorRegistry
from extractors.sites.vidlyx import (
    VidlyxExtractor,
    _parse_bootstrap,
    _parse_embed,
    resolve_video,
)


class VidlyxExtractorTests(unittest.TestCase):
    def test_host_detection_is_specific(self):
        extractor = VidlyxExtractor()
        self.assertTrue(extractor.can_extract("https://vidlyx.space/open.php?id=vu44pw5y2z1"))
        self.assertTrue(extractor.can_extract("https://vidlyx.space/convert?_tw=1"))
        self.assertTrue(extractor.can_extract("https://www.vidlyx.space/open.php?id=abc123"))
        self.assertFalse(extractor.can_extract("https://notvidlyx.space/open.php?id=abc123"))
        self.assertFalse(extractor.can_extract("https://vidlyx.space/"))
        self.assertFalse(extractor.can_extract("https://vidlyx.space/upload"))

    def test_registry_mapping(self):
        found = ExtractorRegistry.find_extractor("https://vidlyx.space/open.php?id=vu44pw5y2z1")
        self.assertEqual(found.info.name, "vidlyx")

    def test_embed_and_bootstrap_parsing(self):
        page = '<iframe src="https://api.tvid.app/embed/AbC123"></iframe>'
        self.assertEqual(_parse_embed(page), "https://api.tvid.app/embed/AbC123")
        embed = (
            '<script>window.__VX_BOOTSTRAP_VIDEO__ = '
            '{"direct_url":"https://api.tvid.app/api/public-hls/X/master.m3u8?token=t\\u0026sess=s",'
            '"duration":30,"title":"Example"};</script>'
        )
        data = _parse_bootstrap(embed)
        self.assertEqual(data["title"], "Example")
        self.assertIn("master.m3u8", data["direct_url"])

    def test_convert_without_id_gives_clear_error(self):
        with self.assertRaisesRegex(RuntimeError, "no video id"):
            resolve_video("https://vidlyx.space/convert?_tw=1")


if __name__ == "__main__":
    unittest.main()
