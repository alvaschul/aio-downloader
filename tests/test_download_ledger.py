"""Already-downloaded ledger tests.

Covers record/lookup identities (source_key, name+size, backfilled
name-only), backfill from job history, and the cinestreamxzsh
download skip + force behaviour. No network: the share API and CDN
are faked like in test_cinestreamxzsh_extractor.
"""
import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

import download_ledger as ledger
from extractors.sites import cinestreamxzsh as cs
from extractors.sites.cinestreamxzsh import download_share
from test_cinestreamxzsh_extractor import (
    SAMPLE_CIPHERTEXT, SHARE_URL, _FakeResponse, _file, _listing,
)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ledger-test-")
        self._old = os.environ.get("AIO_LEDGER_PATH")
        os.environ["AIO_LEDGER_PATH"] = os.path.join(self.tmp, "ledger.sqlite3")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("AIO_LEDGER_PATH", None)
        else:
            os.environ["AIO_LEDGER_PATH"] = self._old
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_record_and_lookup_by_source_key(self):
        self.assertTrue(ledger.record(
            source_key="cinestreamxzsh:99:f1", extractor="cinestreamxzsh",
            name="a.mp4", size=10, drive_id="d1", drive_link="https://x"))
        row = ledger.lookup(source_key="cinestreamxzsh:99:f1")
        self.assertEqual(row["name"], "a.mp4")
        self.assertEqual(row["drive_id"], "d1")
        self.assertIsNone(ledger.lookup(source_key="cinestreamxzsh:99:zz"))

    def test_lookup_by_name_and_size(self):
        ledger.record(name="b.mp4", size=42, drive_id="d2")
        self.assertEqual(ledger.lookup(name="b.mp4", size=42)["drive_id"], "d2")
        self.assertIsNone(ledger.lookup(name="b.mp4", size=43))

    def test_backfilled_name_only_row_matches(self):
        # Pre-ledger jobs did not record sizes.
        ledger.record(name="old.mp4", size=None, drive_id="d3")
        row = ledger.lookup(name="old.mp4", size=12345)
        self.assertEqual(row["drive_id"], "d3")

    def test_lookup_many_parallel_results(self):
        ledger.record(source_key="youtube:abc", name="v.mp4", size=5)
        ledger.record(name="w.mp4", size=6)
        rows = ledger.lookup_many([
            {"source_key": "youtube:abc", "name": "v.mp4", "size": 5},
            {"name": "w.mp4", "size": 6},
            {"name": "nope.mp4", "size": 1},
        ])
        self.assertEqual([bool(r) for r in rows], [True, True, False])

    def test_forget(self):
        ledger.record(source_key="youtube:abc", name="v.mp4", size=5)
        self.assertEqual(ledger.forget(source_key="youtube:abc"), 1)
        self.assertIsNone(ledger.lookup(source_key="youtube:abc"))

    def test_backfill_from_jobs(self):
        jobs = {
            "j1": {"id": "j1", "status": "done", "extractor": "cinestreamxzsh",
                   "gdrive": {"count": 2, "items": [
                       {"id": "d1", "name": "one.mp4", "size": 11},
                       {"id": "d2", "name": "two.mp4"}]}},
            "j2": {"id": "j2", "status": "error",
                   "gdrive": {"id": "d9", "name": "failed.mp4"}},
            "j3": {"id": "j3", "status": "done", "extractor": "youtube",
                   "gdrive": {"id": "d4", "name": "single.mp4", "size": 7}},
        }
        self.assertEqual(ledger.backfill_from_jobs(jobs), 3)
        self.assertIsNotNone(ledger.lookup(name="one.mp4", size=11))
        self.assertIsNotNone(ledger.lookup(name="two.mp4", size=999))
        self.assertIsNone(ledger.lookup(name="failed.mp4", size=1))
        self.assertIsNotNone(ledger.lookup(name="single.mp4", size=7))
        # Idempotent: a second backfill does not duplicate rows.
        ledger.backfill_from_jobs(jobs)
        self.assertEqual(ledger.count(), 3)


class LedgerSkipDownloadTests(unittest.TestCase):
    def setUp(self):
        self.outdir = tempfile.mkdtemp(prefix="ledger-skip-")
        self.tmp = tempfile.mkdtemp(prefix="ledger-skip-db-")
        self._old = os.environ.get("AIO_LEDGER_PATH")
        os.environ["AIO_LEDGER_PATH"] = os.path.join(self.tmp, "l.sqlite3")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("AIO_LEDGER_PATH", None)
        else:
            os.environ["AIO_LEDGER_PATH"] = self._old
        shutil.rmtree(self.outdir, ignore_errors=True)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, files, payloads, force=False):
        def fake_api(path, payload, timeout=30):
            if path == "/v1/h5_open_data":
                return _listing(files)
            if path == "/v1/h5/download_file_url":
                return SAMPLE_CIPHERTEXT
            raise AssertionError(path)

        def fake_open(request, timeout=30):
            return _FakeResponse(payloads.pop(0))

        report = {}
        with patch.object(cs, "_api_post", fake_api), \
                patch.object(cs, "urlopen", fake_open):
            result = download_share(SHARE_URL, self.outdir, None,
                                    ledger=ledger, force=force,
                                    report=report)
        return result, report

    def test_known_file_skips_new_file_downloads(self):
        link_id = cs.parse_link(SHARE_URL)["link_id"]
        ledger.record(source_key=f"cinestreamxzsh:{link_id}:f1",
                      name="known.mp4", size=4, drive_id="d1")
        files = [_file("f1", "known.mp4", 4), _file("f2", "new.mp4", 4)]
        (ok, msg), report = self._run(files, [b"data"])
        self.assertTrue(ok)
        self.assertIn("1 skipped — already in Drive", msg)
        self.assertEqual([f["name"] for f in report["skipped"]], ["known.mp4"])
        self.assertEqual([f["name"] for f in report["files"]], ["new.mp4"])
        self.assertFalse(os.path.exists(os.path.join(self.outdir, "known.mp4")))
        self.assertTrue(os.path.exists(os.path.join(self.outdir, "new.mp4")))

    def test_all_known_is_success_with_skip_message(self):
        ledger.record(name="known.mp4", size=4, drive_id="d1")
        (ok, msg), report = self._run([_file("f1", "known.mp4", 4)], [])
        self.assertTrue(ok)
        self.assertIn("nothing new to download", msg)
        self.assertEqual(len(report["skipped"]), 1)

    def test_force_redownloads_known_file(self):
        ledger.record(name="known.mp4", size=4, drive_id="d1")
        (ok, msg), report = self._run(
            [_file("f1", "known.mp4", 4)], [b"data"], force=True)
        self.assertTrue(ok)
        self.assertNotIn("skipped", msg)
        self.assertTrue(os.path.exists(os.path.join(self.outdir, "known.mp4")))


if __name__ == "__main__":
    unittest.main()
