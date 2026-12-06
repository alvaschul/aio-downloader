"""Download-size reporting: progress parsers and the job record.

Both progress parsers (video_server's, and the _videq family's local one)
must surface byte counts alongside percent/speed: total + derived
downloaded for "% of X" lines, downloaded-only for percent-less lines,
nothing for unrelated output. And a streamed fake download driven through
the real process_job must leave size_downloaded/size_total populated on
the job record (the UI renders them next to the speed).

All server state lives in a temp AIO_DOWNLOADER_DIR set BEFORE
video_server is imported; the Drive layer is faked exactly like
tests/test_upload_claims.py does it.
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_STATE = tempfile.mkdtemp(prefix="aio-sizes-")
os.environ["AIO_DOWNLOADER_DIR"] = _STATE
os.environ.pop("GDRIVE_FOLDER_ID", None)

import video_server  # noqa: E402
from extractors.sites import _videq  # noqa: E402

MIB = 1024 ** 2
TOTAL_927 = int(927.65 * MIB)


class ServerProgressParserTests(unittest.TestCase):
    def test_percent_total_line(self):
        pct, speed, dl, total = video_server._parse_progress(
            "[download]  12.3% of  927.65MiB at  407.74KiB/s ETA 00:05")
        self.assertEqual(pct, 12.3)
        self.assertEqual(speed, "407.74KiB/s")
        self.assertEqual(total, TOTAL_927)
        self.assertEqual(dl, int(TOTAL_927 * 12.3 / 100.0))

    def test_downloaded_only_line(self):
        pct, speed, dl, total = video_server._parse_progress(
            "[download]  12.34MiB at  500.00KiB/s ETA 00:05")
        self.assertIsNone(pct)
        self.assertEqual(speed, "500.00KiB/s")
        self.assertEqual(dl, int(12.34 * MIB))
        self.assertIsNone(total)

    def test_estimated_total_line(self):
        pct, _speed, dl, total = video_server._parse_progress(
            "[download]  50.0% of ~ 10.00MiB at  2.00MiB/s ETA 00:02")
        self.assertEqual(pct, 50.0)
        self.assertEqual(total, 10 * MIB)
        self.assertEqual(dl, 5 * MIB)

    def test_aria2_fragment_line(self):
        pct, _speed, dl, total = video_server._parse_progress(
            "[#2089b8 1.25MiB/100.00MiB(1%) CN:1 DL:456KiB ETA:17s]")
        self.assertEqual(pct, 1.0)
        self.assertEqual(dl, int(1.25 * MIB))
        self.assertEqual(total, 100 * MIB)

    def test_garbage_lines(self):
        empty = (None, None, None, None)
        self.assertEqual(video_server._parse_progress("just some log noise"), empty)
        self.assertEqual(
            video_server._parse_progress("[download] Downloading item 3 of 10"),
            empty)
        self.assertEqual(
            video_server._parse_progress("[download] Destination: /tmp/x.mp4"),
            empty)


class VideqProgressParserTests(unittest.TestCase):
    def test_percent_total_line(self):
        pct, speed, dl, total = _videq._parse_progress(
            "[download]  12.3% of  927.65MiB at  407.74KiB/s ETA 00:05")
        self.assertEqual(pct, 12.3)
        self.assertEqual(speed, "407.74KiB/s")
        self.assertEqual(total, TOTAL_927)
        self.assertEqual(dl, int(TOTAL_927 * 12.3 / 100.0))

    def test_downloaded_only_line(self):
        pct, speed, dl, total = _videq._parse_progress(
            "[download]  12.34MiB at  500.00KiB/s ETA 00:05")
        self.assertIsNone(pct)
        self.assertEqual(speed, "500.00KiB/s")
        self.assertEqual(dl, int(12.34 * MIB))
        self.assertIsNone(total)

    def test_garbage_lines(self):
        empty = (None, None, None, None)
        self.assertEqual(_videq._parse_progress("just some log noise"), empty)
        self.assertEqual(
            _videq._parse_progress("[download] Destination: /tmp/x.mp4"), empty)
        self.assertEqual(
            _videq._parse_progress("[info] 12.3% of  927.65MiB at  1.00MiB/s"),
            empty)


class _FakeYtdlp:
    """A throwaway ``yt-dlp`` executable placed first on PATH (same trick
    as tests/test_videq_extractors.py): prints canned progress lines and
    materialises the file named by the -o template."""

    SCRIPT = """#!/bin/sh
out=""
prev=""
for a in "$@"; do
  if [ "$prev" = "-o" ]; then out="$a"; fi
  prev="$a"
done
out=$(printf '%s' "$out" | sed 's/%(title)s/Fake Title/; s/%(ext)s/mp4/')
printf 'fake-video-bytes' > "$out"
echo "[download]   0.0% of   10.00MiB at  1.00MiB/s ETA 00:10"
echo "[download]  50.0% of   10.00MiB at  2.00MiB/s ETA 00:02"
echo "[download] 100.0% of   10.00MiB at  3.00MiB/s ETA 00:00"
exit 0
"""

    def __enter__(self):
        self._dir = tempfile.mkdtemp(prefix="fake-ytdlp-sizes-")
        exe = Path(self._dir) / "yt-dlp"
        exe.write_text(self.SCRIPT)
        exe.chmod(0o755)
        self._old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = self._dir + os.pathsep + self._old_path
        return self

    def __exit__(self, *exc):
        os.environ["PATH"] = self._old_path


class JobRecordSizeTests(unittest.TestCase):
    def test_streamed_download_populates_job_sizes(self):
        outdir = tempfile.mkdtemp(prefix="aio-sizes-out-")
        with _FakeYtdlp():
            jobid = video_server.enqueue_download(
                "https://example.com/video", outdir=outdir)
            try:
                video_server.TASK_QUEUE.get_nowait()  # driven directly below
            except Exception:
                pass
            try:
                with patch.object(
                        video_server._gdrive_mod, "upload_completed_files",
                        lambda paths, uploader=None: ([], [])):
                    video_server.process_job(jobid)
            finally:
                with video_server.JOBS_LOCK:
                    job = dict(video_server.JOBS.get(jobid) or {})
                    video_server.JOBS.pop(jobid, None)
        self.assertEqual(job.get("status"), "done")
        self.assertEqual(job.get("size_total"), 10 * MIB)
        self.assertEqual(job.get("size_downloaded"), 10 * MIB)


if __name__ == "__main__":
    unittest.main()
