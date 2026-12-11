"""YouTube playlist picker tests: listing + selected-entries download."""
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import test_parallel_queue as harness  # noqa: F401
from test_parallel_queue import _STATE, job_status, wait_for

import download_ledger as ledger
import video_server

PLAYLIST_URL = "https://www.youtube.com/playlist?list=PLtest123"


class PlaylistPickerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = video_server.app.test_client()

    def setUp(self):
        os.environ["AIO_DOWNLOADER_DIR"] = _STATE
        os.environ["AIO_LEDGER_PATH"] = os.path.join(_STATE, "ledger-test.sqlite3")
        with video_server.JOBS_LOCK:
            video_server.JOBS.clear()
            video_server.save_jobs()
        while not video_server.TASK_QUEUE.empty():
            video_server.TASK_QUEUE.get()
            video_server.TASK_QUEUE.task_done()
        video_server.ensure_workers()
        self.downloaded_urls = []

        def fake_download(url, outdir, fmt, cookies_path=None,
                          progress_cb=None, on_proc=None, on_item=None,
                          playlist_cap=None):
            self.downloaded_urls.append(url)
            video_id = url.rsplit("v=", 1)[-1]
            Path(outdir, f"{video_id}.mp4").write_bytes(b"x" * 16)
            if progress_cb:
                progress_cb(100.0, None, None, 16, 16)
            return True, "Downloaded"

        self._real_dl = video_server.run_yt_dlp_download
        video_server.run_yt_dlp_download = fake_download

    def tearDown(self):
        video_server.run_yt_dlp_download = self._real_dl

    def test_playlist_list_shape_and_in_drive(self):
        ledger.record(source_key="youtube:aaaaaaaaaaa", name="old.mp4",
                      size=1, drive_id="d1")
        info = {"title": "My Playlist", "entries": [
            {"id": "aaaaaaaaaaa", "title": "First", "duration": 61,
             "thumbnails": [{"url": "https://i.ytimg.com/a.jpg",
                             "width": 320}]},
            {"id": "bbbbbbbbbbb", "title": "Second", "duration": 122,
             "thumbnails": []},
            None,
        ]}
        with patch.object(video_server, "_ytdlp_flat_playlist",
                          lambda url, cookies=None: info):
            resp = self.client.post("/api/playlist/list",
                                    json={"url": PLAYLIST_URL})
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data["title"], "My Playlist")
        self.assertEqual(data["total"], 2)
        self.assertTrue(data["entries"][0]["in_drive"])
        self.assertFalse(data["entries"][1]["in_drive"])
        self.assertEqual(data["entries"][0]["duration"], 61)

    def test_playlist_list_rejects_non_playlist(self):
        resp = self.client.post(
            "/api/playlist/list",
            json={"url": "https://www.youtube.com/watch?v=aaaaaaaaaaa"})
        self.assertEqual(resp.status_code, 400)

    def test_selected_entries_download_and_skip(self):
        ledger.record(source_key="youtube:aaaaaaaaaaa", name="old.mp4",
                      size=1, drive_id="d1")
        selection = {"entries": [
            {"id": "aaaaaaaaaaa", "title": "First"},
            {"id": "bbbbbbbbbbb", "title": "Second"},
        ]}
        resp = self.client.post("/api/download", data={
            "url": PLAYLIST_URL, "selection": json.dumps(selection)})
        self.assertEqual(resp.status_code, 200)
        job_id = resp.get_json()["job_id"]
        self.assertTrue(wait_for(lambda: job_status(job_id) == "done",
                                 timeout=10))
        # Only the not-in-Drive entry actually downloaded.
        self.assertEqual(self.downloaded_urls,
                         ["https://www.youtube.com/watch?v=bbbbbbbbbbb"])
        with video_server.JOBS_LOCK:
            job = dict(video_server.JOBS[job_id])
        self.assertEqual(job["skipped_count"], 1)
        self.assertIn("1 skipped — already in Drive", job["message"])
        self.assertEqual(
            list(job["file_sources"].values()), ["youtube:bbbbbbbbbbb"])

    def test_entries_selection_rejected_for_other_sites(self):
        resp = self.client.post("/api/download", data={
            "url": "https://example.com/video",
            "selection": json.dumps(
                {"entries": [{"id": "aaaaaaaaaaa", "title": "x"}]})})
        self.assertEqual(resp.status_code, 400)


if __name__ == "__main__":
    unittest.main()
