"""Upgrade tests: parallel worker pool and per-job cancel.

The downloader is stubbed: a fake yt-dlp runner that "downloads" for a
few seconds, reports progress (which is where cancel interrupts), and
registers a fake process so /api/cancel can terminate it — exactly the
hooks the real runner uses. No network, no real Drive, no real yt-dlp.

All state (settings.json, jobs.json) lives in a temp AIO_DOWNLOADER_DIR
set BEFORE video_server is imported, since the server binds its tools
dir at import time.
"""
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

_STATE = tempfile.mkdtemp(prefix="aio-upgrades-")
os.environ["AIO_DOWNLOADER_DIR"] = _STATE
os.environ.pop("AIO_MAX_PARALLEL", None)
os.environ.pop("GDRIVE_FOLDER_ID", None)

import drive_settings  # noqa: E402
import video_server  # noqa: E402


class FakeProc:
    """Stands in for the yt-dlp subprocess; terminate() is what cancel calls."""

    def __init__(self):
        self.killed = False

    def poll(self):
        return -15 if self.killed else None

    def terminate(self):
        self.killed = True


class ConcurrencyTracker:
    def __init__(self):
        self.lock = threading.Lock()
        self.active = 0
        self.max_active = 0
        self.intervals = {}  # url -> (start, end)

    def make_fake(self, duration=2.5):
        tracker = self

        def fake_download(url, outdir, fmt, cookies_path=None, progress_cb=None,
                          on_proc=None, on_item=None, playlist_cap=None):
            proc = FakeProc()
            if on_proc:
                on_proc(proc)
            start = time.time()
            with tracker.lock:
                tracker.active += 1
                tracker.max_active = max(tracker.max_active, tracker.active)
            try:
                while time.time() - start < duration:
                    if proc.killed:
                        return False, "terminated"
                    if progress_cb:
                        progress_cb(50.0, None, None)  # raises when cancelled
                    time.sleep(0.05)
                return True, "Downloaded"
            finally:
                with tracker.lock:
                    tracker.active -= 1
                    tracker.intervals[url] = (start, time.time())

        return fake_download


def wait_for(predicate, timeout=15.0, interval=0.05):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def job_status(jobid):
    with video_server.JOBS_LOCK:
        job = video_server.JOBS.get(jobid)
        return job.get("status") if job else None


class ParallelQueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = video_server.app.test_client()

    def setUp(self):
        os.environ["AIO_DOWNLOADER_DIR"] = _STATE
        self.tracker = ConcurrencyTracker()
        fake = self.tracker.make_fake()
        self._real_dl = video_server.run_yt_dlp_download
        self._real_dl_aria2 = video_server.run_yt_dlp_download_using_external_aria2
        video_server.run_yt_dlp_download = fake
        video_server.run_yt_dlp_download_using_external_aria2 = fake
        with video_server.JOBS_LOCK:
            video_server.JOBS.clear()
            video_server.save_jobs()
        while not video_server.TASK_QUEUE.empty():
            video_server.TASK_QUEUE.get()
            video_server.TASK_QUEUE.task_done()
        drive_settings.save_settings({"max_parallel": 3, "site_rules": {}})
        video_server.ensure_workers()

    def tearDown(self):
        video_server.run_yt_dlp_download = self._real_dl
        video_server.run_yt_dlp_download_using_external_aria2 = self._real_dl_aria2

    def test_three_jobs_run_in_parallel_and_middle_cancel_is_isolated(self):
        urls = [f"https://example.com/video{i}" for i in (1, 2, 3)]
        ids = [video_server.enqueue_download(u) for u in urls]

        # All three must be RUNNING at the same time (pool of 3).
        self.assertTrue(
            wait_for(lambda: all(job_status(j) == "running" for j in ids)),
            f"jobs did not all start: {[job_status(j) for j in ids]}",
        )

        # Cancel the middle job through the real API path.
        resp = self.client.post(f"/api/cancel/{ids[1]}")
        self.assertEqual(resp.status_code, 200)

        self.assertTrue(
            wait_for(lambda: job_status(ids[1]) == "cancelled"),
            f"middle job not cancelled: {job_status(ids[1])}",
        )
        self.assertTrue(
            wait_for(lambda: job_status(ids[0]) == "done" and job_status(ids[2]) == "done"),
            f"survivors did not finish: {[job_status(j) for j in ids]}",
        )
        # Parallelism proof: all three overlapped in time, peak concurrency 3.
        self.assertEqual(self.tracker.max_active, 3)
        starts = [self.tracker.intervals[u][0] for u in urls]
        ends = [self.tracker.intervals[u][1] for u in urls]
        self.assertLess(max(starts), min(ends))

        # Retry of the cancelled job still works.
        resp = self.client.post(f"/api/retry/{ids[1]}")
        self.assertEqual(resp.status_code, 200)
        new_id = resp.get_json()["new_job_id"]
        self.assertTrue(
            wait_for(lambda: job_status(new_id) == "done", timeout=15),
            f"retried job did not finish: {job_status(new_id)}",
        )

    def test_max_parallel_settings_round_trip_and_clamp(self):
        drive_settings.save_settings({"max_parallel": 4})
        self.assertEqual(drive_settings.load_settings()["max_parallel"], 4)
        self.assertEqual(drive_settings.effective_max_parallel(), 4)
        drive_settings.save_settings({"max_parallel": 99})
        self.assertEqual(drive_settings.load_settings()["max_parallel"], 4)
        drive_settings.save_settings({"max_parallel": 0})
        self.assertEqual(drive_settings.load_settings()["max_parallel"], 1)
        with self.assertRaises(ValueError):
            drive_settings.save_settings({"max_parallel": "lots"})
        # env override wins over settings
        os.environ["AIO_MAX_PARALLEL"] = "1"
        try:
            self.assertEqual(drive_settings.effective_max_parallel(), 1)
        finally:
            os.environ.pop("AIO_MAX_PARALLEL", None)
        drive_settings.save_settings({"max_parallel": 2})

    def test_settings_api_exposes_and_updates_max_parallel(self):
        resp = self.client.get("/api/settings")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("max_parallel", resp.get_json())
        resp = self.client.post("/api/settings", json={"max_parallel": 3})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["max_parallel"], 3)
        self.assertEqual(drive_settings.load_settings()["max_parallel"], 3)
        drive_settings.save_settings({"max_parallel": 2})


