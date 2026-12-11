"""Drive folder picker tests: list/create endpoints (Drive faked)."""
import os
import types
import unittest
from unittest.mock import patch

import test_parallel_queue as harness  # noqa: F401
from test_parallel_queue import _STATE

import video_server


class DriveFolderApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = video_server.app.test_client()

    def setUp(self):
        os.environ["AIO_DOWNLOADER_DIR"] = _STATE
        # Local venvs may lack the google packages (known signature);
        # inject a fake module so the endpoints are testable anywhere.
        self._real_mod = video_server._gdrive_mod
        self._real_avail = video_server.GDRIVE_AVAILABLE
        if video_server._gdrive_mod is None:
            video_server._gdrive_mod = types.SimpleNamespace(
                list_folders=lambda account=None: [],
                create_folder=lambda name, account=None: {"id": "x",
                                                          "name": name})
            video_server.GDRIVE_AVAILABLE = True

    def tearDown(self):
        video_server._gdrive_mod = self._real_mod
        video_server.GDRIVE_AVAILABLE = self._real_avail

    def test_list_folders(self):
        fake = [{"id": "f1", "name": "AIO Downloader"},
                {"id": "f2", "name": "Movies"}]
        with patch.object(video_server._gdrive_mod, "list_folders",
                          lambda account=None: fake):
            resp = self.client.get("/api/drive/folders")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["available"])
        self.assertEqual([f["name"] for f in data["folders"]],
                         ["AIO Downloader", "Movies"])

    def test_list_folders_unavailable_is_truthful(self):
        def boom(account=None):
            raise RuntimeError("No Google Drive account on this machine")
        with patch.object(video_server._gdrive_mod, "list_folders", boom):
            resp = self.client.get("/api/drive/folders")
        data = resp.get_json()
        self.assertFalse(data["available"])
        self.assertEqual(data["folders"], [])
        self.assertIn("No Google Drive account", data["error"])

    def test_create_folder(self):
        with patch.object(video_server._gdrive_mod, "create_folder",
                          lambda name, account=None: {"id": "f9",
                                                      "name": name}):
            resp = self.client.post("/api/drive/folders",
                                    json={"name": "New Stuff"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["folder"],
                         {"id": "f9", "name": "New Stuff"})
        resp = self.client.post("/api/drive/folders", json={"name": "  "})
        self.assertEqual(resp.status_code, 400)


if __name__ == "__main__":
    unittest.main()
