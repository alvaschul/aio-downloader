import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from extractors.registry import ExtractorRegistry
from extractors.sites import cinestreamxzsh as cs
from extractors.sites.cinestreamxzsh import (
    CinestreamxzshExtractor,
    decrypt_download_url,
    download_share,
    parse_link,
)

SHARE_URL = "https://www.cinestreamxzsh.com/?linkid=1859529444729966593"

# Real download_file_url response captured from the live API
# (uid 1829035639102922754, file 12fe08e1-...) and its plaintext.
SAMPLE_CIPHERTEXT = (
    "lMe8f6PMojm1GlySOQZlUJd3YwC7Bw2wV46it9nXDrEOF7FgCN7k5AnM0gFM9V1iwjMfgM"
    "BUNT42GmS6QYr4O8dfn0R3MvOtC6+XkX3QOMREeeKf1EiRZzHDIOFWIm8P"
)
SAMPLE_URL = (
    "https://www.pbqcken.com/xbox/1829035639102922754/"
    "4d7e3fc5-b9e7-4d41-97ae-6f294c38b6cd.mp4"
)


class _FakeResponse:
    """Minimal stand-in for an urlopen response (chunked reads)."""

    def __init__(self, payload: bytes, chunk: int = 4):
        self._payload = payload
        self._chunk = chunk
        self._pos = 0
        self.headers = {"Content-Length": str(len(payload))}

    def read(self, _n=-1):
        if self._pos >= len(self._payload):
            return b""
        end = min(self._pos + self._chunk, len(self._payload))
        piece = self._payload[self._pos:end]
        self._pos = end
        return piece

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _listing(files, uid="1829035639102922754"):
    return json.dumps({"user": {"id": uid}, "files": files})


def _file(fid, name, size):
    return {"id": fid, "file_meta": {
        "type": "FILE", "display_name": name, "size": size,
        "extension": name.rsplit(".", 1)[-1],
    }}


def _dir(did, name):
    # Directory ids must exceed 8 chars or the extractor (like the
    # site) treats the listing as the share root.
    return {"id": did, "file_meta": {"type": "DIRECTORY",
                                     "display_name": name, "size": 0}}


class CinestreamxzshDetectionTests(unittest.TestCase):
    def test_supported_shapes(self):
        ex = CinestreamxzshExtractor()
        self.assertTrue(ex.can_extract(SHARE_URL))
        self.assertTrue(ex.can_extract(
            "https://www.cinestreamxzsh.com/h5?linkid=123&dir_id=abcdef123456"))
        self.assertTrue(ex.can_extract(
            "https://cinestreamxzsh.com/?link_id=123"))
        self.assertTrue(ex.can_extract(
            "https://www.cinestreamxzsh.com/#/play?linkid=123&file_id=abc"))
        self.assertTrue(ex.can_extract(
            "https://www.cinestreamxzsh.com/#1859529444729966593"))

    def test_rejected_shapes(self):
        ex = CinestreamxzshExtractor()
        self.assertFalse(ex.can_extract("https://www.cinestreamxzsh.com/"))
        self.assertFalse(ex.can_extract("https://www.cinestreamxzsh.com/h5"))
        self.assertFalse(ex.can_extract(
            "https://notcinestreamxzsh.com/?linkid=123"))
        self.assertFalse(ex.can_extract(
            "https://cinestreamxzsh.com.evil.com/?linkid=123"))

    def test_registry_routes_share_link(self):
        extractor = ExtractorRegistry.find_extractor(SHARE_URL)
        self.assertIsNotNone(extractor)
        self.assertEqual(extractor.info.name, "cinestreamxzsh")

    def test_parse_link(self):
        link = parse_link(
            "https://www.cinestreamxzsh.com/h5?linkId=99&dir_id=abcdef123456"
            "&file_id=file-1")
        self.assertEqual(link, {"link_id": "99",
                                "dir_id": "abcdef123456",
                                "file_id": "file-1"})


class CinestreamxzshDecryptTests(unittest.TestCase):
    def test_live_sample(self):
        self.assertEqual(decrypt_download_url(SAMPLE_CIPHERTEXT), SAMPLE_URL)

    def test_json_envelope(self):
        body = json.dumps({"data": SAMPLE_CIPHERTEXT})
        self.assertEqual(decrypt_download_url(body), SAMPLE_URL)

    def test_garbage_rejected(self):
        with self.assertRaises(Exception):
            decrypt_download_url("aGVsbG8=")  # "hello", not AES blocks


