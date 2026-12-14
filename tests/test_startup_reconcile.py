import copy
import json
import os
import tempfile
import unittest
from pathlib import Path

_STATE = tempfile.mkdtemp(prefix="aio-reconcile-")
os.environ["AIO_DOWNLOADER_DIR"] = _STATE
os.environ.pop("GDRIVE_FOLDER_ID", None)

import video_server


def _job(jobid, status, **extra):
    job = {
        "id": jobid,
        "url": f"https://example.com/watch/{jobid}",
        "format": "best",
        "status": status,
        "progress": 0.0,
        "message": "",
        "created_at": "2026-12-06 17:00:00.000000",
        "outdir": _STATE,
    }
    job.update(extra)
    return job


TERMINAL = {
    "job-done": _job("job-done", "done", progress=100.0,
                     message="downloaded x", finished_at="2026-12-06 17:05:00.000000"),
    "job-error": _job("job-error", "error", message="boom",
                      finished_at="2026-12-06 17:05:00.000000"),
    "job-cancelled": _job("job-cancelled", "cancelled", message="Cancelled by user",
                          finished_at="2026-12-06 17:05:00.000000"),
    "job-removed": _job("job-removed", "removed"),
    "job-cleared": _job("job-cleared", "cleared"),
}

NON_TERMINAL = {
    "job-queued": _job("job-queued", "queued"),
    "job-running": _job("job-running", "running", progress=54.4),
    "job-uploading": _job("job-uploading", "uploading", progress=100.0),
    "job-cancelling": _job("job-cancelling", "cancelling", progress=12.0),
}


class StartupReconcileTests(unittest.TestCase):
    def setUp(self):
        self._jobs_file = video_server.JOBS_FILE
        self._saved_jobs = copy.deepcopy(video_server.JOBS)
        self.tmp = Path(tempfile.mkdtemp(prefix="aio-reconcile-jobs-"))
        self.jobs_path = self.tmp / "jobs.json"
        video_server.JOBS_FILE = self.jobs_path
        with video_server.JOBS_LOCK:
            video_server.JOBS.clear()

    def tearDown(self):
        video_server.JOBS_FILE = self._jobs_file
        with video_server.JOBS_LOCK:
            video_server.JOBS.clear()
            video_server.JOBS.update(self._saved_jobs)

    def _write_fixture(self):
        fixture = {}
        fixture.update(copy.deepcopy(TERMINAL))
        fixture.update(copy.deepcopy(NON_TERMINAL))
        self.jobs_path.write_text(json.dumps(fixture, indent=2))
        return fixture

    def test_non_terminal_jobs_reconciled_terminal_untouched(self):
        fixture = self._write_fixture()

        with self.assertLogs("video_server", level="WARNING") as logs:
            video_server.load_jobs()

        with video_server.JOBS_LOCK:
            jobs = copy.deepcopy(video_server.JOBS)

        for jobid in NON_TERMINAL:
            job = jobs[jobid]
            self.assertEqual(job["status"], "error", jobid)
            self.assertEqual(job["message"], video_server.INTERRUPTED_MESSAGE, jobid)
            self.assertTrue(job.get("finished_at"), jobid)
            self.assertEqual(job["url"], fixture[jobid]["url"], jobid)
            self.assertEqual(job["progress"], fixture[jobid]["progress"], jobid)

        for jobid in TERMINAL:
            self.assertEqual(jobs[jobid], fixture[jobid], jobid)

        logged = "\n".join(logs.output)
        for jobid, status in (("job-queued", "queued"), ("job-running", "running"),
                              ("job-uploading", "uploading"), ("job-cancelling", "cancelling")):
            self.assertIn(jobid, logged)
            self.assertIn(f"'{status}'", logged)

        on_disk = json.loads(self.jobs_path.read_text())
        for jobid in NON_TERMINAL:
            self.assertEqual(on_disk[jobid]["status"], "error", jobid)
            self.assertEqual(on_disk[jobid]["message"], video_server.INTERRUPTED_MESSAGE, jobid)
        for jobid in TERMINAL:
            self.assertEqual(on_disk[jobid], fixture[jobid], jobid)

    def test_clean_store_loads_without_changes(self):
        fixture = copy.deepcopy(TERMINAL)
        self.jobs_path.write_text(json.dumps(fixture, indent=2))
        before = self.jobs_path.read_text()

        video_server.load_jobs()

        with video_server.JOBS_LOCK:
            self.assertEqual(copy.deepcopy(video_server.JOBS), fixture)
        self.assertEqual(self.jobs_path.read_text(), before)

    def test_retry_after_reconcile_leaves_part_file_in_place(self):
        if not video_server.FLASK_AVAILABLE:
            self.skipTest("Flask not available")
        fixture = self._write_fixture()
        video_server.load_jobs()

        outdir = Path(self.tmp / "out")
        outdir.mkdir()
        part = outdir / "6k7ufogqkw36.mp4.part"
        part.write_bytes(b"\x00" * 4096)
        with video_server.JOBS_LOCK:
            video_server.JOBS["job-running"]["outdir"] = str(outdir)

        calls = []
        original = video_server.enqueue_download

        def stub(url, **kwargs):
            calls.append((url, kwargs))
            return "new-job-id"

        video_server.enqueue_download = stub
        try:
            client = video_server.app.test_client()
            resp = client.post("/api/retry/job-running")
        finally:
            video_server.enqueue_download = original

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["new_job_id"], "new-job-id")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], fixture["job-running"]["url"])
        self.assertEqual(calls[0][1].get("outdir"), str(outdir))
        self.assertTrue(part.exists())
        self.assertEqual(part.stat().st_size, 4096)


if __name__ == "__main__":
    unittest.main()
