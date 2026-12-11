"""Queue controls: pause/resume, reorder, bulk retry, clear completed."""
import os
import time
import unittest

import test_parallel_queue as harness  # noqa: F401
from test_parallel_queue import ConcurrencyTracker, _STATE, job_status, wait_for

import drive_settings
import video_server


class QueueControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = video_server.app.test_client()

    def setUp(self):
        os.environ["AIO_DOWNLOADER_DIR"] = _STATE
        self.tracker = ConcurrencyTracker()
        self._real_dl = video_server.run_yt_dlp_download
        video_server.run_yt_dlp_download = self.tracker.make_fake(duration=3.0)
        with video_server.JOBS_LOCK:
            video_server.JOBS.clear()
            video_server.save_jobs()
        while not video_server.TASK_QUEUE.empty():
            video_server.TASK_QUEUE.get()
            video_server.TASK_QUEUE.task_done()
        drive_settings.save_settings({"max_parallel": 1, "site_rules": {}})
        video_server.ensure_workers()

    def tearDown(self):
        video_server.run_yt_dlp_download = self._real_dl
        drive_settings.save_settings({"max_parallel": 3, "site_rules": {}})

    def test_pause_and_resume_running_job(self):
        jobid = video_server.enqueue_download("https://example.com/pause-me")
        self.assertTrue(wait_for(lambda: job_status(jobid) == "running"))
        resp = self.client.post(f"/api/pause/{jobid}")
        self.assertEqual(resp.get_json()["status"], "paused")
        self.assertTrue(wait_for(lambda: job_status(jobid) == "paused"))
        time.sleep(0.4)
        self.assertEqual(job_status(jobid), "paused")  # not finishing
        resp = self.client.post(f"/api/resume/{jobid}")
        self.assertEqual(resp.get_json()["status"], "running")
        self.assertTrue(wait_for(lambda: job_status(jobid) == "done",
                                 timeout=10))

    def test_paused_queued_job_is_skipped_then_resumes(self):
        first = video_server.enqueue_download("https://example.com/first")
        second = video_server.enqueue_download("https://example.com/second")
        third = video_server.enqueue_download("https://example.com/third")
        self.assertTrue(wait_for(lambda: job_status(first) == "running"))
        self.client.post(f"/api/pause/{second}")
        # third runs before the paused second once first finishes
        self.assertTrue(wait_for(lambda: job_status(third) == "done",
                                 timeout=12))
        self.assertEqual(job_status(second), "queued")
        self.client.post(f"/api/resume/{second}")
        self.assertTrue(wait_for(lambda: job_status(second) == "done",
                                 timeout=10))

    def test_reorder_queued_jobs(self):
        first = video_server.enqueue_download("https://example.com/blocker")
        a = video_server.enqueue_download("https://example.com/a")
        b = video_server.enqueue_download("https://example.com/b")
        self.assertTrue(wait_for(lambda: job_status(first) == "running"))
        resp = self.client.post(f"/api/move/{b}", json={"direction": -1})
        self.assertTrue(resp.get_json()["moved"])
        order = [j for j in resp.get_json()["order"] if j in (a, b)]
        self.assertEqual(order, [b, a])
        # b now completes before a
        self.assertTrue(wait_for(lambda: job_status(b) == "done", timeout=12))
        self.assertNotEqual(job_status(a), "done")
        self.assertTrue(wait_for(lambda: job_status(a) == "done", timeout=10))

    def test_bulk_retry_and_clear_completed(self):
        with video_server.JOBS_LOCK:
            for jid, status in [("e1", "error"), ("e2", "error"),
                                ("d1", "done"), ("c1", "cancelled")]:
                video_server.JOBS[jid] = {
                    "id": jid, "status": status,
                    "url": f"https://example.com/{jid}",
                    "extractor": "generic", "format": "best",
                    "created_at": "2026-01-01 00:00:00"}
            video_server.save_jobs()
        resp = self.client.post("/api/clear-completed")
        self.assertEqual(resp.get_json()["removed"], 2)
        with video_server.JOBS_LOCK:
            self.assertEqual(set(video_server.JOBS), {"e1", "e2"})
        resp = self.client.post("/api/retry-failed")
        self.assertEqual(resp.get_json()["retried"], 2)
        for new_id in resp.get_json()["new_job_ids"]:
            self.assertTrue(wait_for(
                lambda nid=new_id: job_status(nid) == "done", timeout=12))


if __name__ == "__main__":
    unittest.main()
