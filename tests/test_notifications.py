"""Job-done notification tests: webhook setting + watcher logic."""
import unittest
from unittest.mock import patch

import test_parallel_queue as harness  # noqa: F401
from test_parallel_queue import _STATE
import os

import drive_settings
import video_server


class WebhookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = video_server.app.test_client()

    def setUp(self):
        os.environ["AIO_DOWNLOADER_DIR"] = _STATE
        with video_server.JOBS_LOCK:
            video_server.JOBS.clear()
            video_server.save_jobs()
        drive_settings.save_settings({"notify_webhook": ""})

    def tearDown(self):
        drive_settings.save_settings({"notify_webhook": ""})

    def test_webhook_setting_roundtrip_and_validation(self):
        resp = self.client.post("/api/settings", json={
            "notify_webhook": "https://example.com/hook"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["notify_webhook"],
                         "https://example.com/hook")
        resp = self.client.post("/api/settings", json={
            "notify_webhook": "not-a-url"})
        self.assertEqual(resp.status_code, 400)

    def test_watcher_fires_once_on_transition_not_on_history(self):
        drive_settings.save_settings(
            {"notify_webhook": "https://example.com/hook"})
        with video_server.JOBS_LOCK:
            video_server.JOBS["j1"] = {
                "id": "j1", "status": "running", "url": "https://x/v",
                "extractor": "generic"}
            video_server.JOBS["j2"] = {
                "id": "j2", "status": "done", "url": "https://x/old",
                "extractor": "generic"}
        sent = []
        with patch.object(video_server, "_post_webhook",
                          lambda url, payload: sent.append((url, payload))):
            prev = video_server._check_job_notifications(
                {"j1": "running", "j2": "done"})
            self.assertEqual(sent, [])  # nothing transitioned yet
            with video_server.JOBS_LOCK:
                video_server.JOBS["j1"]["status"] = "done"
                video_server.JOBS["j1"]["gdrive"] = {
                    "link": "https://drive.example/f"}
            prev = video_server._check_job_notifications(prev)
            self.assertEqual(len(sent), 1)
            url, payload = sent[0]
            self.assertEqual(url, "https://example.com/hook")
            self.assertEqual(payload["status"], "done")
            self.assertEqual(payload["drive_link"], "https://drive.example/f")
            # No re-fire while it stays done.
            video_server._check_job_notifications(prev)
            self.assertEqual(len(sent), 1)

    def test_watcher_fires_for_instant_job_first_seen_done(self):
        drive_settings.save_settings(
            {"notify_webhook": "https://example.com/hook"})
        with video_server.JOBS_LOCK:
            video_server.JOBS["fast"] = {
                "id": "fast", "status": "done", "url": "https://x/v",
                "created_at": "2999-01-01 00:00:00"}
            video_server.JOBS["old"] = {
                "id": "old", "status": "done", "url": "https://x/old",
                "created_at": "2000-01-01 00:00:00"}
        sent = []
        with patch.object(video_server, "_post_webhook",
                          lambda url, payload: sent.append(payload)):
            video_server._check_job_notifications(
                {}, since="2026-01-01 00:00:00")
        self.assertEqual([p["job_id"] for p in sent], ["fast"])

    def test_watcher_silent_without_webhook(self):
        with video_server.JOBS_LOCK:
            video_server.JOBS["j1"] = {
                "id": "j1", "status": "error", "url": "https://x/v"}
        sent = []
        with patch.object(video_server, "_post_webhook",
                          lambda url, payload: sent.append(payload)):
            video_server._check_job_notifications({"j1": "running"})
        self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
