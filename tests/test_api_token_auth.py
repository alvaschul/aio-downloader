import os
import unittest
from unittest import mock

import test_parallel_queue as harness
import video_server


class ApiTokenAuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = video_server.app.test_client()

    def test_no_token_env_leaves_api_open(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AIO_API_TOKEN", None)
            resp = self.client.get("/api/jobs")
        self.assertEqual(resp.status_code, 200)

    def test_missing_token_rejected(self):
        with mock.patch.dict(os.environ, {"AIO_API_TOKEN": "test-token-123"}):
            resp = self.client.get("/api/jobs")
        self.assertEqual(resp.status_code, 401)

    def test_wrong_token_rejected(self):
        with mock.patch.dict(os.environ, {"AIO_API_TOKEN": "test-token-123"}):
            resp = self.client.get(
                "/api/jobs", headers={"X-AIO-Token": "wrong-token"})
        self.assertEqual(resp.status_code, 401)

    def test_correct_token_accepted(self):
        with mock.patch.dict(os.environ, {"AIO_API_TOKEN": "test-token-123"}):
            resp = self.client.get(
                "/api/jobs", headers={"X-AIO-Token": "test-token-123"})
        self.assertEqual(resp.status_code, 200)

    def test_non_api_route_not_token_gated(self):
        with mock.patch.dict(os.environ, {"AIO_API_TOKEN": "test-token-123"}):
            resp = self.client.get("/manifest.webmanifest")
        self.assertEqual(resp.status_code, 200)


if __name__ == "__main__":
    unittest.main()
