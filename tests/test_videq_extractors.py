import os
import shutil
import tempfile
import time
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
from extractors.sites.jvplayer import JvplayerExtractor
from extractors.sites.jwplyr import JwplyrExtractor
from extractors.sites.vidovr import VidovrExtractor
from extractors.sites.sixma import SixmaExtractor
from extractors.sites.twgd import TwgdExtractor
from extractors.sites.serverhoss import ServerhossExtractor


class VideqExtractorTests(unittest.TestCase):
    def test_host_detection_is_specific(self):
        self.assertTrue(VidovrExtractor().can_extract("https://vidovr.com/d/hv5livk13y4r"))
        self.assertTrue(JwplyrExtractor().can_extract("https://jwplyr.com/d/zpdpprdapi8v"))
        self.assertTrue(DetikwatchExtractor().can_extract("https://detik.watch/d/mlc5scgi93bg"))
        self.assertTrue(JvplayerExtractor().can_extract("https://jvplayer.org/d/ww7f2r0cr5im"))
        self.assertTrue(VidovrExtractor().can_extract("https://vidovr.com/e/hv5livk13y4r"))
        self.assertTrue(JwplyrExtractor().can_extract("https://jwplyr.com/e/bt0o3ecfr8sg"))
        self.assertTrue(DetikwatchExtractor().can_extract("https://detik.watch/e/mlc5scgi93bg"))
        self.assertTrue(JvplayerExtractor().can_extract("https://jvplayer.org/e/ww7f2r0cr5im"))
        self.assertTrue(SixmaExtractor().can_extract("https://sixma.cloud/d/xy4dxmzfv50e"))
        self.assertTrue(SixmaExtractor().can_extract("https://sixma.cloud/e/xy4dxmzfv50e"))
        self.assertFalse(SixmaExtractor().can_extract("https://notsixma.cloud/d/example"))
        self.assertFalse(SixmaExtractor().can_extract("https://sixma.cloud/watch/example"))
        self.assertTrue(TwgdExtractor().can_extract("https://twgd.online/e/jlyttje9vhw9"))
        self.assertTrue(TwgdExtractor().can_extract("https://twgd.online/d/jlyttje9vhw9"))
        self.assertFalse(TwgdExtractor().can_extract("https://nottwgd.online/e/example"))
        self.assertFalse(TwgdExtractor().can_extract("https://twgd.online/watch/example"))
        self.assertTrue(ServerhossExtractor().can_extract("https://serverhoss.com/d/2phjxp0wx6fj"))
        self.assertTrue(ServerhossExtractor().can_extract("https://serverhoss.com/e/2phjxp0wx6fj"))
        self.assertFalse(ServerhossExtractor().can_extract("https://notserverhoss.com/d/example"))
        self.assertFalse(ServerhossExtractor().can_extract("https://serverhoss.com/watch/example"))
        self.assertFalse(VidovrExtractor().can_extract("https://notvidovr.com/d/example"))
        self.assertFalse(JwplyrExtractor().can_extract("https://jwplyr.com/watch/example"))
        self.assertFalse(DetikwatchExtractor().can_extract("https://notdetik.watch/d/example"))
        self.assertFalse(DetikwatchExtractor().can_extract("https://detik.watch/watch/example"))
        self.assertFalse(JvplayerExtractor().can_extract("https://notjvplayer.org/d/example"))
        self.assertFalse(JvplayerExtractor().can_extract("https://jvplayer.org/f/31nqb1ll8qt"))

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

    @patch("extractors.sites._videq._fetch_html")
    def test_resolve_video_jvplayer_var_src_iframe(self, fetch):
        fetch.side_effect = [
            "<script>var SRC = '/ip129jk?id=6d69&amp;t=tok.en';</script>",
            'var playerPath = "https://jvplayer.org/stream.php?bucket=vidoycdn\\u0026id=ww7f2r0cr5im";',
            '<title>0h9l7iytntvx.mp4</title><video><source src="https://mp4-10.overfetch.video/file-token"></video>',
        ]
        direct, title, iframe = resolve_video("https://jvplayer.org/d/ww7f2r0cr5im")
        self.assertEqual(direct, "https://mp4-10.overfetch.video/file-token")
        self.assertEqual(title, "0h9l7iytntvx.mp4")
        self.assertEqual(iframe, "https://jvplayer.org/ip129jk?id=6d69&t=tok.en")
        self.assertEqual(fetch.call_count, 3)

    @patch("extractors.sites._videq._fetch_html")
    def test_resolve_video_embed_route_e(self, fetch):
        fetch.side_effect = [
            '<title>Landing</title><iframe src="/ip129jk?id=1&amp;t=abc"></iframe>',
            'const playerPath = "https://vidovr.com/stream.php?bucket=vidoycdn\\\\u0026id=example";',
            '<title>Example video.mp4</title><video><source src="https://mp4-09.overfetch.video/file-token"></video>',
        ]
        direct, title, iframe = resolve_video("https://vidovr.com/e/example")
        self.assertEqual(direct, "https://mp4-09.overfetch.video/file-token")
        self.assertEqual(title, "Example video.mp4")
        self.assertEqual(fetch.call_count, 3)

    @patch("extractors.sites._videq.resolve_video")
    def test_download_resolved_embed_route_uses_id_as_output_stem(self, resolve):
        resolve.return_value = (
            "https://mp4-09.overfetch.video/file-token",
            "Some Title",
            "https://vidovr.com/ip129jk?id=1&t=abc",
        )
        with _FakeYtdlp("printf '%s\\n' \"$@\" > \"$FAKE_YTDLP_ARGS\"\nexit 0") as fake:
            with tempfile.TemporaryDirectory() as outdir:
                ok, _ = download_resolved("https://vidovr.com/e/hv5livk13y4r", outdir)
            command = fake.args()
        self.assertTrue(ok)
        output = command[command.index("-o") + 1]
        self.assertTrue(output.endswith("hv5livk13y4r.%(ext)s"), output)

    @patch("extractors.sites._videq.resolve_video")
    def test_download_resolved_jvplayer_sends_site_origin_referer(self, resolve):
        resolve.return_value = (
            "https://mp4-10.overfetch.video/file-token",
            "0h9l7iytntvx.mp4",
            "https://jvplayer.org/ip129jk?id=6d69&t=tok.en",
        )
        with _FakeYtdlp("printf '%s\\n' \"$@\" > \"$FAKE_YTDLP_ARGS\"\nexit 0") as fake:
            with tempfile.TemporaryDirectory() as outdir:
                ok, _ = download_resolved(
                    "https://jvplayer.org/d/ww7f2r0cr5im", outdir
                )
            command = fake.args()
        self.assertTrue(ok)
        self.assertEqual(
            command[command.index("--referer") + 1],
            "https://jvplayer.org/",
        )
        self.assertEqual(command[-1], "https://mp4-10.overfetch.video/file-token")

    @patch("extractors.sites._videq.resolve_video")
    def test_download_resolved_sends_site_origin_referer(self, resolve):
        resolve.return_value = (
            "https://mp4-09.overfetch.video/file-token",
            "Detik Example",
            "https://detik.watch/ip129jk?id=abc123&t=tok.en",
        )
        with _FakeYtdlp("printf '%s\\n' \"$@\" > \"$FAKE_YTDLP_ARGS\"\nexit 0") as fake:
            with tempfile.TemporaryDirectory() as outdir:
                ok, _ = download_resolved(
                    "https://detik.watch/d/mlc5scgi93bg", outdir
                )
            command = fake.args()
        self.assertTrue(ok)
        self.assertEqual(
            command[command.index("--referer") + 1],
            "https://detik.watch/",
        )
        self.assertEqual(command[-1], "https://mp4-09.overfetch.video/file-token")

