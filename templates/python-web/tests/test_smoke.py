import json
import unittest

from app.server import route


class SmokeTest(unittest.TestCase):
    def test_home_page(self):
        status, ctype, text = route("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("<html", text)

    def test_health(self):
        status, _, text = route("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(text), {"ok": True})

    def test_unknown_path(self):
        self.assertEqual(route("GET", "/nope")[0], 404)


if __name__ == "__main__":
    unittest.main()
