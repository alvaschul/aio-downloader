"""PWA tests: manifest + share target, service worker, icons."""
import json
import unittest

import test_parallel_queue as harness  # noqa: F401  (sets env, imports server)
import video_server


class PwaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = video_server.app.test_client()

    def test_manifest_is_installable_with_share_target(self):
        resp = self.client.get("/manifest.webmanifest")
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.get_data(as_text=True))
        self.assertEqual(data["name"], "AIO Downloader")
        self.assertEqual(data["display"], "standalone")
        sizes = {icon["sizes"] for icon in data["icons"]}
        self.assertIn("192x192", sizes)
        self.assertIn("512x512", sizes)
        share = data["share_target"]
        self.assertEqual(share["action"], "/")
        self.assertEqual(share["method"], "GET")
        self.assertEqual(set(share["params"]), {"title", "text", "url"})

    def test_service_worker_served_from_root_scope(self):
        resp = self.client.get("/sw.js")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers.get("Service-Worker-Allowed"), "/")
        body = resp.get_data(as_text=True)
        self.assertIn("showNotification", body)
        self.assertIn("notificationclick", body)

    def test_icons_are_pngs(self):
        for path in ("/icon-192.png", "/icon-512.png",
                     "/apple-touch-icon.png"):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 200, path)
            self.assertTrue(resp.get_data().startswith(b"\x89PNG"), path)


if __name__ == "__main__":
    unittest.main()
