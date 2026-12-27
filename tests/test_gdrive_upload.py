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


class FakeRequest:
    def __init__(self, result):
        self._result = result

    def execute(self):
        return self._result


class FakeFiles:
    def __init__(self):
        self.folders = []
        self.files = []
        self._seq = 0

    def _id(self, prefix):
        self._seq += 1
        return f"{prefix}-{self._seq}"

    def list(self, q=None, fields=None, pageSize=None):
        name = q.split("name = '", 1)[1].split("'", 1)[0]
        parent = q.split(" and '", 1)[1].split("' in parents", 1)[0] if "' in parents" in q else None
        pool = self.folders if "application/vnd.google-apps.folder" in q else self.files
        matches = [dict(item) for item in pool if item["name"] == name
                   and (parent is None or parent in (item.get("parents") or []))]
        return FakeRequest({"files": matches})

    def create(self, body=None, media_body=None, fields=None):
        body = body or {}
        if body.get("mimeType") == "application/vnd.google-apps.folder":
            record = {"id": self._id("folder"), "name": body["name"],
                      "parents": body.get("parents") or []}
            self.folders.append(record)
            return FakeRequest(dict(record))
        record = {"id": self._id("file"), "name": body["name"],
                  "size": str(media_body.size()),
                  "parents": body.get("parents") or [],
                  "webViewLink": f"https://drive.fake/{body['name']}"}
        self.files.append(record)
        return FakeRequest(dict(record))


class FakeService:
    def __init__(self):
        self._files = FakeFiles()

    def files(self):
        return self._files


class DriveSubfolderTests(unittest.TestCase):
    def setUp(self):
        import gdrive_upload
        gdrive_upload._folder_id_cache.clear()
        self.mod = gdrive_upload
        self.service = FakeService()
        self.root = "root-folder"

    def _photo(self, root, folder, size):
        path = root / folder / "01.jpg"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"x" * size)
        return path

    def test_nested_photos_mirror_subfolders_and_skip_flat_collision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flat = root / "01.jpg"
            flat.write_bytes(b"y" * 348110)
            self.mod.upload_file(self.service, str(flat), self.root)
            first = self._photo(root, "aliyaacantikk_2135378319327875181", 78787)
            second = self._photo(root, "joseandrade87717_7714212528582167815", 5000)
            uploaded, errors = upload_completed_files(
                [first, second], base_dir=root,
                uploader=lambda p, rel: (True, self.mod.upload_file(
                    self.service, p, self.root, relative_path=rel)))
            self.assertEqual(errors, [])
            self.assertEqual([u["relative_path"] for u in uploaded], [
                "aliyaacantikk_2135378319327875181/01.jpg",
                "joseandrade87717_7714212528582167815/01.jpg"])
            folders = {f["name"]: f for f in self.service._files.folders}
            self.assertEqual(set(folders), {
                "aliyaacantikk_2135378319327875181",
                "joseandrade87717_7714212528582167815"})
            for folder in folders.values():
                self.assertEqual(folder["parents"], [self.root])
            nested = [f for f in self.service._files.files if f["size"] != "348110"]
            self.assertEqual({f["parents"][0] for f in nested},
                             {f["id"] for f in folders.values()})

    def test_same_subfolder_same_size_skips_and_different_size_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            photo = self._photo(root, "author_123", 100)
            rel = Path("author_123/01.jpg")
            first = self.mod.upload_file(self.service, str(photo), self.root, relative_path=rel)
            again = self.mod.upload_file(self.service, str(photo), self.root, relative_path=rel)
            self.assertEqual(again["id"], first["id"])
            self.assertEqual(len(self.service._files.files), 1)
            photo.write_bytes(b"z" * 101)
            with self.assertRaises(ValueError) as ctx:
                self.mod.upload_file(self.service, str(photo), self.root, relative_path=rel)
            self.assertIn("author_123/01.jpg", str(ctx.exception))
