import os
import tempfile
import unittest
from unittest.mock import patch

_STATE = tempfile.mkdtemp(prefix="aio-impersonate-")
os.environ["AIO_DOWNLOADER_DIR"] = _STATE
os.environ.pop("GDRIVE_FOLDER_ID", None)

import video_server
from extractors import impersonation
from extractors.sites.generic import GenericExtractor
from extractors.sites.instagram import InstagramExtractor

REEL_URL = "https://www.instagram.com/reel/C8example/"


def available(value):
    return patch.object(impersonation, "impersonation_available",
                        return_value=value)


class HelperTests(unittest.TestCase):
    def test_cli_args_when_available(self):
        with available(True):
            self.assertEqual(impersonation.cli_args(),
                             ["--impersonate", "chrome"])

    def test_cli_args_when_unavailable(self):
        with available(False):
            self.assertEqual(impersonation.cli_args(), [])

    def test_api_target_when_unavailable(self):
        with available(False):
            self.assertIsNone(impersonation.api_target())

    def test_api_target_is_impersonate_target_object(self):
        with available(True):
            target = impersonation.api_target()
        self.assertIsNotNone(target)
        self.assertEqual(str(target), "chrome")


class ServerArgsTests(unittest.TestCase):
    def test_common_args_include_impersonation(self):
        with available(True):
            args = video_server._ytdlp_common_args()
        self.assertIn("--impersonate", args)
        self.assertEqual(args[args.index("--impersonate") + 1], "chrome")

    def test_common_args_fall_back_without_curl_cffi(self):
        with available(False):
            args = video_server._ytdlp_common_args()
        self.assertNotIn("--impersonate", args)
        self.assertIn("--continue", args)
        self.assertIn("--retries", args)

    def test_download_command_carries_impersonation(self):
        captured = {}

        def fake_stream(cmd, *a, **kw):
            captured["cmd"] = cmd
            return True, "Downloaded"

        with available(True), \
                patch.object(video_server, "_stream_ytdlp", fake_stream):
            ok, _ = video_server.run_yt_dlp_download(
                "https://www.boyfriendtv3.com/videos/1/x/", _STATE, "best")
        self.assertTrue(ok)
        self.assertIn("--impersonate", captured["cmd"])


class InstagramLegTests(unittest.TestCase):
    def test_ytdlp_leg_command_carries_impersonation(self):
        calls = []

        def fake_run(command, timeout=900, line_cb=None):
            calls.append(list(command))
            return 0, ["[download] 100% of    5.00MiB"], False

        ext = InstagramExtractor()
        with tempfile.TemporaryDirectory() as outdir, \
                available(True), \
                patch.object(ext, "_fetch_post",
                             return_value=(None, [("embed", "login wall")])), \
                patch("extractors.sites.instagram._run_streaming", fake_run):
            ok, _msg = ext.download(REEL_URL, outdir, "best", None)
        self.assertTrue(ok)
        self.assertEqual(len(calls), 1)
        self.assertIn("--impersonate", calls[0])
        self.assertEqual(calls[0][calls[0].index("--impersonate") + 1],
                         "chrome")


class GenericApiTests(unittest.TestCase):
    def test_extract_info_passes_impersonate_target(self):
        captured = {}

        class FakeYDL:
            def __init__(self, opts):
                captured["opts"] = opts

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, url, download=False):
                return {"title": "t", "formats": []}

        with available(True), \
                patch("yt_dlp.YoutubeDL", FakeYDL):
            result = GenericExtractor().extract_info(
                "https://www.boyfriendtv3.com/videos/1/x/")
        self.assertNotIn("error", result)
        self.assertEqual(str(captured["opts"]["impersonate"]), "chrome")

    def test_extract_info_omits_impersonation_when_unavailable(self):
        captured = {}

        class FakeYDL:
            def __init__(self, opts):
                captured["opts"] = opts

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, url, download=False):
                return {"title": "t", "formats": []}

        with available(False), \
                patch("yt_dlp.YoutubeDL", FakeYDL):
            result = GenericExtractor().extract_info(
                "https://www.boyfriendtv3.com/videos/1/x/")
        self.assertNotIn("error", result)
        self.assertNotIn("impersonate", captured["opts"])


if __name__ == "__main__":
    unittest.main()
