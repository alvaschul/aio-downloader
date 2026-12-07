import os
import tempfile
import unittest
from unittest.mock import patch

from extractors.registry import ExtractorRegistry
from extractors.sites.instagram import InstagramExtractor

PHOTO_URL = "https://www.instagram.com/p/DgpBSOnSy0J/"
REEL_URL = "https://www.instagram.com/reel/C8example/"
NO_VIDEO_LINE = "ERROR: [Instagram] DgpBSOnSy0J: There is no video in this post"
# The other phrasing yt-dlp uses for photo posts (seen live 2026-12-07).
NO_VIDEO_FORMATS_LINE = (
    "ERROR: [Instagram] DgpBSOnSy0J: No video formats found!; "
    "please report this issue on https://github.com/yt-dlp/yt-dlp/issues?q=")
NO_VIDEO_FORMATS_MIXED_CASE_LINE = (
    "ERROR: [Instagram] DgpBSOnSy0J: nO ViDeO fOrMaTs FoUnD!")


def make_runner(ytdlp_result, gallery_result=None, gallery_files=()):
    """Fake _run_streaming: dispatches on the command's executable and
    replays canned (rc, lines, timed_out) results. The gallery-dl fake
    also materialises gallery_files under the -d directory (paths may be
    nested, like gallery-dl's category dirs) and feeds line_cb so the
    file-count progress path runs."""
    calls = []

    def _fake(command, timeout=900, line_cb=None):
        calls.append(list(command))
        if command[0] == "yt-dlp":
            rc, lines, timed_out = ytdlp_result
        else:
            rc, lines, timed_out = gallery_result
            if gallery_files:
                outdir = command[command.index("-d") + 1]
                for rel in gallery_files:
                    path = os.path.join(outdir, rel)
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    with open(path, "wb") as fh:
                        fh.write(b"\xff\xd8\xff")  # jpeg magic, content irrelevant
                    if line_cb:
                        line_cb(f"/{rel}")
        for line in lines:
            if line_cb:
                line_cb(line)
        return rc, lines, timed_out

    _fake.calls = calls
    return _fake


