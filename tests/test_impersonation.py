"""Browser impersonation (curl_cffi) wiring for yt-dlp downloads.

Cloudflare's anti-bot 403 keys on the TLS fingerprint; yt-dlp's fix
is --impersonate. These tests pin the contract:

- the shared helper yields the Chrome target when curl_cffi is
  available and degrades to nothing (never an exception) when it is
  not, so a missing library can never crash a job;
- the option actually reaches the yt-dlp invocation in the server's
  shared subprocess args (which the generic extractor's downloads and
  both main legs use) and in the Instagram video leg's own command;
- the generic extractor's Python-API options carry an
  ImpersonateTarget object (a plain string raises in yt-dlp).

The availability probe is patched at the helper module so the tests
do not depend on whether curl_cffi happens to be installed locally.
"""
import os
import tempfile
import unittest
from unittest.mock import patch

_STATE = tempfile.mkdtemp(prefix="aio-impersonate-")
os.environ["AIO_DOWNLOADER_DIR"] = _STATE
os.environ.pop("GDRIVE_FOLDER_ID", None)

import video_server  # noqa: E402
from extractors import impersonation  # noqa: E402
from extractors.sites.generic import GenericExtractor  # noqa: E402
from extractors.sites.instagram import InstagramExtractor  # noqa: E402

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
        # curl_cffi + yt-dlp are hard requirements of the app, so the
        # target must resolve; a string here would crash YoutubeDL.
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
        # The rest of the robustness contract is untouched.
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