class _FakeYtdlp:

    def __init__(self, body):
        self._body = body
        self._dir = None
        self._args_file = None
        self._pid_file = None
        self._env_patch = None

    def __enter__(self):
        self._dir = tempfile.mkdtemp(prefix="fake-ytdlp-")
        self._args_file = os.path.join(self._dir, "args.txt")
        self._pid_file = os.path.join(self._dir, "pid.txt")
        script = os.path.join(self._dir, "yt-dlp")
        with open(script, "w") as fh:
            fh.write("#!/bin/sh\n" + self._body + "\n")
        os.chmod(script, 0o755)
        self._env_patch = patch.dict(os.environ, {
            "PATH": self._dir + os.pathsep + os.environ.get("PATH", ""),
            "FAKE_YTDLP_ARGS": self._args_file,
            "FAKE_YTDLP_PID": self._pid_file,
        })
        self._env_patch.start()
        return self

    def __exit__(self, *exc):
        self._env_patch.stop()
        shutil.rmtree(self._dir, ignore_errors=True)
        return False

    def args(self):
        with open(self._args_file) as fh:
            return fh.read().splitlines()

    def pid(self):
        with open(self._pid_file) as fh:
            return int(fh.read().strip())


_PROGRESS_SCRIPT = """printf '%s\\n' "$@" > "$FAKE_YTDLP_ARGS"
echo "[download]   0.0% of  100.00MiB at  1.00MiB/s ETA 01:40"
echo "[download]  25.5% of  100.00MiB at  2.00MiB/s ETA 00:37"
echo "[download]  50.0% of  100.00MiB at  2.50MiB/s ETA 00:20"
echo "[download]  99.9% of  100.00MiB at  3.00MiB/s ETA 00:00"
exit 0"""

