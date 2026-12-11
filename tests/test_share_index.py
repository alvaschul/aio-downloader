"""Catalog index tests: build/resume/search with a fake share listing."""
import os
import shutil
import tempfile
import unittest

import share_index


def _entry(fid, name, size=10, folder=False):
    return {"id": fid, "type": "dir" if folder else "file", "name": name,
            "size": None if folder else size,
            "thumbnail": None if folder else f"https://cdn/{fid}.jpg",
            "duration": None if folder else 60, "file_count": None}


SHARE = {
    "": [_entry("dir-00001", "1280", folder=True),
         _entry("dir-00002", "1279", folder=True),
         _entry("root1", "root clip.mp4")],
    "dir-00001": [_entry("f1", "Alpha Movie.mp4"),
                  _entry("f2", "beta clip.mp4")],
    "dir-00002": [_entry("f3", "ALPHA returns.mp4"),
                  _entry("dir-00003", "nested", folder=True)],
    "dir-00003": [_entry("f4", "deep alpha.mp4")],
}


class ShareIndexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="share-index-")
        self._old = os.environ.get("AIO_SHARE_INDEX_PATH")
        os.environ["AIO_SHARE_INDEX_PATH"] = os.path.join(self.tmp, "idx.sqlite3")
        self.calls = []

    def tearDown(self):
        if self._old is None:
            os.environ.pop("AIO_SHARE_INDEX_PATH", None)
        else:
            os.environ["AIO_SHARE_INDEX_PATH"] = self._old
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _list(self, dir_id):
        self.calls.append(dir_id)
        return SHARE[dir_id]

    def test_build_indexes_all_folders_and_searches(self):
        result = share_index.build("link1", self._list, delay=0)
        self.assertEqual(result["state"], "ready")
        self.assertEqual(result["folders_total"], 3)
        self.assertEqual(result["folders_done"], 3)
        self.assertEqual(result["files"], 5)
        found = share_index.search("link1", "alpha")
        self.assertEqual(found["total"], 3)
        names = {e["name"] for e in found["entries"]}
        self.assertEqual(names, {"Alpha Movie.mp4", "ALPHA returns.mp4",
                                 "deep alpha.mp4"})
        deep = [e for e in found["entries"] if e["name"] == "deep alpha.mp4"][0]
        self.assertEqual(deep["parent_dir_id"], "dir-00003")
        self.assertEqual(deep["folder"], "nested")

    def test_error_state_and_resume(self):
        state = {"fail": True}

        def flaky(dir_id):
            if dir_id == "dir-00001" and state["fail"]:
                raise RuntimeError("share API dropped")
            return self._list(dir_id)

        result = share_index.build("link1", flaky, delay=0)
        self.assertEqual(result["state"], "error")
        self.assertIn("share API dropped", result["error"])
        self.assertGreater(result["folders_done"], 0)
        state["fail"] = False
        self.calls.clear()
        result = share_index.build("link1", flaky, delay=0)
        self.assertEqual(result["state"], "ready")
        self.assertEqual(result["files"], 5)
        # Resume does not re-list the root or finished folders.
        self.assertNotIn("", self.calls)
        self.assertNotIn("dir-00002", self.calls)

    def test_refresh_rebuilds(self):
        share_index.build("link1", self._list, delay=0)
        self.calls.clear()
        result = share_index.build("link1", self._list, delay=0,
                                   refresh=True)
        self.assertEqual(result["state"], "ready")
        self.assertIn("", self.calls)

    def test_status_none_and_empty_search(self):
        self.assertEqual(share_index.status("nope")["state"], "none")
        self.assertEqual(share_index.search("nope", "x"),
                         {"entries": [], "total": 0})
        self.assertEqual(share_index.search("link1", "  "),
                         {"entries": [], "total": 0})


if __name__ == "__main__":
    unittest.main()
