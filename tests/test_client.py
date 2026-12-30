#!/usr/bin/env python3
"""Unit tests for the PDF Craft Calibre plugin REST client and ZIP packaging."""

import io
import json
from pathlib import Path
import sys
import unittest
from urllib.error import HTTPError
import zipfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "plugin"))

import client  # noqa: E402


class FakeResponse:
    def __init__(self, body, content_type="application/json"):
        self._body = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.headers = {"Content-Type": content_type}

    def read(self, n=-1):
        return self._body if n < 0 else self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FakeOpener:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def open(self, req, timeout=None):
        self.calls.append((req.get_method(), req.full_url, dict(req.header_items()), req.data))
        return self.handler(req)


class TestLaunchPayload(unittest.TestCase):
    def test_pdf_to_epub_ocr_only(self):
        p = client.build_launch_payload("pdf", "epub", target_language=None, refinement="refinement_with_footnotes")
        self.assertEqual(p, {"output_format": "epub", "refinement": "refinement_with_footnotes"})

    def test_pdf_to_epub_bilingual(self):
        p = client.build_launch_payload("pdf", "epub", target_language="ja", rendering_mode="bilingual")
        self.assertEqual(
            p,
            {
                "output_format": "epub",
                "refinement": "disabled",
                "target_language": "ja",
                "rendering_mode": "bilingual",
            },
        )

    def test_pdf_to_pdf_forces_replace_and_requires_lang(self):
        with self.assertRaises(ValueError):
            client.build_launch_payload("pdf", "pdf", target_language=None)
        p = client.build_launch_payload("pdf", "pdf", target_language="ko", rendering_mode="bilingual")
        self.assertEqual(p["rendering_mode"], "replace")
        self.assertEqual(p["target_language"], "ko")

    def test_epub_input_constraints(self):
        with self.assertRaises(ValueError):
            client.build_launch_payload("epub", "pdf", target_language="en")
        with self.assertRaises(ValueError):
            client.build_launch_payload("epub", "epub", target_language=None)
        p = client.build_launch_payload("epub", "epub", target_language="zh-CN", rendering_mode="bilingual")
        self.assertNotIn("refinement", p)
        self.assertEqual(
            p,
            {"output_format": "epub", "target_language": "zh-CN", "rendering_mode": "bilingual"},
        )


class TestClientFlow(unittest.TestCase):
    def test_full_pdf_to_epub_flow_with_retry_and_no_auth_leak(self):
        obs_count = {"n": 0}
        progress_events = []

        def handler(req):
            url = req.full_url
            method = req.get_method()
            if method == "POST" and url.endswith("/transforms"):
                return FakeResponse({"uuid": "11111111-1111-1111-1111-111111111111", "status": "waiting_for_upload"})
            if method == "GET" and url.endswith("/upload-urls"):
                return FakeResponse({"put_url": "https://storage.example.com/upload/1", "headers": {"Content-Type": "application/pdf"}})
            if method == "PUT" and url == "https://storage.example.com/upload/1":
                self.assertNotIn("Authorization", dict(req.header_items()))
                return FakeResponse(b"", content_type="application/octet-stream")
            if method == "POST" and url.endswith("/launch"):
                return FakeResponse({"uuid": "11111111-1111-1111-1111-111111111111", "status": "running"})
            if method == "GET" and url.endswith("/observation"):
                obs_count["n"] += 1
                if obs_count["n"] == 1:
                    raise HTTPError(url, 429, "Too Many Requests", {"Retry-After": "1"}, io.BytesIO(b'{"error":{"code":"RATE_LIMIT","message":"slow down"}}'))
                if obs_count["n"] == 2:
                    return FakeResponse({"status": "running", "progress": {"queued": False, "stage": "converting", "completed_pages": 5, "total_pages": 10}, "preview": {"cursor": ""}})
                return FakeResponse({"status": "succeeded", "preview": {"cursor": ""}, "download_urls": {"get_url": "https://storage.example.com/download/book.epub", "head_url": "https://storage.example.com/head/book.epub"}})
            if method == "GET" and url == "https://storage.example.com/download/book.epub":
                self.assertNotIn("Authorization", dict(req.header_items()))
                return FakeResponse(b"PK\x03\x04FAKE_EPUB", content_type="application/epub+zip")
            raise AssertionError(f"Unexpected request: {method} {url}")

        opener = FakeOpener(handler)
        c = client.PDFCraftClient("test-key", opener=opener, sleep_fn=lambda _: None)
        task_id, data = c.convert_bytes(
            b"%PDF-1.7 test",
            input_format="pdf",
            output_format="epub",
            input_filename="scanned-book.pdf",
            target_language="ja",
            rendering_mode="bilingual",
            progress_cb=lambda pct, msg: progress_events.append((pct, msg)),
        )
        self.assertEqual(task_id, "11111111-1111-1111-1111-111111111111")
        self.assertEqual(data, b"PK\x03\x04FAKE_EPUB")
        self.assertTrue(any("5/10 pages" in msg for _, msg in progress_events))

    def test_auth_error_message(self):
        err = client.PDFCraftApiError(401, "Unauthorized", code="UNAUTHENTICATED")
        self.assertIn("pdfcraft.ai", err.user_message())

    def test_plugin_zip_layout(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import build_zip  # noqa: E402

        zip_path = build_zip.build()
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = set(zf.namelist())
        self.assertIn("__init__.py", names)
        self.assertIn("client.py", names)
        self.assertIn("config.py", names)
        self.assertIn("library_import.py", names)
        self.assertIn("ui.py", names)
        self.assertIn("plugin-import-name-pdf_craft.txt", names)
        self.assertIn("images/icon.png", names)
        self.assertEqual(client.USER_AGENT, f"PDFCraft-Calibre-Plugin/{build_zip.read_version()}")


if __name__ == "__main__":
    unittest.main()