_RESOLVED = (
    "https://mp4-09.overfetch.video/file-token",
    "Detik Example",
    "https://detik.watch/ip129jk?id=abc123&t=tok.en",
)


class VideqStreamingTests(unittest.TestCase):
    @patch("extractors.sites._videq.resolve_video", return_value=_RESOLVED)
    def test_download_resolved_streams_progress(self, _resolve):
        calls = []
        with _FakeYtdlp(_PROGRESS_SCRIPT):
            with tempfile.TemporaryDirectory() as outdir:
                ok, _msg = download_resolved(
                    "https://detik.watch/d/mlc5scgi93bg", outdir, "best",
                    lambda pct, speed, err, dl=None, total=None:
                        calls.append((pct, speed, err, dl, total)),
                )
        self.assertTrue(ok)
        streamed = [pct for pct, _speed, _err, _dl, _total in calls[:-1]]
        self.assertEqual(streamed, [0.0, 25.5, 50.0, 99.9])
        self.assertIn("2.00MiB/s", [speed for _pct, speed, _err, _dl, _total in calls])
        total_bytes = 100 * 1024 * 1024
        self.assertEqual(calls[1][3], int(total_bytes * 25.5 / 100.0))
        self.assertEqual(calls[1][4], total_bytes)
        self.assertEqual(calls[-1], (100.0, "downloaded", None, total_bytes, total_bytes))

    @patch("extractors.sites._videq.resolve_video", return_value=_RESOLVED)
    def test_download_resolved_cancel_kills_process(self, _resolve):
        def cancelling_cb(_pct, _speed, _err, _dl=None, _total=None):
            raise InterruptedError("cancelled")

        script = (
            'echo $$ > "$FAKE_YTDLP_PID"\n'
            'echo "[download]  10.0% of  100.00MiB at  1.00MiB/s ETA 01:30"\n'
            "exec sleep 60"
        )
        with _FakeYtdlp(script) as fake:
            with tempfile.TemporaryDirectory() as outdir:
                started = time.monotonic()
                ok, msg = download_resolved(
                    "https://detik.watch/d/mlc5scgi93bg", outdir, "best",
                    cancelling_cb,
                )
                elapsed = time.monotonic() - started
            pid = fake.pid()
        self.assertFalse(ok)
        self.assertEqual(msg, "cancelled")
        self.assertLess(elapsed, 20)
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except OSError:
                break
            time.sleep(0.1)
        else:
            self.fail(f"fake yt-dlp process {pid} still running after cancel")

    @patch("extractors.sites._videq.resolve_video", return_value=_RESOLVED)
    def test_download_resolved_failure_reports_tail(self, _resolve):
        script = 'echo "ERROR: unable to download video data" >&2\nexit 1'
        with _FakeYtdlp(script):
            with tempfile.TemporaryDirectory() as outdir:
                ok, msg = download_resolved(
                    "https://detik.watch/d/mlc5scgi93bg", outdir
                )
        self.assertFalse(ok)
        self.assertIn("ERROR: unable to download video data", msg)


class VideqRegistryTests(unittest.TestCase):
    def test_registry_maps_both_domains(self):
        import extractors.sites
        self.assertEqual(ExtractorRegistry.find_extractor("https://vidovr.com/d/example").info.name, "vidovr")
        self.assertEqual(ExtractorRegistry.find_extractor("https://jwplyr.com/d/example").info.name, "jwplyr")
        self.assertEqual(ExtractorRegistry.find_extractor("https://detik.watch/d/example").info.name, "detikwatch")
        self.assertEqual(ExtractorRegistry.find_extractor("https://jvplayer.org/d/example").info.name, "jvplayer")
        self.assertEqual(ExtractorRegistry.find_extractor("https://vidovr.com/e/example").info.name, "vidovr")
        self.assertEqual(ExtractorRegistry.find_extractor("https://jwplyr.com/e/example").info.name, "jwplyr")
        self.assertEqual(ExtractorRegistry.find_extractor("https://twgd.online/e/jlyttje9vhw9").info.name, "twgd")
        self.assertEqual(ExtractorRegistry.find_extractor("https://serverhoss.com/d/2phjxp0wx6fj").info.name, "serverhoss")


if __name__ == "__main__":
    unittest.main()
