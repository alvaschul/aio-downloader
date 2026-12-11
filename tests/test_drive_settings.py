"""Drive settings tests — FAKE Drive service only.

No real Google credentials are used and no real Drive upload happens:
get_service is replaced with fakes keyed by account name, and all state
(settings.json, account token files) lives in a temp AIO_DOWNLOADER_DIR.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from googleapiclient.errors import HttpError

import drive_settings
import gdrive_upload


class FakeRequest:
    def __init__(self, result=None, error=None):
        self._result = result
        self._error = error

    def execute(self):
        if self._error is not None:
            raise self._error
        return self._result


class FakeFiles:
    """Minimal Drive files() fake: folders by name/id, uploads recorded."""

    def __init__(self, label):
        self.label = label
        self.folders_by_name = {}
        self.folders_by_id = {}
        self.uploads = []
        self._seq = 0

    def _next_id(self, prefix):
        self._seq += 1
        return f"{prefix}-{self.label}-{self._seq}"

    def list(self, q=None, fields=None, pageSize=None):
        # folder lookup by name (find-or-create path)
        if "mimeType = 'application/vnd.google-apps.folder'" in (q or ""):
            name = q.split("name = '", 1)[1].split("'", 1)[0].replace("\\'", "'")
            fid = self.folders_by_name.get(name)
            files = [{"id": fid, "name": name}] if fid else []
            return FakeRequest({"files": files})
        # upload idempotency lookup by file name
        name = q.split("name = '", 1)[1].split("'", 1)[0].replace("\\'", "'")
        matches = [u for u in self.uploads if u["name"] == name]
        return FakeRequest({"files": matches[:1]})

    def get(self, fileId=None, fields=None):
        meta = self.folders_by_id.get(fileId)
        if meta is None:
            resp = Mock(status=404, reason="Not Found")
            return FakeRequest(error=HttpError(resp, b"{}"))
        return FakeRequest(dict(meta))

    def create(self, body=None, media_body=None, fields=None):
        body = body or {}
        if body.get("mimeType") == "application/vnd.google-apps.folder":
            fid = self._next_id("folder")
            self.folders_by_name[body["name"]] = fid
            self.folders_by_id[fid] = {
                "id": fid,
                "name": body["name"],
                "mimeType": "application/vnd.google-apps.folder",
                "trashed": False,
            }
            return FakeRequest({"id": fid, "name": body["name"]})
        size = media_body.size() if media_body is not None else 0
        record = {
            "id": self._next_id("file"),
            "name": body["name"],
            "size": str(size),
            "webViewLink": f"https://drive.fake/{self.label}/{body['name']}",
            "parents": body.get("parents"),
            "service": self.label,
        }
        self.uploads.append(record)
        return FakeRequest(dict(record))


class FakeService:
    def __init__(self, label):
        self.label = label
        self._files = FakeFiles(label)

    def files(self):
        return self._files


class DriveSettingsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name)
        self._old_env = dict(os.environ)
        os.environ["AIO_DOWNLOADER_DIR"] = str(self.state)
        os.environ.pop("GDRIVE_FOLDER_ID", None)
        os.environ.pop("GOOGLE_TOKEN_PATH", None)
        gdrive_upload._folder_id_cache.clear()
        self.services = {}

        def fake_get_service(account=None):
            name = gdrive_upload.resolve_account(account)
            return self.services[name]

        self._real_get_service = gdrive_upload.get_service
        gdrive_upload.get_service = fake_get_service

        self.media = self.state / "clip.mp4"
        self.media.write_bytes(b"video-bytes")

    def tearDown(self):
        gdrive_upload.get_service = self._real_get_service
        os.environ.clear()
        os.environ.update(self._old_env)
        self._tmp.cleanup()

    def add_account_file(self, name, email=None):
        path = drive_settings.account_token_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"token": "fake", "refresh_token": "fake"}))
        if email:
            drive_settings.save_account_email(name, email)
        self.services[name] = FakeService(name)

    # --- account routing -------------------------------------------------

    def test_two_accounts_route_to_active_and_switch(self):
        self.add_account_file("work", "work@example.com")
        self.add_account_file("personal", "me@example.com")
        drive_settings.save_settings({"drive_account": "work", "drive_folder": "Uploads"})

        ok, result = gdrive_upload.upload_to_nagato(str(self.media))
        self.assertTrue(ok, result)
        self.assertEqual(result["service"], "work")
        self.assertEqual(self.services["work"]._files.uploads[0]["name"], "clip.mp4")
        self.assertEqual(self.services["personal"]._files.uploads, [])

        drive_settings.save_settings({"drive_account": "personal"})
        ok, result = gdrive_upload.upload_to_nagato(str(self.media))
        self.assertTrue(ok, result)
        self.assertEqual(result["service"], "personal")
        self.assertEqual(len(self.services["personal"]._files.uploads), 1)

    def test_explicit_account_override_wins(self):
        self.add_account_file("work")
        self.add_account_file("personal")
        drive_settings.save_settings({"drive_account": "work", "drive_folder": "Uploads"})
        ok, result = gdrive_upload.upload_to_nagato(str(self.media), account="personal")
        self.assertTrue(ok, result)
        self.assertEqual(result["service"], "personal")

    def test_single_local_account_is_used_automatically(self):
        # A token that already exists on this machine at the historical
        # path is that machine's "local" account — nothing is bundled.
        legacy = self.state / ".runtime" / "google_token.json"
        legacy.parent.mkdir(parents=True)
        legacy.write_text(json.dumps({"token": "fake", "refresh_token": "fake"}))
        self.services["local"] = FakeService("local")
        drive_settings.save_settings({"drive_folder": "Uploads"})

        self.assertEqual(drive_settings.active_account_name(), "local")
        ok, result = gdrive_upload.upload_to_nagato(str(self.media))
        self.assertTrue(ok, result)
        self.assertEqual(result["service"], "local")

    def test_no_accounts_means_no_active_account(self):
        self.assertEqual(drive_settings.list_accounts(), [])
        self.assertEqual(drive_settings.active_account_name(), "")

    # --- folder resolution ----------------------------------------------

    def test_folder_by_name_is_found_or_created(self):
        self.add_account_file("work")
        drive_settings.save_settings({"drive_account": "work", "drive_folder": "My Uploads"})
        service = self.services["work"]

        folder_id = gdrive_upload.resolve_folder_id(service)
        self.assertEqual(service._files.folders_by_name["My Uploads"], folder_id)
        # second resolve reuses the same folder (no duplicate create)
        self.assertEqual(gdrive_upload.resolve_folder_id(service), folder_id)
        self.assertEqual(len(service._files.folders_by_id), 1)

    def test_folder_by_id_validates(self):
        self.add_account_file("work")
        service = self.services["work"]
        fid = "A" * 28
        service._files.folders_by_id[fid] = {
            "id": fid, "name": "Existing",
            "mimeType": "application/vnd.google-apps.folder", "trashed": False,
        }
        self.assertEqual(gdrive_upload.resolve_folder_id(service, fid), fid)

    def test_folder_by_id_bad_id_is_a_clear_error(self):
        self.add_account_file("work")
        drive_settings.save_settings({"drive_account": "work"})
        service = self.services["work"]
        with self.assertRaises(ValueError) as ctx:
            gdrive_upload.resolve_folder_id(service, "B" * 28)
        self.assertIn("could not be read", str(ctx.exception))

        ok, err = gdrive_upload.upload_to_nagato(str(self.media), folder="B" * 28)
        self.assertFalse(ok)
        self.assertIn("could not be read", err)

    def test_folder_override_beats_settings(self):
        self.add_account_file("work")
        drive_settings.save_settings({"drive_account": "work", "drive_folder": "Settings Folder"})
        ok, _ = gdrive_upload.upload_to_nagato(str(self.media), folder="Override Folder")
        self.assertTrue(ok)
        upload = self.services["work"]._files.uploads[0]
        override_id = self.services["work"]._files.folders_by_name["Override Folder"]
        self.assertEqual(upload["parents"], [override_id])

    # --- legacy behaviour with no settings -------------------------------

    def test_settings_absent_falls_back_to_env_folder_id(self):
        self.assertFalse(drive_settings.settings_path().exists())
        self.assertEqual(drive_settings.load_settings(),
                         {"drive_account": "", "drive_folder": "",
                          "max_parallel": 2, "site_rules": {},
                          "notify_webhook": ""})
        os.environ["GDRIVE_FOLDER_ID"] = "env-folder-id"
        service = FakeService("any")
        # env value is returned untouched, without touching the service
        self.assertEqual(gdrive_upload.resolve_folder_id(service), "env-folder-id")

    def test_no_destination_configured_disables_upload(self):
        self.add_account_file("work")
        drive_settings.save_settings({"drive_account": "work"})
        ok, err = gdrive_upload.upload_to_nagato(str(self.media))
        self.assertFalse(ok)
        self.assertIn("auto-upload disabled", err)

    # --- settings store validation ---------------------------------------

    def test_save_settings_rejects_unknown_account(self):
        with self.assertRaises(ValueError):
            drive_settings.save_settings({"drive_account": "ghost"})

    def test_settings_never_expose_token_material(self):
        self.add_account_file("work", "work@example.com")
        view_accounts = drive_settings.list_accounts()
        self.assertEqual(view_accounts[0]["email"], "work@example.com")
        for entry in view_accounts:
            dumped = json.dumps(entry)
            self.assertNotIn("refresh_token", dumped)
            self.assertNotIn('"fake"', dumped)  # token file contents stay private


if __name__ == "__main__":
    unittest.main()
