import os
import shutil
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from extractors.registry import ExtractorRegistry
from extractors.sites.aceimg import AceimgExtractor, download_file, resolve_file


class _FakeResponse:

    def __init__(self, payload: bytes, chunk: int = 4):
        self._payload = payload
        self._chunk = chunk
        self._pos = 0
        self.headers = {"Content-Length": str(len(payload))}

    def read(self, _n=-1):
        if self._pos >= len(self._payload):
            return b""
        end = min(self._pos + self._chunk, len(self._payload))
        piece = self._payload[self._pos:end]
        self._pos = end
        return piece

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class AceimgDetectionTests(unittest.TestCase):
    def test_supported_shapes(self):
        ex = AceimgExtractor()
        self.assertTrue(ex.can_extract("https://cdn2.aceimg.com/qjjZYk7tG.jpg"))
        self.assertTrue(ex.can_extract("https://cdn.aceimg.com/AbC123.mp4"))
        self.assertTrue(ex.can_extract("https://aceimg.com/upload/?f=qjjZYk7tG.jpg"))
        self.assertTrue(ex.can_extract("https://aceimg.com/upload?f=AbC123.webm"))
        self.assertTrue(ex.can_extract("https://aceimg.com/qjjZYk7tG.jpg"))

    def test_rejected_shapes(self):
        ex = AceimgExtractor()
        self.assertFalse(ex.can_extract("https://notaceimg.com/qjjZYk7tG.jpg"))
        self.assertFalse(ex.can_extract("https://aceimg.com.evil.com/qjjZYk7tG.jpg"))
        self.assertFalse(ex.can_extract("https://aceimg.com/settings"))
        self.assertFalse(ex.can_extract("https://aceimg.com/"))
        self.assertFalse(ex.can_extract("https://aceimg.com/upload/"))
        self.assertFalse(ex.can_extract("https://aceimg.com/upload/?f=notes.txt"))
        self.assertFalse(ex.can_extract("https://cdn.aceimg.com/folder/qjjZYk7tG.jpg"))
        self.assertFalse(ex.can_extract("https://cdn2.aceimg.com/"))


class AceimgResolveTests(unittest.TestCase):
    def test_viewer_maps_to_canonical_cdn(self):
        file_id, direct = resolve_file("https://aceimg.com/upload/?f=qjjZYk7tG.jpg")
        self.assertEqual(file_id, "qjjZYk7tG.jpg")
        self.assertEqual(direct, "https://cdn.aceimg.com/qjjZYk7tG.jpg")

    def test_cdn_host_is_preserved(self):
        file_id, direct = resolve_file("https://cdn2.aceimg.com/AbC123.mp4")
        self.assertEqual(file_id, "AbC123.mp4")
        self.assertEqual(direct, "https://cdn2.aceimg.com/AbC123.mp4")

    def test_extract_info(self):
        info = AceimgExtractor().extract_info("https://cdn2.aceimg.com/AbC123.mp4")
        self.assertEqual(info["direct_url"], "https://cdn2.aceimg.com/AbC123.mp4")
        self.assertEqual(info["formats"][0]["ext"], "mp4")


class AceimgDownloadTests(unittest.TestCase):
    def setUp(self):
        self.outdir = tempfile.mkdtemp(prefix="aceimg-test-")

    def tearDown(self):
        shutil.rmtree(self.outdir, ignore_errors=True)

    def test_download_streams_progress_and_writes_file(self):
        payload = b"x" * 40
        calls = []

        def cb(pct, speed, err, downloaded=None, total=None):
            calls.append((pct, downloaded, total))

        with patch(
            "extractors.sites.aceimg.urlopen",
            return_value=_FakeResponse(payload, chunk=8),
        ):
            ok, msg = download_file(
                "https://aceimg.com/upload/?f=qjjZYk7tG.jpg",
                self.outdir,
                progress_cb=cb,
            )
        self.assertTrue(ok, msg)
        with open(os.path.join(self.outdir, "qjjZYk7tG.jpg"), "rb") as fh:
            self.assertEqual(fh.read(), payload)
        downloaded_series = [c[1] for c in calls if c[1] is not None]
        self.assertEqual(downloaded_series, sorted(downloaded_series))
        self.assertEqual(calls[-1][0], 100.0)
        self.assertEqual(calls[-1][2], len(payload))

    def test_download_cancel_removes_partial(self):
        def cb(pct, speed, err, downloaded=None, total=None):
            raise InterruptedError("cancelled")

        with patch(
            "extractors.sites.aceimg.urlopen",
            return_value=_FakeResponse(b"x" * 64, chunk=8),
        ):
            ok, msg = download_file(
                "https://cdn2.aceimg.com/qjjZYk7tG.jpg",
                self.outdir,
                progress_cb=cb,
            )
        self.assertFalse(ok)
        self.assertEqual(msg, "cancelled")
        self.assertFalse(os.path.exists(os.path.join(self.outdir, "qjjZYk7tG.jpg")))

    def test_download_404_is_a_clean_error(self):
        def _raise(_req, timeout=None):
            raise HTTPError("https://cdn.aceimg.com/x.jpg", 404, "Not Found", {}, None)

        with patch("extractors.sites.aceimg.urlopen", side_effect=_raise):
            ok, msg = download_file(
                "https://cdn.aceimg.com/qjjZYk7tG.jpg", self.outdir
            )
        self.assertFalse(ok)
        self.assertIn("404", msg)
        self.assertEqual(os.listdir(self.outdir), [])


class AceimgRegistryTests(unittest.TestCase):
    def test_registry_maps_aceimg_domains(self):
        self.assertEqual(
            ExtractorRegistry.find_extractor("https://cdn2.aceimg.com/qjjZYk7tG.jpg").info.name,
            "aceimg",
        )
        self.assertEqual(
            ExtractorRegistry.find_extractor("https://aceimg.com/upload/?f=qjjZYk7tG.jpg").info.name,
            "aceimg",
        )


if __name__ == "__main__":
    unittest.main()


class AaceimgTests(unittest.TestCase):
    def test_player_link_resolves_to_videos_path(self):
        ex = AceimgExtractor()
        self.assertTrue(ex.can_extract("https://cdn.aaceimg.com/2612.mp4"))
        file_id, direct = resolve_file("https://cdn.aaceimg.com/2612.mp4")
        self.assertEqual(file_id, "2612.mp4")
        self.assertEqual(direct, "https://cdn.aaceimg.com/videos/2612.mp4")

    def test_videos_path_idempotent(self):
        _fid, direct = resolve_file("https://cdn.aaceimg.com/videos/2612.mp4")
        self.assertEqual(direct, "https://cdn.aaceimg.com/videos/2612.mp4")

    def test_registry_routes_subdomain(self):
        import extractors.sites  # noqa: F401
        ex = ExtractorRegistry.find_extractor("https://cdn.aaceimg.com/2612.mp4")
        self.assertEqual(ex.info.name, "aceimg")
