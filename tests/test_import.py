#!/usr/bin/env python3
"""Unit tests for safe Calibre format attachment and ORIGINAL_<FMT> backup."""

import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "plugin"))

import library_import  # noqa: E402


class FakeCalibreNewAPI:
    """In-memory fake matching Calibre's db.new_api (calibre.db.cache.Cache) contract."""

    def __init__(self, books=None, *, fail_save_original=False, fail_add_format=False):
        # books: {book_id: {FMT: bytes}}
        self.books = {bid: {k.upper(): v for k, v in fmts.items()} for bid, fmts in (books or {}).items()}
        self.fail_save_original = fail_save_original
        self.fail_add_format = fail_add_format
        self.calls = []

    def has_format(self, book_id, fmt):
        fmt = (fmt or "").upper()
        self.calls.append(("has_format", book_id, fmt))
        return fmt in self.books.get(book_id, {})

    def save_original_format(self, book_id, fmt):
        fmt = fmt.upper()
        self.calls.append(("save_original_format", book_id, fmt))
        if "ORIGINAL" in fmt:
            raise ValueError("Cannot save original of an original fmt")
        if self.fail_save_original:
            return False
        book = self.books.get(book_id, {})
        if fmt not in book:
            return False
        book["ORIGINAL_" + fmt] = book[fmt]
        return True

    def add_format(self, book_id, fmt, stream_or_path, replace=True):
        fmt = fmt.upper()
        self.calls.append(("add_format", book_id, fmt, replace))
        if self.fail_add_format:
            return False
        book = self.books.setdefault(book_id, {})
        if fmt in book and not replace:
            return False
        with open(stream_or_path, "rb") as fh:
            book[fmt] = fh.read()
        return True


