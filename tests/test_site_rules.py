import os
import unittest

import test_parallel_queue as harness
from test_parallel_queue import ConcurrencyTracker, _STATE

import drive_settings
import video_server


class SiteRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = video_server.app.test_client()

    def setUp(self):
        os.environ["AIO_DOWNLOADER_DIR"] = _STATE
        tracker = ConcurrencyTracker()
        fake = tracker.make_fake(duration=0.05)
        self._real_dl = video_server.run_yt_dlp_download
        video_server.run_yt_dlp_download = fake
        drive_settings.save_settings({
            "max_parallel": 2,
            "site_rules": {"youtube.com": "720p", "tiktok.com": "best",
                           "youtu.be": "480p"},
        })
        video_server.ensure_workers()

    def tearDown(self):
        video_server.run_yt_dlp_download = self._real_dl
        drive_settings.save_settings({"site_rules": {}})

    def test_suffix_host_match(self):
        value, host = drive_settings.match_site_rule("https://www.youtube.com/watch?v=x")
        self.assertEqual((value, host), ("720p", "youtube.com"))
        value, host = drive_settings.match_site_rule("https://vt.tiktok.com/abc/")
        self.assertEqual((value, host), ("best", "tiktok.com"))
        value, host = drive_settings.match_site_rule("https://notyoutube.com/watch")
        self.assertIsNone(value)

    def test_resolution_order_explicit_beats_rule_beats_default(self):
        fmt, source = video_server.resolve_job_format("https://youtu.be/xyz", None)
        self.assertEqual((fmt, source), ("480p", "site rule: youtu.be"))
        fmt, source = video_server.resolve_job_format("https://youtu.be/xyz", "1080p")
        self.assertEqual((fmt, source), ("1080p", "explicit"))
        fmt, source = video_server.resolve_job_format("https://vimeo.com/123", None)
        self.assertEqual((fmt, source), ("best", "default"))

    def test_job_record_carries_resolved_format_and_label(self):
        jobid = video_server.enqueue_download("https://www.youtube.com/watch?v=abc")
        with video_server.JOBS_LOCK:
            job = dict(video_server.JOBS[jobid])
        self.assertEqual(job["format"], "720p")
        self.assertIsNone(job["format_requested"])
        self.assertEqual(job["format_source"], "site rule: youtube.com")
        self.assertEqual(job["format_label"], "720p (site rule: youtube.com)")

    def test_site_rules_settings_round_trip(self):
        drive_settings.save_settings({"site_rules": {"WWW.YouTube.com": "720p"}})
        loaded = drive_settings.load_settings()
        self.assertEqual(loaded["site_rules"], {"youtube.com": "720p"})
        with self.assertRaises(ValueError):
            drive_settings.save_settings({"site_rules": {"not a host": "720p"}})
        with self.assertRaises(ValueError):
            drive_settings.save_settings({"site_rules": {"ok.com": ""}})

    def test_settings_api_validates_rule_values(self):
        resp = self.client.post("/api/settings",
                                json={"site_rules": {"youtube.com": "720"}})
        self.assertEqual(resp.status_code, 400)
        resp = self.client.post("/api/settings",
                                json={"site_rules": {"youtube.com": "720p"}})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["site_rules"], {"youtube.com": "720p"})
        raw = "bestvideo[height<=480]+bestaudio/best"
        resp = self.client.post("/api/settings",
                                json={"site_rules": {"youtube.com": raw}})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["site_rules"], {"youtube.com": raw})


if __name__ == "__main__":
    unittest.main()
