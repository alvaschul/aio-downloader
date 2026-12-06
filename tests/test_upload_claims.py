"""CLAIMED_FILES lifecycle tests for maybe_upload.

Regression: a job's upload pass claimed its output paths in CLAIMED_FILES
but never released them, so a LATER job producing the same output path
(the detik-family extractors name output by video id) had every candidate
already "claimed" and its upload pass returned silently — no upload, no
gdrive_error, no log line. The file simply never reached Drive.

Claims must span only a single upload pass: released when the pass ends
(success, error, or exception), still respected while a pass is in
flight, and a fully-claimed skip must be logged and noted on the job.

The Drive layer is faked: video_server._gdrive_mod.upload_completed_files
is replaced with a recorder. All server state lives in a temp
AIO_DOWNLOADER_DIR set BEFORE video_server is imported, since the server
binds its tools dir at import time.
"""
import os
import tempfile
import unittest
from pathlib import Path

_STATE = tempfile.mkdtemp(prefix="aio-claims-")
os.environ["AIO_DOWNLOADER_DIR"] = _STATE
os.environ.pop("GDRIVE_FOLDER_ID", None)

import video_server  # noqa: E402


class FakeUploads:
    """Stands in for _gdrive_mod.upload_completed_files: records each
    call's paths and reports one successful upload per path."""

    def __init__(self):
        self.calls = []

    def __call__(self, paths, uploader=None):
        paths = [str(p) for p in paths]
        self.calls.append(paths)
        uploaded = [{
            "id": f"fake-{i}",
            "name": Path(p).name,
            "link": f"https://drive.fake/{Path(p).name}",
            "path": p,
        } for i, p in enumerate(paths)]
        return uploaded, []


class UploadClaimTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(video_server.GDRIVE_AVAILABLE,
                        "gdrive_upload must import for these tests")
        self.outdir = Path(tempfile.mkdtemp(prefix="aio-claims-out-"))
        self.fake = FakeUploads()
        self._real_upload = video_server._gdrive_mod.upload_completed_files
        video_server._gdrive_mod.upload_completed_files = self.fake
        self._real_delete_local = video_server.GDRIVE_DELETE_LOCAL
        video_server.GDRIVE_DELETE_LOCAL = False
        with video_server.JOBS_LOCK:
            video_server.JOBS.clear()
            video_server.CLAIMED_FILES.clear()

    def tearDown(self):
        video_server._gdrive_mod.upload_completed_files = self._real_upload
        video_server.GDRIVE_DELETE_LOCAL = self._real_delete_local
        with video_server.JOBS_LOCK:
            video_server.JOBS.clear()
            video_server.CLAIMED_FILES.clear()

    def _write_media(self, name="video.mp4"):
        fp = self.outdir / name
        fp.write_bytes(b"\x00" * 64)
        return fp

    def _make_job(self, jobid):
        with video_server.JOBS_LOCK:
            video_server.JOBS[jobid] = {
                "id": jobid,
                "status": "uploading",
                "url": "https://example.invalid/watch/1",
                "outdir": str(self.outdir),
                "started_at": None,
                # empty snapshot: every media file present counts as new
                "before_files": {},
            }

    def test_claim_released_so_next_job_uploads_same_path(self):
        fp = self._write_media()
        self._make_job("job-1")
        video_server.maybe_upload("job-1")
        self.assertEqual(self.fake.calls, [[str(fp)]])
        self.assertIn("gdrive", video_server.JOBS["job-1"])
        # the claim must not outlive the pass that took it
        self.assertNotIn(str(fp), video_server.CLAIMED_FILES)

        # A second job produces the SAME output path (extractor files are
        # named by video id) — it must get its own upload pass.
        self._make_job("job-2")
        video_server.maybe_upload("job-2")
        self.assertEqual(self.fake.calls, [[str(fp)], [str(fp)]])
        job2 = video_server.JOBS["job-2"]
        self.assertIn("gdrive", job2)
        self.assertNotIn("gdrive_note", job2)
        self.assertNotIn(str(fp), video_server.CLAIMED_FILES)

    def test_in_flight_claim_not_double_claimed_and_skip_is_recorded(self):
        fp = self._write_media()
        key = str(fp)
        with video_server.JOBS_LOCK:
            video_server.CLAIMED_FILES.add(key)  # another pass in flight
        self._make_job("job-x")
        with self.assertLogs(video_server.logger, level="WARNING") as logs:
            video_server.maybe_upload("job-x")
        # no double upload, and the other pass's claim is left alone
        self.assertEqual(self.fake.calls, [])
        self.assertIn(key, video_server.CLAIMED_FILES)
        # but the skip is visible: a log line AND a note on the job
        self.assertTrue(any("skipped" in line for line in logs.output))
        job = video_server.JOBS["job-x"]
        self.assertIn("gdrive_note", job)
        self.assertNotIn("gdrive", job)

    def test_claim_released_when_upload_pass_raises(self):
        fp = self._write_media()

        def boom(paths, uploader=None):
            raise RuntimeError("drive exploded")

        video_server._gdrive_mod.upload_completed_files = boom
        self._make_job("job-err")
        with self.assertRaises(RuntimeError):
            video_server.maybe_upload("job-err")
        self.assertNotIn(str(fp), video_server.CLAIMED_FILES)


if __name__ == "__main__":
    unittest.main()
