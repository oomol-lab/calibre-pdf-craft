#!/usr/bin/env python3
"""Library import helpers for safely attaching converted formats to Calibre books."""


def attach_format_with_backup(db, book_id, ext, file_path):
    """Attach a converted format to an existing Calibre book via ``db.new_api``.

    If the book already has the target format and does not yet have an
    ``ORIGINAL_<FMT>`` backup, save the existing file via
    ``db.save_original_format(book_id, fmt)`` before replacing it so the
    original book can always be restored in Calibre.

    Returns the backup format name (e.g. ``"ORIGINAL_EPUB"``) when a new backup
    was created, or ``None`` if no backup was needed. Raises ``RuntimeError``
    without overwriting the existing file if creating the backup fails.
    """
    fmt = (ext or "").strip().lstrip(".").upper()
    if not fmt:
        raise ValueError("Output format cannot be empty.")
    if "ORIGINAL" in fmt:
        raise ValueError(f"Cannot attach original backup format directly: {fmt!r}")

    orig_fmt = f"ORIGINAL_{fmt}"
    backed_up_fmt = None

    if db.has_format(book_id, fmt) and not db.has_format(book_id, orig_fmt):
        if not db.save_original_format(book_id, fmt):
            raise RuntimeError(
                f"Failed to back up existing {fmt} as {orig_fmt}; original format was left untouched."
            )
        backed_up_fmt = orig_fmt

    if not db.add_format(book_id, fmt, file_path, replace=True):
        raise RuntimeError(f"Failed to attach {fmt} format to book {book_id}.")

    return backed_up_fmt