class TestAttachFormatWithBackup(unittest.TestCase):
    def _write_temp(self, content, suffix=".epub"):
        fd, path = tempfile.mkstemp(suffix=suffix)
        with os.fdopen(fd, "wb") as fh:
            fh.write(content)
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        return path

    def test_attach_new_format_without_existing_does_not_create_backup(self):
        """PDF-only book -> attach OCR EPUB: no existing EPUB, so no ORIGINAL_EPUB."""
        db = FakeCalibreNewAPI({1: {"PDF": b"%PDF-original"}})
        out_path = self._write_temp(b"NEW-EPUB", suffix=".epub")

        backup = library_import.attach_format_with_backup(db, 1, "epub", out_path)

        self.assertIsNone(backup)
        self.assertEqual(db.books[1]["PDF"], b"%PDF-original")
        self.assertEqual(db.books[1]["EPUB"], b"NEW-EPUB")
        self.assertNotIn("ORIGINAL_EPUB", db.books[1])
        self.assertFalse(any(c[0] == "save_original_format" for c in db.calls))

    def test_epub_translation_backs_up_original_epub_before_replacing(self):
        """EPUB-only book -> translated EPUB: saves ORIGINAL_EPUB first, then replaces EPUB."""
        db = FakeCalibreNewAPI({1: {"EPUB": b"ORIG-EPUB"}})
        out_path = self._write_temp(b"TRANSLATED-EPUB", suffix=".epub")

        backup = library_import.attach_format_with_backup(db, 1, "epub", out_path)

        self.assertEqual(backup, "ORIGINAL_EPUB")
        self.assertEqual(db.books[1]["ORIGINAL_EPUB"], b"ORIG-EPUB")
        self.assertEqual(db.books[1]["EPUB"], b"TRANSLATED-EPUB")
        save_idx = next(i for i, c in enumerate(db.calls) if c[0] == "save_original_format")
        add_idx = next(i for i, c in enumerate(db.calls) if c[0] == "add_format")
        self.assertLess(save_idx, add_idx)

    def test_pdf_and_epub_book_ocr_to_epub_backs_up_existing_epub(self):
        """Book with PDF + EPUB -> PDF OCR to EPUB: backs up existing EPUB, keeps PDF."""
        db = FakeCalibreNewAPI({2: {"PDF": b"%PDF-scan", "EPUB": b"EXISTING-EPUB"}})
        out_path = self._write_temp(b"OCR-EPUB", suffix=".epub")

        backup = library_import.attach_format_with_backup(db, 2, "EPUB", out_path)

        self.assertEqual(backup, "ORIGINAL_EPUB")
        self.assertEqual(db.books[2]["PDF"], b"%PDF-scan")
        self.assertEqual(db.books[2]["ORIGINAL_EPUB"], b"EXISTING-EPUB")
        self.assertEqual(db.books[2]["EPUB"], b"OCR-EPUB")

    def test_pdf_layout_translation_backs_up_original_pdf(self):
        """PDF book -> layout-preserving translated PDF: saves ORIGINAL_PDF first."""
        db = FakeCalibreNewAPI({3: {"PDF": b"%PDF-orig"}})
        out_path = self._write_temp(b"%PDF-translated", suffix=".pdf")

        backup = library_import.attach_format_with_backup(db, 3, ".pdf", out_path)

        self.assertEqual(backup, "ORIGINAL_PDF")
        self.assertEqual(db.books[3]["ORIGINAL_PDF"], b"%PDF-orig")
        self.assertEqual(db.books[3]["PDF"], b"%PDF-translated")

    def test_repeat_processing_preserves_first_original_backup(self):
        """Processing the same book twice keeps the first ORIGINAL_<FMT> untouched."""
        db = FakeCalibreNewAPI({4: {"EPUB": b"V0-TRUE-ORIGINAL"}})
        first_out = self._write_temp(b"V1-TRANSLATED", suffix=".epub")
        second_out = self._write_temp(b"V2-RETRANSLATED", suffix=".epub")

        backup1 = library_import.attach_format_with_backup(db, 4, "epub", first_out)
        backup2 = library_import.attach_format_with_backup(db, 4, "epub", second_out)

        self.assertEqual(backup1, "ORIGINAL_EPUB")
        self.assertIsNone(backup2)
        self.assertEqual(db.books[4]["ORIGINAL_EPUB"], b"V0-TRUE-ORIGINAL")
        self.assertEqual(db.books[4]["EPUB"], b"V2-RETRANSLATED")
        save_calls = [c for c in db.calls if c[0] == "save_original_format"]
        self.assertEqual(len(save_calls), 1)

    def test_backup_failure_aborts_without_overwriting_existing_format(self):
        """If save_original_format returns False, never call add_format(replace=True)."""
        db = FakeCalibreNewAPI({5: {"EPUB": b"PRECIOUS-ORIGINAL"}}, fail_save_original=True)
        out_path = self._write_temp(b"NEW-EPUB", suffix=".epub")

        with self.assertRaises(RuntimeError) as ctx:
            library_import.attach_format_with_backup(db, 5, "epub", out_path)

        self.assertIn("ORIGINAL_EPUB", str(ctx.exception))
        self.assertEqual(db.books[5]["EPUB"], b"PRECIOUS-ORIGINAL")
        self.assertNotIn("ORIGINAL_EPUB", db.books[5])
        self.assertFalse(any(c[0] == "add_format" for c in db.calls))

    def test_add_format_failure_raises_runtime_error(self):
        db = FakeCalibreNewAPI({6: {"EPUB": b"ORIG"}}, fail_add_format=True)
        out_path = self._write_temp(b"NEW", suffix=".epub")

        with self.assertRaises(RuntimeError):
            library_import.attach_format_with_backup(db, 6, "epub", out_path)

        self.assertEqual(db.books[6]["ORIGINAL_EPUB"], b"ORIG")
        self.assertEqual(db.books[6]["EPUB"], b"ORIG")

    def test_rejects_empty_or_original_format(self):
        db = FakeCalibreNewAPI({7: {"EPUB": b"ORIG"}})
        out_path = self._write_temp(b"NEW", suffix=".epub")

        with self.assertRaises(ValueError):
            library_import.attach_format_with_backup(db, 7, "", out_path)
        with self.assertRaises(ValueError):
            library_import.attach_format_with_backup(db, 7, "ORIGINAL_EPUB", out_path)


if __name__ == "__main__":
    unittest.main()
