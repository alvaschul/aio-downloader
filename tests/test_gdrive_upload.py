import tempfile
import unittest
from pathlib import Path

from gdrive_upload import iter_completed_media, upload_completed_files


class DrivePostDownloadTests(unittest.TestCase):
    def test_completed_media_filters_partial_empty_and_non_media_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            complete = root / "clip.mp4"
            complete.write_bytes(b"video")
            (root / "clip.mp4.part").write_bytes(b"partial")
            (root / "empty.jpg").touch()
            (root / "notes.txt").write_text("ignore")

            self.assertEqual(list(iter_completed_media(root.iterdir())), [complete.resolve()])

    def test_upload_hook_deduplicates_and_retains_local_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "photo.jpg"
            target.write_bytes(b"image")
            calls = []

            def fake_upload(path):
                calls.append(path)
                return True, {"id": "drive-id", "name": "photo.jpg", "webViewLink": "link"}

            uploaded, errors = upload_completed_files(
                [target, target, target.with_name("photo.jpg")], uploader=fake_upload
            )

            self.assertEqual(errors, [])
            self.assertEqual(calls, [str(target.resolve())])
            self.assertEqual(uploaded[0]["id"], "drive-id")
            self.assertTrue(target.exists())


if __name__ == "__main__":
    unittest.main()
