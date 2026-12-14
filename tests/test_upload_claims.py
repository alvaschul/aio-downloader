import os
import tempfile
import unittest
from pathlib import Path

_STATE = tempfile.mkdtemp(prefix="aio-claims-")
os.environ["AIO_DOWNLOADER_DIR"] = _STATE
os.environ.pop("GDRIVE_FOLDER_ID", None)

import video_server


class FakeUploads:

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
                "before_files": {},
            }

    def test_claim_released_so_next_job_uploads_same_path(self):
        fp = self._write_media()
        self._make_job("job-1")
        video_server.maybe_upload("job-1")
        self.assertEqual(self.fake.calls, [[str(fp)]])
        self.assertIn("gdrive", video_server.JOBS["job-1"])
        self.assertNotIn(str(fp), video_server.CLAIMED_FILES)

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
            video_server.CLAIMED_FILES.add(key)
        self._make_job("job-x")
        with self.assertLogs(video_server.logger, level="WARNING") as logs:
            video_server.maybe_upload("job-x")
        self.assertEqual(self.fake.calls, [])
        self.assertIn(key, video_server.CLAIMED_FILES)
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
