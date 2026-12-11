"""API tests for the cinestreamxzsh share picker.

Covers /api/share/list and selection-carrying /api/download jobs
(stored on the job, passed to the extractor, preserved on retry).
The share API and the extractor download are faked; no network.
"""
import json
import os
import unittest
from unittest.mock import patch

import test_parallel_queue as harness  # noqa: F401  (sets env, imports server)
from test_parallel_queue import _STATE, wait_for

import video_server
from extractors.sites import cinestreamxzsh as cs
from extractors.sites.cinestreamxzsh import CinestreamxzshExtractor

SHARE_URL = "https://www.cinestreamxzsh.com/?linkId=2125624156862181377"
SELECTION = {
    "dirs": [{"id": "dir-00001", "name": "1280"}],
    "files": [{"id": "f3", "parent_dir_id": "dir-00002", "folder": "1279"}],
}


def _listing(files):
    return json.dumps({"user": {"id": "uid-1"}, "files": files})


class SharePickerApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = video_server.app.test_client()

    def setUp(self):
        os.environ["AIO_DOWNLOADER_DIR"] = _STATE
        with video_server.JOBS_LOCK:
            video_server.JOBS.clear()
            video_server.save_jobs()
        while not video_server.TASK_QUEUE.empty():
            video_server.TASK_QUEUE.get()
            video_server.TASK_QUEUE.task_done()
        video_server.ensure_workers()
        self.download_calls = []

        def fake_download(extractor, url, outdir, fmt="best",
                          cookies_path=None, **kwargs):
            self.download_calls.append((url, kwargs.get("selection")))
            return True, "downloaded selected"

        self._download_patch = patch.object(
            CinestreamxzshExtractor, "download", fake_download)
        self._download_patch.start()

    def tearDown(self):
        self._download_patch.stop()

    def test_share_list_returns_picker_entries(self):
        files = [
            {"id": "dir-00001", "file_meta": {
                "type": "DIRECTORY", "display_name": "1280", "size": 0}},
            {"id": "f1", "file_meta": {
                "type": "FILE", "display_name": "a.mp4", "size": 10,
                "extension": "mp4", "duration": 61,
                "thumbnail": "https://www.pbqcken.com/thumbnails/x.jpg"}},
        ]
        with patch.object(cs, "_api_post",
                          lambda path, payload, timeout=30: _listing(files)):
            resp = self.client.post("/api/share/list",
                                    json={"url": SHARE_URL})
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["is_root"])
        self.assertEqual(data["direct_folder_count"], 1)
        self.assertEqual(data["entries"][0]["type"], "dir")
        self.assertIsNone(data["entries"][0]["size"])
        self.assertEqual(data["entries"][1]["size"], 10)
        self.assertEqual(data["entries"][1]["thumbnail"],
                         "https://www.pbqcken.com/thumbnails/x.jpg")
        self.assertEqual(data["entries"][1]["duration"], 61)
        self.assertIsNone(data["entries"][0]["thumbnail"])

    def test_share_list_rejects_other_sites_and_missing_url(self):
        resp = self.client.post(
            "/api/share/list",
            json={"url": "https://www.youtube.com/watch?v=abc"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("cinestreamxzsh", resp.get_json()["error"])
        resp = self.client.post("/api/share/list", json={})
        self.assertEqual(resp.status_code, 400)

    def test_download_with_selection_stores_and_passes_it(self):
        resp = self.client.post("/api/download", data={
            "url": SHARE_URL,
            "selection": json.dumps(SELECTION),
        })
        self.assertEqual(resp.status_code, 200)
        job_id = resp.get_json()["job_id"]
        self.assertTrue(wait_for(
            lambda: (video_server.JOBS.get(job_id) or {}).get("status")
            == "done"))
        with video_server.JOBS_LOCK:
            job = dict(video_server.JOBS[job_id])
        self.assertEqual(job["selection"], SELECTION)
        self.assertEqual(self.download_calls, [(SHARE_URL, SELECTION)])

        # Retry re-runs the same selection, not the whole share.
        resp = self.client.post(f"/api/retry/{job_id}")
        self.assertEqual(resp.status_code, 200)
        new_id = resp.get_json()["new_job_id"]
        self.assertTrue(wait_for(
            lambda: (video_server.JOBS.get(new_id) or {}).get("status")
            == "done"))
        self.assertEqual(self.download_calls[-1], (SHARE_URL, SELECTION))

    def test_download_selection_validation(self):
        # Malformed JSON selection.
        resp = self.client.post("/api/download", data={
            "url": SHARE_URL, "selection": "{nope"})
        self.assertEqual(resp.status_code, 400)
        # Invalid id inside an otherwise well-formed selection.
        resp = self.client.post("/api/download", data={
            "url": SHARE_URL,
            "selection": json.dumps({"dirs": [{"id": "bad id!"}]}),
        })
        self.assertEqual(resp.status_code, 400)
        # Selection on a non-cinestreamxzsh link is refused, not ignored.
        resp = self.client.post("/api/download", data={
            "url": "https://www.youtube.com/watch?v=abc",
            "selection": json.dumps(SELECTION),
        })
        self.assertEqual(resp.status_code, 400)
        self.assertIn("cinestreamxzsh", resp.get_json()["error"])


if __name__ == "__main__":
    unittest.main()
