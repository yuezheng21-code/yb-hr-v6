"""Text answers are gzipped; stored files (PDF, pictures, video) are sent as they are: they are compressed already, and
gzipping a large one would hold up every other request for as long as it takes."""
import gzip
import os
import unittest

from fastapi import FastAPI, Response
from fastapi.testclient import TestClient

from backend.middleware.text_gzip import TextGZipMiddleware, compressible


class TextGzipTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        self.pdf = b"%PDF-1.4\n" + os.urandom(6000)

        @app.get("/rows")
        def rows():
            return {"rows": [{"name": "Lagerhelfer", "site": "W1"}] * 300}

        @app.get("/file")
        def stored_file():
            return Response(content=self.pdf, media_type="application/pdf")

        @app.get("/small")
        def small():
            return {"ok": True}

        @app.get("/svg")
        def svg():
            return Response(content="<svg>" + "<g/>" * 800 + "</svg>", media_type="image/svg+xml")

        app.add_middleware(TextGZipMiddleware, minimum_size=1000)
        self.client = TestClient(app)

    def get(self, path, accept="gzip"):
        with self.client.stream("GET", path, headers={"Accept-Encoding": accept}) as response:
            return response, b"".join(response.iter_raw())

    def test_text_is_compressed(self):
        for path in ("/rows", "/svg"):
            response, raw = self.get(path)
            self.assertEqual(response.headers.get("content-encoding"), "gzip", path)
            self.assertLess(len(raw), 1000, path)
            self.assertGreater(len(gzip.decompress(raw)), 3000, path)

    def test_a_stored_file_is_sent_as_it_is_and_the_mark_never_reaches_the_browser(self):
        response, raw = self.get("/file")
        self.assertNotIn("content-encoding", response.headers)
        self.assertEqual(raw, self.pdf)
        self.assertEqual(int(response.headers["content-length"]), len(self.pdf))

    def test_small_answers_and_clients_without_gzip_are_left_alone(self):
        response, raw = self.get("/small")
        self.assertNotIn("content-encoding", response.headers)
        response, raw = self.get("/rows", accept="identity")
        self.assertNotIn("content-encoding", response.headers)
        self.assertIn(b"Lagerhelfer", raw)

    def test_what_counts_as_text(self):
        for kind in ("text/html; charset=utf-8", "application/json", "text/javascript", "application/javascript", "text/css",
                     "text/csv", "image/svg+xml", "application/manifest+json", "Application/JSON"):
            self.assertTrue(compressible(kind), kind)
        for kind in ("application/pdf", "image/png", "image/jpeg", "video/mp4", "application/zip", "font/woff2",
                     "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "application/octet-stream", ""):
            self.assertFalse(compressible(kind), kind)


if __name__ == "__main__":
    unittest.main()