class CinestreamxzshDownloadTests(unittest.TestCase):
    def setUp(self):
        self.outdir = tempfile.mkdtemp(prefix="cinestreamxzsh-test-")

    def tearDown(self):
        shutil.rmtree(self.outdir, ignore_errors=True)

    def _run(self, files, payloads, url=SHARE_URL, progress_cb=None,
             folder_files=None, playlist_cap=None):
        """payloads: bytes served by the fake CDN, in call order.

        ``files`` is the root listing; ``folder_files`` maps a
        directory id to its listing (default: empty folder).
        """
        calls = []
        folder_files = folder_files or {}

        def fake_api(path, payload, timeout=30):
            calls.append((path, payload))
            if path == "/v1/h5_open_data":
                dir_id = payload.get("dir_id") or ""
                return _listing(folder_files.get(dir_id, files)
                                if dir_id else files)
            if path == "/v1/h5/download_file_url":
                return SAMPLE_CIPHERTEXT
            raise AssertionError(path)

        def fake_open(request, timeout=30):
            # Every resolved URL is SAMPLE_URL in these tests; serve
            # payloads in call order.
            return _FakeResponse(payloads.pop(0))

        with patch.object(cs, "_api_post", fake_api), \
                patch.object(cs, "urlopen", fake_open):
            result = download_share(url, self.outdir, progress_cb,
                                    playlist_cap=playlist_cap)
        return result, calls

    def test_downloads_all_files_recursing_into_folders(self):
        files = [
            _file("f1", "clip one.mp4", 8),
            {"id": "dir-00001", "file_meta": {"type": "DIRECTORY",
                                          "display_name": "Folder"}},
        ]
        progress = []
        (ok, msg), calls = self._run(
            files, [b"12345678", b"abcd"],
            folder_files={"dir-00001": [_file("f2", "clip-two.mp4", 4)]},
            progress_cb=lambda *a: progress.append(a))
        self.assertTrue(ok, msg)
        self.assertIn("2 files", msg)
        with open(os.path.join(self.outdir, "clip one.mp4"), "rb") as fh:
            self.assertEqual(fh.read(), b"12345678")
        with open(os.path.join(self.outdir, "clip-two.mp4"), "rb") as fh:
            self.assertEqual(fh.read(), b"abcd")
        # Listing first (link_id threaded), then one resolve per file
        # with the owner uid from the listing.
        self.assertEqual(calls[0][0], "/v1/h5_open_data")
        self.assertEqual(calls[0][1]["link_id"], "1859529444729966593")
        resolves = [c for c in calls if c[0] == "/v1/h5/download_file_url"]
        self.assertEqual([c[1]["file_id"] for c in resolves], ["f1", "f2"])
        self.assertTrue(all(c[1]["uid"] == "1829035639102922754"
                            for c in resolves))
        # Final progress: 100%, downloaded == total == 12.
        self.assertEqual(progress[-1][0], 100.0)
        self.assertEqual(progress[-1][3], 12)
        self.assertEqual(progress[-1][4], 12)

    def test_file_id_selects_single_file(self):
        files = [_file("f1", "a.mp4", 4), _file("f2", "b.mp4", 4)]
        (ok, msg), _calls = self._run(
            files, [b"wxyz"], url=SHARE_URL + "&file_id=f2")
        self.assertTrue(ok, msg)
        self.assertEqual(sorted(os.listdir(self.outdir)), ["b.mp4"])

    def test_empty_share_is_truthful_error(self):
        files = [{"id": "dir-00001", "file_meta": {"type": "DIRECTORY",
                                               "display_name": "Folder"}}]
        (ok, msg), _calls = self._run(files, [])
        self.assertFalse(ok)
        self.assertIn("no downloadable files", msg)

    def test_missing_linkid(self):
        ok, msg = download_share("https://www.cinestreamxzsh.com/",
                                 self.outdir)
        self.assertFalse(ok)
        self.assertIn("linkid", msg)

    def test_cancel_removes_partial(self):
        files = [_file("f1", "a.mp4", 64)]

        def cancelling_cb(*_args):
            raise InterruptedError("cancelled")

        (ok, msg), _calls = self._run(files, [b"x" * 64],
                                      progress_cb=cancelling_cb)
        self.assertFalse(ok)
        self.assertEqual(msg, "cancelled")
        self.assertEqual(os.listdir(self.outdir), [])

    def test_folders_only_root_recurses(self):
        # Alva's real share shape (linkId 2125624156862181377): the
        # root listing is ONLY folders, files nested inside.  This
        # used to fail with "share contains no downloadable files".
        files = [_dir("dir-00001", "1280"), _dir("dir-00002", "1279")]
        (ok, msg), calls = self._run(
            files, [b"aaaa", b"bbbb", b"cccc"],
            url="https://www.cinestreamxzsh.com/?linkId=2125624156862181377",
            folder_files={
                "dir-00001": [_file("f1", "a.mp4", 4),
                              _file("f2", "b.mp4", 4)],
                "dir-00002": [_file("f3", "c.mp4", 4)],
            })
        self.assertTrue(ok, msg)
        self.assertIn("3 files", msg)
        self.assertEqual(sorted(os.listdir(self.outdir)),
                         ["a.mp4", "b.mp4", "c.mp4"])
        # linkId (capital I) parsed and threaded to the API.
        self.assertEqual(calls[0][1]["link_id"], "2125624156862181377")

    def test_playlist_cap_stops_folder_walk_early(self):
        files = [_dir("dir-00001", "1280"), _dir("dir-00002", "1279")]
        (ok, msg), calls = self._run(
            files, [b"aaaa", b"bbbb"], playlist_cap=2,
            folder_files={
                "dir-00001": [_file("f1", "a.mp4", 4),
                              _file("f2", "b.mp4", 4),
                              _file("f3", "c.mp4", 4)],
                "dir-00002": [_file("f4", "d.mp4", 4)],
            })
        self.assertTrue(ok, msg)
        self.assertIn("playlist cap 2 reached", msg)
        self.assertEqual(sorted(os.listdir(self.outdir)),
                         ["a.mp4", "b.mp4"])
        listed = [c[1].get("dir_id") for c in calls
                  if c[0] == "/v1/h5_open_data"]
        self.assertNotIn("dir-00002", listed)

    def test_catalog_sized_share_refused_without_cap(self):
        files = [_dir("dir-00001", "1280")]
        with patch.object(cs, "_NO_CAP_MAX_FILES", 3):
            (ok, msg), calls = self._run(
                files, [],
                folder_files={"dir-00001": [
                    _file(f"f{i}", f"{i}.mp4", 4) for i in range(5)]})
        self.assertFalse(ok)
        self.assertIn("Playlist cap", msg)
        self.assertEqual(os.listdir(self.outdir), [])
        resolves = [c for c in calls
                    if c[0] == "/v1/h5/download_file_url"]
        self.assertEqual(resolves, [])

    def test_same_name_in_two_folders_does_not_overwrite(self):
        files = [_dir("dir-00001", "1280"), _dir("dir-00002", "1279")]
        (ok, msg), _calls = self._run(
            files, [b"aaaa", b"bbbb"],
            folder_files={
                "dir-00001": [_file("f1", "same.mp4", 4)],
                "dir-00002": [_file("f2", "same.mp4", 4)],
            })
        self.assertTrue(ok, msg)
        self.assertEqual(sorted(os.listdir(self.outdir)),
                         ["1279 - same.mp4", "same.mp4"])

    def test_extract_info_lists_entries(self):
        files = [
            _dir("dir-00001", "Folder"),
            _file("f1", "a.mp4", 10),
            _file("f2", "b.mp4", 20),
        ]
        folder_files = {"dir-00001": [_file("f3", "c.mp4", 30)]}

        def fake_api(path, payload, timeout=30):
            dir_id = payload.get("dir_id") or ""
            return _listing(folder_files.get(dir_id, files)
                            if dir_id else files)

        with patch.object(cs, "_api_post", fake_api):
            info = CinestreamxzshExtractor().extract_info(SHARE_URL)
        self.assertTrue(info["is_playlist"])
        # Depth-first: the folder's file comes before root files.
        self.assertEqual([e["title"] for e in info["entries"]],
                         ["c.mp4", "a.mp4", "b.mp4"])
        self.assertEqual(info["entries"][0]["folder"], "Folder")
        self.assertEqual(info["entries"][2]["filesize"], 20)


if __name__ == "__main__":
    unittest.main()