class InstagramRoutingTests(unittest.TestCase):
    def setUp(self):
        self.ext = InstagramExtractor()
        self.tmp = tempfile.TemporaryDirectory()
        self.outdir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_can_extract_unchanged(self):
        self.assertTrue(self.ext.can_extract(PHOTO_URL))
        self.assertTrue(self.ext.can_extract(REEL_URL))
        self.assertTrue(self.ext.can_extract("https://www.instagram.com/tv/C8example/"))
        self.assertFalse(self.ext.can_extract("https://www.instagram.com/someuser/"))
        self.assertFalse(self.ext.can_extract("https://example.com/p/DgpBSOnSy0J/"))
        self.assertEqual(
            ExtractorRegistry.find_extractor(PHOTO_URL).info.name, "instagram")

    def test_video_post_uses_ytdlp_only(self):
        runner = make_runner((0, ["[download] 100% of    5.00MiB"], False))
        progress = []
        with patch("extractors.sites.instagram._run_streaming", runner):
            ok, msg = self.ext.download(REEL_URL, self.outdir, "best", None,
                                        progress_cb=lambda *a: progress.append(a))
        self.assertTrue(ok)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(runner.calls[0][0], "yt-dlp")

    def test_ytdlp_progress_reports_sizes(self):
        lines = ["[download]  50.0% of   10.00MiB at    1.00MiB/s ETA 00:05"]
        runner = make_runner((0, lines, False))
        progress = []
        with patch("extractors.sites.instagram._run_streaming", runner):
            ok, _msg = self.ext.download(REEL_URL, self.outdir, "best", None,
                                         progress_cb=lambda *a: progress.append(a))
        self.assertTrue(ok)
        pct, speed, err, downloaded, total = progress[-1]
        self.assertEqual(pct, 50.0)
        self.assertEqual(total, 10 * 1024 * 1024)
        self.assertEqual(downloaded, 5 * 1024 * 1024)

    def test_photo_post_falls_through_to_gallery(self):
        runner = make_runner(
            (1, [NO_VIDEO_LINE], False),
            gallery_result=(0, [], False),
            gallery_files=("instagram/user/01.jpg",
                           "instagram/user/02.jpg",
                           "instagram/user/03.jpg"),
        )
        with patch("extractors.sites.instagram._run_streaming", runner), \
             patch("extractors.sites.instagram._gallery_dl_bin",
                   return_value="/fake/gallery-dl"):
            ok, msg = self.ext.download(PHOTO_URL, self.outdir, "best", None)
        self.assertTrue(ok)
        self.assertIn("3 photo(s) via gallery-dl", msg)
        self.assertEqual(len(runner.calls), 2)
        self.assertEqual(runner.calls[1][0], "/fake/gallery-dl")
        # carousel files flattened into outdir for the upload pass
        self.assertEqual(sorted(os.listdir(self.outdir)),
                         ["01.jpg", "02.jpg", "03.jpg"])

    def test_no_video_formats_found_falls_through_to_gallery(self):
        runner = make_runner(
            (1, [NO_VIDEO_FORMATS_LINE], False),
            gallery_result=(0, [], False),
            gallery_files=("instagram/user/01.jpg",),
        )
        with patch("extractors.sites.instagram._run_streaming", runner), \
             patch("extractors.sites.instagram._gallery_dl_bin",
                   return_value="/fake/gallery-dl"):
            ok, msg = self.ext.download(PHOTO_URL, self.outdir, "best", None)
        self.assertTrue(ok)
        self.assertIn("1 photo(s) via gallery-dl", msg)
        self.assertEqual(len(runner.calls), 2)
        self.assertEqual(runner.calls[1][0], "/fake/gallery-dl")

    def test_no_video_mixed_case_falls_through_to_gallery(self):
        runner = make_runner(
            (1, [NO_VIDEO_FORMATS_MIXED_CASE_LINE], False),
            gallery_result=(0, [], False),
            gallery_files=("instagram/user/01.jpg",),
        )
        with patch("extractors.sites.instagram._run_streaming", runner), \
             patch("extractors.sites.instagram._gallery_dl_bin",
                   return_value="/fake/gallery-dl"):
            ok, msg = self.ext.download(PHOTO_URL, self.outdir, "best", None)
        self.assertTrue(ok)
        self.assertIn("1 photo(s) via gallery-dl", msg)
        self.assertEqual(len(runner.calls), 2)
        self.assertEqual(runner.calls[1][0], "/fake/gallery-dl")

    def test_gallery_failure_surfaces_gallery_error(self):
        runner = make_runner(
            (1, [NO_VIDEO_LINE], False),
            gallery_result=(1, ["[instagram][error] ERROR: Login required"], False),
        )
        with patch("extractors.sites.instagram._run_streaming", runner), \
             patch("extractors.sites.instagram._gallery_dl_bin",
                   return_value="/fake/gallery-dl"):
            ok, msg = self.ext.download(PHOTO_URL, self.outdir, "best", None)
        self.assertFalse(ok)
        self.assertIn("Login required", msg)
        self.assertNotIn("no video in this post", msg.lower())

    def test_other_ytdlp_failure_does_not_fall_through(self):
        runner = make_runner(
            (1, ["ERROR: [Instagram] C8example: login required"], False))
        with patch("extractors.sites.instagram._run_streaming", runner):
            ok, msg = self.ext.download(REEL_URL, self.outdir, "best", None)
        self.assertFalse(ok)
        self.assertIn("login required", msg)
        self.assertEqual(len(runner.calls), 1)

    def test_gallery_dl_missing_is_a_clear_error(self):
        runner = make_runner((1, [NO_VIDEO_LINE], False))
        with patch("extractors.sites.instagram._run_streaming", runner), \
             patch("extractors.sites.instagram._gallery_dl_bin", return_value=None):
            ok, msg = self.ext.download(PHOTO_URL, self.outdir, "best", None)
        self.assertFalse(ok)
        self.assertIn("gallery-dl", msg)
        self.assertIn("not installed", msg)
        self.assertEqual(len(runner.calls), 1)

    def test_cookies_threaded_to_both_legs(self):
        cookies = os.path.join(self.outdir, "cookies.txt")
        with open(cookies, "w") as fh:
            fh.write("# Netscape HTTP Cookie File\n")
        runner = make_runner(
            (1, [NO_VIDEO_LINE], False),
            gallery_result=(0, [], False),
            gallery_files=("instagram/user/01.jpg",),
        )
        with patch("extractors.sites.instagram._run_streaming", runner), \
             patch("extractors.sites.instagram._gallery_dl_bin",
                   return_value="/fake/gallery-dl"):
            ok, _msg = self.ext.download(PHOTO_URL, self.outdir, "best", cookies)
        self.assertTrue(ok)
        for cmd in runner.calls:
            self.assertIn("--cookies", cmd)
            self.assertEqual(cmd[cmd.index("--cookies") + 1], cookies)

    def test_cancel_during_ytdlp(self):
        def _cb(*_a):
            raise InterruptedError("cancelled")

        def _runner(command, timeout=900, line_cb=None):
            # the real _run_streaming lets line_cb's InterruptedError
            # propagate after killing the child
            line_cb("[download]  10.0% of   10.00MiB at    1.00MiB/s")
            return 0, [], False

        with patch("extractors.sites.instagram._run_streaming", _runner):
            ok, msg = self.ext.download(REEL_URL, self.outdir, "best", None,
                                        progress_cb=_cb)
        self.assertFalse(ok)
        self.assertEqual(msg, "cancelled")


if __name__ == "__main__":
    unittest.main()
