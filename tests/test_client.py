#!/usr/bin/env python3
"""Unit tests for the PDF Craft Calibre plugin REST client and ZIP packaging."""

import http.client
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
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
        self.assertIn("https://pdfcraft.ai/workspace/api-keys", err.user_message())

    def test_balance_unavailable_is_not_reported_as_insufficient_credits(self):
        err = client.PDFCraftApiError(503, "balance is temporarily unavailable", code="BALANCE_UNAVAILABLE")
        msg = err.user_message()
        self.assertIn("503", msg)
        self.assertNotIn("Insufficient", msg)

    def test_balance_exhausted_error_message(self):
        err = client.PDFCraftApiError(402, "insufficient balance", code="BALANCE_EXHAUSTED")
        msg = err.user_message()
        self.assertIn("Insufficient PDF Craft credits", msg)
        self.assertIn("pdfcraft.ai/recharge/", msg)

    def test_download_access_limited_refuses_partial_file(self):
        download_called = {"n": 0}
        task_uuid = "22222222-2222-2222-2222-222222222222"

        def handler(req):
            url = req.full_url
            method = req.get_method()
            if method == "POST" and url.endswith("/transforms"):
                return FakeResponse({"uuid": task_uuid, "status": "waiting_for_upload"})
            if method == "GET" and url.endswith("/upload-urls"):
                return FakeResponse({"put_url": "https://storage.example.com/upload/2", "headers": {"Content-Type": "application/pdf"}})
            if method == "PUT" and url == "https://storage.example.com/upload/2":
                return FakeResponse(b"", content_type="application/octet-stream")
            if method == "POST" and url.endswith("/launch"):
                return FakeResponse({"uuid": task_uuid, "status": "running"})
            if method == "GET" and url.endswith("/observation"):
                return FakeResponse(
                    {
                        "status": "succeeded",
                        "preview": {"cursor": ""},
                        "download_urls": {
                            "access": "limited",
                            "get_url": "https://storage.example.com/download/clipped.epub",
                            "head_url": "https://storage.example.com/head/clipped.epub",
                        },
                    }
                )
            if method == "GET" and "storage.example.com/download/" in url:
                download_called["n"] += 1
                return FakeResponse(b"CLIPPED", content_type="application/epub+zip")
            raise AssertionError(f"Unexpected request: {method} {url}")

        c = client.PDFCraftClient("test-key", opener=FakeOpener(handler), sleep_fn=lambda _: None)
        with self.assertRaises(client.PDFCraftApiError) as ctx:
            c.convert_bytes(b"%PDF-1.7", input_format="pdf", output_format="epub")

        self.assertEqual(download_called["n"], 0)
        self.assertEqual(ctx.exception.code, "DOWNLOAD_ACCESS_RESTRICTED")
        msg = ctx.exception.user_message()
        self.assertIn(task_uuid, msg)
        self.assertIn(f"https://pdfcraft.ai/task/{task_uuid}", msg)
        self.assertIn("No partial file was imported", msg)

    def test_download_access_blocked_without_get_url_gives_clear_error(self):
        task_uuid = "33333333-3333-3333-3333-333333333333"

        def handler(req):
            url = req.full_url
            method = req.get_method()
            if method == "POST" and url.endswith("/transforms"):
                return FakeResponse({"uuid": task_uuid, "status": "waiting_for_upload"})
            if method == "GET" and url.endswith("/upload-urls"):
                return FakeResponse({"put_url": "https://storage.example.com/upload/3", "headers": {"Content-Type": "application/epub+zip"}})
            if method == "PUT" and url == "https://storage.example.com/upload/3":
                return FakeResponse(b"", content_type="application/octet-stream")
            if method == "POST" and url.endswith("/launch"):
                return FakeResponse({"uuid": task_uuid, "status": "running"})
            if method == "GET" and url.endswith("/observation"):
                return FakeResponse({"status": "succeeded", "preview": {"cursor": ""}})
            if method == "GET" and url.endswith("/download-urls"):
                return FakeResponse({"access": "blocked"})
            raise AssertionError(f"Unexpected request: {method} {url}")

        c = client.PDFCraftClient("test-key", opener=FakeOpener(handler), sleep_fn=lambda _: None)
        with self.assertRaises(client.PDFCraftApiError) as ctx:
            c.convert_bytes(b"PK\x03\x04", input_format="epub", output_format="epub", target_language="en")

        self.assertEqual(ctx.exception.code, "DOWNLOAD_ACCESS_RESTRICTED")
        self.assertIn("access: blocked", ctx.exception.user_message())
        self.assertIn("pdfcraft.ai/recharge/", ctx.exception.user_message())

    def test_download_access_complete_succeeds(self):
        task_uuid = "44444444-4444-4444-4444-444444444444"

        def handler(req):
            url = req.full_url
            method = req.get_method()
            if method == "POST" and url.endswith("/transforms"):
                return FakeResponse({"uuid": task_uuid, "status": "waiting_for_upload"})
            if method == "GET" and url.endswith("/upload-urls"):
                return FakeResponse({"put_url": "https://storage.example.com/upload/4", "headers": {"Content-Type": "application/pdf"}})
            if method == "PUT" and url == "https://storage.example.com/upload/4":
                return FakeResponse(b"", content_type="application/octet-stream")
            if method == "POST" and url.endswith("/launch"):
                return FakeResponse({"uuid": task_uuid, "status": "running"})
            if method == "GET" and url.endswith("/observation"):
                return FakeResponse(
                    {
                        "status": "succeeded",
                        "preview": {"cursor": ""},
                        "download_urls": {
                            "access": "complete",
                            "get_url": "https://storage.example.com/download/full.epub",
                        },
                    }
                )
            if method == "GET" and url == "https://storage.example.com/download/full.epub":
                return FakeResponse(b"PK\x03\x04FULL_EPUB", content_type="application/epub+zip")
            raise AssertionError(f"Unexpected request: {method} {url}")

        c = client.PDFCraftClient("test-key", opener=FakeOpener(handler), sleep_fn=lambda _: None)
        got_id, data = c.convert_bytes(b"%PDF-1.7", input_format="pdf", output_format="epub")
        self.assertEqual(got_id, task_uuid)
        self.assertEqual(data, b"PK\x03\x04FULL_EPUB")

    def test_download_access_blocked_embedded_in_observation_makes_no_extra_call(self):
        task_uuid = "33333333-3333-3333-3333-333333333331"
        dl_url_calls = {"n": 0}

        def handler(req):
            url = req.full_url
            method = req.get_method()
            if method == "POST" and url.endswith("/transforms"):
                return FakeResponse({"uuid": task_uuid, "status": "waiting_for_upload"})
            if method == "GET" and url.endswith("/upload-urls"):
                return FakeResponse({"put_url": "https://storage.example.com/upload/3b", "headers": {"Content-Type": "application/epub+zip"}})
            if method == "PUT" and url == "https://storage.example.com/upload/3b":
                return FakeResponse(b"", content_type="application/octet-stream")
            if method == "POST" and url.endswith("/launch"):
                return FakeResponse({"uuid": task_uuid, "status": "running"})
            if method == "GET" and url.endswith("/observation"):
                return FakeResponse(
                    {
                        "status": "succeeded",
                        "preview": {"cursor": ""},
                        "download_urls": {"access": "blocked"},
                    }
                )
            if method == "GET" and url.endswith("/download-urls"):
                dl_url_calls["n"] += 1
                return FakeResponse({"access": "blocked"})
            raise AssertionError(f"Unexpected request: {method} {url}")

        c = client.PDFCraftClient("test-key", opener=FakeOpener(handler), sleep_fn=lambda _: None)
        with self.assertRaises(client.PDFCraftApiError) as ctx:
            c.convert_bytes(b"PK\x03\x04", input_format="epub", output_format="epub", target_language="en")

        self.assertEqual(dl_url_calls["n"], 0)
        self.assertEqual(ctx.exception.code, "DOWNLOAD_ACCESS_RESTRICTED")
        self.assertIn(f"https://pdfcraft.ai/task/{task_uuid}", ctx.exception.user_message())

    def test_failed_task_fetches_transform_detail_for_balance_exhausted(self):
        task_uuid = "66666666-6666-6666-6666-666666666666"

        def handler(req):
            url = req.full_url
            method = req.get_method()
            if method == "POST" and url.endswith("/transforms"):
                return FakeResponse({"uuid": task_uuid, "status": "waiting_for_upload"})
            if method == "GET" and url.endswith("/upload-urls"):
                return FakeResponse({"put_url": "https://storage.example.com/upload/6", "headers": {"Content-Type": "application/pdf"}})
            if method == "PUT" and url == "https://storage.example.com/upload/6":
                return FakeResponse(b"", content_type="application/octet-stream")
            if method == "POST" and url.endswith("/launch"):
                return FakeResponse({"uuid": task_uuid, "status": "running"})
            if method == "GET" and url.endswith("/observation"):
                # Real backend observation omits resource.error
                return FakeResponse({"status": "failed", "preview": {"cursor": ""}})
            if method == "GET" and url.endswith(f"/transforms/{task_uuid}"):
                return FakeResponse(
                    {
                        "uuid": task_uuid,
                        "status": "failed",
                        "error": {
                            "code": "BALANCE_EXHAUSTED",
                            "message": "insufficient balance to process this transform",
                        },
                    }
                )
            raise AssertionError(f"Unexpected request: {method} {url}")

        c = client.PDFCraftClient("test-key", opener=FakeOpener(handler), sleep_fn=lambda _: None)
        with self.assertRaises(client.PDFCraftApiError) as ctx:
            c.convert_bytes(b"%PDF-1.7", input_format="pdf", output_format="epub")

        self.assertEqual(ctx.exception.status, 402)
        self.assertEqual(ctx.exception.code, "BALANCE_EXHAUSTED")
        self.assertIn("Insufficient PDF Craft credits", ctx.exception.user_message())
        self.assertIn("https://pdfcraft.ai/recharge/", ctx.exception.user_message())

    def test_failed_task_fetches_transform_detail_for_encrypted_pdf(self):
        task_uuid = "77777777-7777-7777-7777-777777777777"

        def handler(req):
            url = req.full_url
            method = req.get_method()
            if method == "POST" and url.endswith("/transforms"):
                return FakeResponse({"uuid": task_uuid, "status": "waiting_for_upload"})
            if method == "GET" and url.endswith("/upload-urls"):
                return FakeResponse({"put_url": "https://storage.example.com/upload/7", "headers": {"Content-Type": "application/pdf"}})
            if method == "PUT" and url == "https://storage.example.com/upload/7":
                return FakeResponse(b"", content_type="application/octet-stream")
            if method == "POST" and url.endswith("/launch"):
                return FakeResponse({"uuid": task_uuid, "status": "running"})
            if method == "GET" and url.endswith("/observation"):
                return FakeResponse({"status": "failed", "preview": {"cursor": ""}})
            if method == "GET" and url.endswith(f"/transforms/{task_uuid}"):
                return FakeResponse(
                    {
                        "uuid": task_uuid,
                        "status": "failed",
                        "error": {"code": "ENCRYPTED_SOURCE_FILE", "message": "encrypted pdf"},
                    }
                )
            raise AssertionError(f"Unexpected request: {method} {url}")

        c = client.PDFCraftClient("test-key", opener=FakeOpener(handler), sleep_fn=lambda _: None)
        with self.assertRaises(client.PDFCraftApiError) as ctx:
            c.convert_bytes(b"%PDF-1.7", input_format="pdf", output_format="epub")

        self.assertEqual(ctx.exception.status, 422)
        self.assertEqual(ctx.exception.code, "ENCRYPTED_SOURCE_FILE")
        self.assertIn("password-protected", ctx.exception.user_message())

    def test_download_retries_on_transient_error_and_refreshes_url(self):
        task_uuid = "88888888-8888-8888-8888-888888888888"
        dl_attempts = {"n": 0}
        refresh_calls = {"n": 0}

        def handler(req):
            url = req.full_url
            method = req.get_method()
            if method == "POST" and url.endswith("/transforms"):
                return FakeResponse({"uuid": task_uuid, "status": "waiting_for_upload"})
            if method == "GET" and url.endswith("/upload-urls"):
                return FakeResponse({"put_url": "https://storage.example.com/upload/8", "headers": {"Content-Type": "application/pdf"}})
            if method == "PUT" and url == "https://storage.example.com/upload/8":
                return FakeResponse(b"", content_type="application/octet-stream")
            if method == "POST" and url.endswith("/launch"):
                return FakeResponse({"uuid": task_uuid, "status": "running"})
            if method == "GET" and url.endswith("/observation"):
                return FakeResponse(
                    {
                        "status": "succeeded",
                        "preview": {"cursor": ""},
                        "download_urls": {
                            "access": "complete",
                            "get_url": "https://storage.example.com/download/old-sig.epub",
                        },
                    }
                )
            if method == "GET" and url == "https://storage.example.com/download/old-sig.epub":
                dl_attempts["n"] += 1
                raise HTTPError(url, 403, "Forbidden", {}, io.BytesIO(b"<Error><Code>AccessDenied</Code></Error>"))
            if method == "GET" and url.endswith("/download-urls"):
                refresh_calls["n"] += 1
                return FakeResponse(
                    {
                        "access": "complete",
                        "get_url": "https://storage.example.com/download/fresh-sig.epub",
                    }
                )
            if method == "GET" and url == "https://storage.example.com/download/fresh-sig.epub":
                dl_attempts["n"] += 1
                return FakeResponse(b"PK\x03\x04FRESH_EPUB", content_type="application/epub+zip")
            raise AssertionError(f"Unexpected request: {method} {url}")

        c = client.PDFCraftClient("test-key", opener=FakeOpener(handler), sleep_fn=lambda _: None)
        got_id, data = c.convert_bytes(b"%PDF-1.7", input_format="pdf", output_format="epub")
        self.assertEqual(got_id, task_uuid)
        self.assertEqual(data, b"PK\x03\x04FRESH_EPUB")
        self.assertEqual(dl_attempts["n"], 2)
        self.assertEqual(refresh_calls["n"], 1)

    def test_download_failure_after_retries_includes_task_url_without_rerun(self):
        task_uuid = "99999999-9999-9999-9999-999999999999"

        def handler(req):
            url = req.full_url
            method = req.get_method()
            if method == "POST" and url.endswith("/transforms"):
                return FakeResponse({"uuid": task_uuid, "status": "waiting_for_upload"})
            if method == "GET" and url.endswith("/upload-urls"):
                return FakeResponse({"put_url": "https://storage.example.com/upload/9", "headers": {"Content-Type": "application/pdf"}})
            if method == "PUT" and url == "https://storage.example.com/upload/9":
                return FakeResponse(b"", content_type="application/octet-stream")
            if method == "POST" and url.endswith("/launch"):
                return FakeResponse({"uuid": task_uuid, "status": "running"})
            if method == "GET" and url.endswith("/observation"):
                return FakeResponse(
                    {
                        "status": "succeeded",
                        "preview": {"cursor": ""},
                        "download_urls": {
                            "access": "complete",
                            "get_url": "https://storage.example.com/download/down.epub",
                        },
                    }
                )
            if method == "GET" and url.endswith("/download-urls"):
                return FakeResponse(
                    {
                        "access": "complete",
                        "get_url": "https://storage.example.com/download/down.epub",
                    }
                )
            if method == "GET" and url == "https://storage.example.com/download/down.epub":
                raise URLError("temporary network drop")
            raise AssertionError(f"Unexpected request: {method} {url}")

        c = client.PDFCraftClient("test-key", opener=FakeOpener(handler), sleep_fn=lambda _: None)
        with self.assertRaises(client.PDFCraftApiError) as ctx:
            c.convert_bytes(b"%PDF-1.7", input_format="pdf", output_format="epub")

        self.assertEqual(ctx.exception.code, "DOWNLOAD_FAILED")
        msg = ctx.exception.user_message()
        self.assertIn(f"https://pdfcraft.ai/task/{task_uuid}", msg)
        self.assertIn("instead of running the conversion again", msg)

    def test_download_retries_on_incomplete_read(self):
        task_uuid = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        dl_calls = {"n": 0}

        def handler(req):
            url = req.full_url
            method = req.get_method()
            if method == "GET" and url.endswith("/download-urls"):
                return FakeResponse(
                    {
                        "access": "complete",
                        "get_url": "https://storage.example.com/download/body.epub",
                    }
                )
            if method == "GET" and url == "https://storage.example.com/download/body.epub":
                dl_calls["n"] += 1
                if dl_calls["n"] == 1:
                    raise http.client.IncompleteRead(b"partial")
                return FakeResponse(b"PK\x03\x04COMPLETE", content_type="application/epub+zip")
            raise AssertionError(f"Unexpected request: {method} {url}")

        c = client.PDFCraftClient("test-key", opener=FakeOpener(handler), sleep_fn=lambda _: None)
        data = c._download_completed_artifact(
            task_uuid,
            {"access": "complete", "get_url": "https://storage.example.com/download/body.epub"},
            check_cancel=lambda: None,
        )
        self.assertEqual(data, b"PK\x03\x04COMPLETE")
        self.assertEqual(dl_calls["n"], 2)

    def test_download_failure_on_503_balance_unavailable_has_clean_phrasing(self):
        task_uuid = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"

        def handler(req):
            raise HTTPError(
                req.full_url,
                503,
                "Service Unavailable",
                {},
                io.BytesIO(b'{"error":{"code":"BALANCE_UNAVAILABLE","message":"balance is temporarily unavailable"}}'),
            )

        c = client.PDFCraftClient("test-key", opener=FakeOpener(handler), sleep_fn=lambda _: None)
        with self.assertRaises(client.PDFCraftApiError) as ctx:
            c._download_completed_artifact(task_uuid, None, check_cancel=lambda: None)

        msg = ctx.exception.user_message()
        self.assertEqual(ctx.exception.code, "DOWNLOAD_FAILED")
        self.assertIn("HTTP 503: balance is temporarily unavailable", msg)
        self.assertNotIn("try again", msg)
        self.assertIn(f"https://pdfcraft.ai/task/{task_uuid}", msg)

    def test_download_access_unexpected_status_rejected(self):
        c = client.PDFCraftClient("test-key", opener=FakeOpener(lambda _: None), sleep_fn=lambda _: None)
        with self.assertRaises(client.PDFCraftApiError) as ctx:
            c._resolve_complete_download_url("55555555-5555-5555-5555-555555555555", {"access": "unknown"})
        self.assertEqual(ctx.exception.code, "UNEXPECTED_DOWNLOAD_ACCESS")

    def test_public_urls_and_readme_have_no_tracking_queries(self):
        for url in (client.SITE_URL, client.API_KEYS_URL, client.RECHARGE_URL):
            self.assertEqual(urlparse(url).query, "")
        readme_text = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("utm_", readme_text)

    def test_plugin_zip_layout(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import build_zip  # noqa: E402

        with tempfile.TemporaryDirectory() as tmp_dir:
            zip_path = build_zip.build(dist_dir=tmp_dir)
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
