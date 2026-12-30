#!/usr/bin/env python3
"""Calibre GUI InterfaceAction and conversion dialog for PDF Craft."""

import html
import os
import re
import tempfile

from calibre.ebooks.metadata.book.base import Metadata
from calibre.gui2 import error_dialog, info_dialog
from calibre.gui2.actions import InterfaceAction
from qt.core import (
    QCheckBox,
    QComboBox,
    QDesktopServices,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QIcon,
    QLabel,
    QLineEdit,
    QMenu,
    QPixmap,
    QProgressBar,
    QPushButton,
    QThread,
    QToolButton,
    QUrl,
    QVBoxLayout,
    pyqtSignal,
)

from calibre_plugins.pdf_craft.client import (
    API_BASE,
    API_KEYS_URL,
    CancelledError,
    PDFCraftApiError,
    PDFCraftClient,
    RECHARGE_URL,
    RENDERING_MODES,
    SITE_URL,
    TARGET_LANGUAGES,
)
from calibre_plugins.pdf_craft.config import prefs
from calibre_plugins.pdf_craft.library_import import attach_format_with_backup

_PDFCRAFT_URL_RE = re.compile(r"https://pdfcraft\.ai(?:/[A-Za-z0-9_./%-]*[A-Za-z0-9_/%-])?")


def _format_dialog_html(text):
    """Escape plain text for Qt rich-text labels and turn pdfcraft.ai URLs into clickable links."""
    escaped = html.escape(text, quote=True)
    linked = _PDFCRAFT_URL_RE.sub(lambda m: f'<a href="{m.group(0)}">{m.group(0)}</a>', escaped)
    return "<span>" + linked.replace("\n", "<br>") + "</span>"


class ConversionWorker(QThread):
    """Background worker that converts selected Calibre books via PDF Craft REST API."""

    progress_changed = pyqtSignal(int, str)
    book_finished = pyqtSignal(int, str, str, str, str)  # book_id, temp_path, ext, task_id, target_lang
    all_done = pyqtSignal(int, list)  # success_count, error_messages

    def __init__(self, api_key, jobs, options, parent=None):
        super().__init__(parent)
        self.api_key = api_key
        self.jobs = jobs  # list of dicts: {book_id, title, path, input_format}
        self.options = options
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        client = PDFCraftClient(api_key=self.api_key, api_base=prefs.get("api_base") or API_BASE)
        total = len(self.jobs)
        success_count = 0
        errors = []

        for index, job in enumerate(self.jobs, start=1):
            if self._cancelled:
                break

            book_id = job["book_id"]
            title = job["title"]
            src_path = job["path"]
            input_fmt = job["input_format"]
            output_fmt = "epub" if input_fmt == "epub" else self.options["output_format"]
            target_lang = self.options["target_language"] if self.options["translate"] or input_fmt == "epub" else None
            rendering_mode = self.options["rendering_mode"]
            refinement = "refinement_with_footnotes" if (input_fmt == "pdf" and self.options["refinement"]) else "disabled"
            prompt = self.options.get("translation_prompt") or None

            def on_progress(pct, msg):
                overall = int(((index - 1) + (pct / 100.0)) / max(1, total) * 100)
                self.progress_changed.emit(overall, f"[{index}/{total}] {title}: {msg}")

            try:
                with open(src_path, "rb") as fh:
                    source_bytes = fh.read()

                task_id, result_bytes = client.convert_bytes(
                    source_bytes,
                    input_format=input_fmt,
                    output_format=output_fmt,
                    input_filename=os.path.basename(src_path),
                    target_language=target_lang,
                    rendering_mode=rendering_mode,
                    refinement=refinement,
                    translation_prompt=prompt,
                    progress_cb=on_progress,
                    cancel_check=lambda: self._cancelled,
                )

                ext = "zip" if output_fmt == "markdown" else output_fmt
                fd, tmp_path = tempfile.mkstemp(prefix="pdfcraft_", suffix=f".{ext}")
                with os.fdopen(fd, "wb") as out_fh:
                    out_fh.write(result_bytes)

                success_count += 1
                self.book_finished.emit(book_id, tmp_path, ext, task_id, target_lang or "")
            except CancelledError:
                errors.append(f"{title}: Cancelled")
                break
            except PDFCraftApiError as err:
                errors.append(f"{title}: {err.user_message()}")
            except Exception as err:
                errors.append(f"{title}: {err}")

        self.all_done.emit(success_count, errors)


class ConvertDialog(QDialog):
    """Main dialog to configure and run PDF Craft OCR/Translation on selected Calibre books."""

    def __init__(self, gui, jobs, parent=None):
        super().__init__(parent or gui)
        self.gui = gui
        self.jobs = jobs
        self.worker = None
        self._active_options = None
        self._imported_count = 0
        self._import_errors = []
        self._backed_up_formats = []
        self.setWindowTitle("PDF Craft — OCR & Book Translator")
        self.setMinimumWidth(520)

        has_pdf = any(j["input_format"] == "pdf" for j in jobs)
        only_epub = not has_pdf

        layout = QVBoxLayout(self)

        # Summary of selected books
        summary_lines = [f"{html.escape(j['title'])} ({j['input_format'].upper()})" for j in jobs[:5]]
        if len(jobs) > 5:
            summary_lines.append(f"... and {len(jobs) - 5} more book(s)")
        summary_label = QLabel(
            f"<b>Selected ({len(jobs)}):</b> " + ", ".join(summary_lines),
            self,
        )
        summary_label.setWordWrap(True)
        layout.addWidget(summary_label)

        # Inline API Key warning if missing
        self.key_box = QGroupBox("PDF Craft API Key Required", self)
        key_layout = QVBoxLayout(self.key_box)
        key_hint = QLabel(
            "Sign in at <b>pdfcraft.ai</b> to generate an API key "
            "(paid credits; pay-as-you-go top-ups available without a subscription).",
            self,
        )
        key_hint.setWordWrap(True)
        key_layout.addWidget(key_hint)
        key_row = QHBoxLayout()
        self.inline_key_edit = QLineEdit(self)
        self.inline_key_edit.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
        self.inline_key_edit.setPlaceholderText("Paste your PDF Craft API key...")
        self.inline_key_edit.setText(prefs["api_key"])
        key_row.addWidget(self.inline_key_edit, 1)
        get_key_btn = QPushButton("Get API Key", self)
        get_key_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(API_KEYS_URL)))
        key_row.addWidget(get_key_btn)
        key_layout.addLayout(key_row)
        layout.addWidget(self.key_box)
        self.key_box.setVisible(not bool(prefs["api_key"].strip()))

        # Conversion options
        opts_box = QGroupBox("Conversion & Translation Options", self)
        form = QFormLayout(opts_box)

        self.output_combo = QComboBox(self)
        self.output_combo.addItem("EPUB (OCR + Reflowable eBook)", "epub")
        if has_pdf:
            self.output_combo.addItem("PDF (Layout-Preserving Translation)", "pdf")
            self.output_combo.addItem("Markdown (ZIP Archive)", "markdown")
        form.addRow("Output Format:", self.output_combo)

        self.translate_cb = QCheckBox("Translate book", self)
        self.translate_cb.setChecked(only_epub)
        if only_epub:
            self.translate_cb.setEnabled(False)
            self.translate_cb.setToolTip("EPUB input always performs translation.")
        form.addRow("", self.translate_cb)

        self.lang_combo = QComboBox(self)
        for code, label in TARGET_LANGUAGES:
            self.lang_combo.addItem(f"{label} ({code})", code)
        lidx = self.lang_combo.findData(prefs["default_target_language"])
        if lidx >= 0:
            self.lang_combo.setCurrentIndex(lidx)
        form.addRow("Target Language:", self.lang_combo)

        self.mode_combo = QComboBox(self)
        for code, label in RENDERING_MODES:
            self.mode_combo.addItem(label, code)
        midx = self.mode_combo.findData(prefs["default_rendering_mode"])
        if midx >= 0:
            self.mode_combo.setCurrentIndex(midx)
        form.addRow("Translation Layout:", self.mode_combo)

        self.refine_cb = QCheckBox("Footnote extraction & layout refinement (scanned PDFs)", self)
        self.refine_cb.setChecked(bool(prefs["default_refinement"]))
        self.refine_cb.setVisible(has_pdf)
        form.addRow("", self.refine_cb)

        self.prompt_edit = QLineEdit(self)
        self.prompt_edit.setPlaceholderText("Optional: glossary, tone, or domain instructions")
        form.addRow("Custom Prompt:", self.prompt_edit)

        self.import_combo = QComboBox(self)
        self.import_combo.addItem("Add output as a new book in Calibre", "new_book")
        self.import_combo.addItem("Attach output format to the selected book (backs up existing)", "attach")
        self.import_combo.setCurrentIndex(0 if prefs["import_as_new_book"] else 1)
        form.addRow("Library Import:", self.import_combo)

        layout.addWidget(opts_box)

        # Progress bar
        self.status_label = QLabel("Ready.", self)
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.progress_bar = QProgressBar(self)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        layout.addWidget(self.progress_bar)

        # Buttons
        btn_row = QHBoxLayout()
        web_btn = QPushButton("Open PDF Craft Web", self)
        web_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(SITE_URL)))
        btn_row.addWidget(web_btn)

        recharge_btn = QPushButton("Top Up Credits", self)
        recharge_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(RECHARGE_URL)))
        btn_row.addWidget(recharge_btn)

        btn_row.addStretch(1)

        self.start_btn = QPushButton("Start Conversion", self)
        self.start_btn.setDefault(True)
        self.start_btn.clicked.connect(self._on_start)
        btn_row.addWidget(self.start_btn)

        self.close_btn = QPushButton("Close", self)
        self.close_btn.clicked.connect(self._on_close)
        btn_row.addWidget(self.close_btn)
        layout.addLayout(btn_row)

        self.output_combo.currentIndexChanged.connect(self._sync_controls)
        self.translate_cb.toggled.connect(self._sync_controls)
        self._sync_controls()

    def _set_options_enabled(self, enabled):
        for widget in (
            self.inline_key_edit,
            self.output_combo,
            self.translate_cb,
            self.lang_combo,
            self.mode_combo,
            self.refine_cb,
            self.prompt_edit,
            self.import_combo,
        ):
            widget.setEnabled(enabled)
        if enabled:
            self._sync_controls()

    def _sync_controls(self):
        out_fmt = self.output_combo.currentData()
        has_pdf = any(j["input_format"] == "pdf" for j in self.jobs)
        if out_fmt == "pdf":
            self.translate_cb.setChecked(True)
            self.translate_cb.setEnabled(False)
            self.mode_combo.setEnabled(False)
            ridx = self.mode_combo.findData("replace")
            if ridx >= 0:
                self.mode_combo.setCurrentIndex(ridx)
        else:
            self.translate_cb.setEnabled(has_pdf)
            translating = self.translate_cb.isChecked()
            self.mode_combo.setEnabled(translating)

        translating = self.translate_cb.isChecked()
        has_epub = any(j["input_format"] == "epub" for j in self.jobs)
        self.lang_combo.setEnabled(translating or has_epub)
        self.prompt_edit.setEnabled(translating or has_epub)
        self.import_combo.setEnabled(out_fmt != "markdown")

    def _on_start(self):
        api_key = self.inline_key_edit.text().strip() or prefs["api_key"].strip()
        if not api_key:
            self.key_box.setVisible(True)
            error_dialog(
                self,
                "API Key Needed",
                "Please paste your PDF Craft API key first. Click 'Get API Key' to sign in at pdfcraft.ai "
                "(paid credits; pay-as-you-go top-ups available without a subscription).",
                show=True,
            )
            return

        if api_key != prefs["api_key"].strip():
            prefs["api_key"] = api_key

        options = {
            "output_format": self.output_combo.currentData(),
            "translate": self.translate_cb.isChecked(),
            "target_language": self.lang_combo.currentData(),
            "rendering_mode": self.mode_combo.currentData(),
            "refinement": self.refine_cb.isChecked(),
            "translation_prompt": self.prompt_edit.text().strip(),
            "import_mode": self.import_combo.currentData(),
        }

        self._active_options = options
        self._imported_count = 0
        self._import_errors = []
        self._backed_up_formats = []
        self._set_options_enabled(False)
        self.start_btn.setEnabled(False)
        self.close_btn.setText("Cancel")
        self.progress_bar.setValue(2)
        self.status_label.setText("Starting conversion...")

        self.worker = ConversionWorker(api_key, self.jobs, options, parent=self)
        self.worker.progress_changed.connect(self._on_progress)
        self.worker.book_finished.connect(self._on_book_finished)
        self.worker.all_done.connect(self._on_all_done)
        self.worker.start()

    def _on_progress(self, pct, message):
        self.progress_bar.setValue(pct)
        self.status_label.setText(message)

    def _on_book_finished(self, book_id, temp_path, ext, task_id, target_lang):
        db = self.gui.current_db.new_api
        title = f"Book {book_id}"
        try:
            orig_mi = db.get_metadata(book_id)
            title = orig_mi.title or title
            if ext == "zip":
                save_path, _ = QFileDialog.getSaveFileName(
                    self,
                    "Save Markdown ZIP Archive",
                    f"{orig_mi.title or 'pdfcraft'}-markdown.zip",
                    "ZIP Archives (*.zip)",
                )
                if save_path:
                    with open(temp_path, "rb") as src, open(save_path, "wb") as dst:
                        dst.write(src.read())
                    self._imported_count += 1
                else:
                    self._import_errors.append(f"{title}: Markdown ZIP save cancelled.")
                return

            options = self._active_options or {}
            import_mode = options.get("import_mode") or self.import_combo.currentData()
            if import_mode == "attach":
                backup_fmt = attach_format_with_backup(db, book_id, ext, temp_path)
                if backup_fmt:
                    self._backed_up_formats.append((title, backup_fmt))
                current_row = self.gui.library_view.currentIndex().row()
                self.gui.library_view.model().refresh_ids([book_id], current_row=current_row)
                if hasattr(self.gui, "tags_view"):
                    self.gui.tags_view.recount()
                self._imported_count += 1
            else:
                new_mi = Metadata(orig_mi.title, orig_mi.authors)
                suffix = f" ({target_lang})" if target_lang else " (PDF Craft)"
                new_mi.title = f"{orig_mi.title}{suffix}"
                if orig_mi.tags:
                    new_mi.tags = list(orig_mi.tags) + ["PDF Craft"]
                else:
                    new_mi.tags = ["PDF Craft"]
                if target_lang:
                    new_mi.languages = [target_lang]
                new_id = db.create_book_entry(new_mi)
                if not db.add_format(new_id, ext.upper(), temp_path, replace=True):
                    raise RuntimeError(f"Failed to add {ext.upper()} format to new book {new_id}.")
                cover = db.cover(book_id)
                if cover:
                    db.set_cover({new_id: cover})
                self.gui.library_view.model().books_added(1)
                if hasattr(self.gui, "tags_view"):
                    self.gui.tags_view.recount()
                self._imported_count += 1
        except Exception as err:
            self._import_errors.append(f"{title}: {err}")
        finally:
            try:
                os.remove(temp_path)
            except OSError:
                pass

    def _on_all_done(self, _worker_success_count, errors):
        self._set_options_enabled(True)
        self.start_btn.setEnabled(True)
        self.close_btn.setText("Close")
        self.worker = None

        all_errors = list(errors) + list(self._import_errors)
        imported_count = self._imported_count
        backup_note = ""
        if self._backed_up_formats:
            fmts = sorted({fmt for _, fmt in self._backed_up_formats})
            backup_note = (
                "\n\nExisting formats were backed up as "
                + ", ".join(fmts)
                + " before attaching the converted files."
            )

        if all_errors and imported_count == 0:
            self.status_label.setText("Conversion failed.")
            if len(all_errors) == 1:
                error_dialog(
                    self,
                    "PDF Craft Conversion Failed",
                    _format_dialog_html(all_errors[0]),
                    show=True,
                )
            else:
                error_dialog(
                    self,
                    "PDF Craft Conversion Failed",
                    f"{len(all_errors)} book(s) failed to convert or import. Click 'Show details' to view each error.",
                    det_msg="\n\n".join(all_errors),
                    show=True,
                )
        elif all_errors:
            self.status_label.setText(f"Completed {imported_count} book(s) with {len(all_errors)} error(s).")
            if len(all_errors) == 1:
                info_dialog(
                    self,
                    "PDF Craft Finished with Errors",
                    _format_dialog_html(f"Converted {imported_count} book(s).{backup_note}\n\nError:\n{all_errors[0]}"),
                    show=True,
                )
            else:
                info_dialog(
                    self,
                    "PDF Craft Finished with Errors",
                    f"Converted {imported_count} book(s) with {len(all_errors)} error(s).{backup_note}\n\n"
                    "Click 'Show details' to view each error.",
                    det_msg="\n\n".join(all_errors),
                    show=True,
                )
        else:
            self.progress_bar.setValue(100)
            self.status_label.setText(f"Successfully converted {imported_count} book(s) and imported to Calibre.")
            info_dialog(
                self,
                "PDF Craft Complete",
                f"Successfully converted {imported_count} book(s) and added them to your Calibre library.{backup_note}",
                show=True,
            )

    def _on_close(self):
        if self.worker is not None and self.worker.isRunning():
            self.worker.cancel()
            self.status_label.setText("Cancelling... waiting for current request to stop.")
            return
        self.accept()

    def reject(self):
        if self.worker is not None and self.worker.isRunning():
            self._on_close()
            return
        super().reject()

    def closeEvent(self, event):
        if self.worker is not None and self.worker.isRunning():
            self._on_close()
            event.ignore()
            return
        super().closeEvent(event)


class PDFCraftAction(InterfaceAction):
    """Toolbar and context-menu action for PDF Craft inside Calibre."""

    name = "PDF Craft"
    action_spec = ("PDF Craft", None, "OCR scanned PDFs to EPUB & translate books with PDF Craft", None)
    popup_type = QToolButton.ToolButtonPopupMode.MenuButtonPopup
    action_type = "current"

    def genesis(self):
        icon = QIcon()
        try:
            resources = self.interface_action_base_plugin.load_resources(["images/icon.png"])
            raw = resources.get("images/icon.png")
            if raw:
                pm = QPixmap()
                pm.loadFromData(raw)
                icon = QIcon(pm)
        except Exception:
            pass
        if icon.isNull():
            get_icons_fn = globals().get("get_icons")
            if callable(get_icons_fn):
                icon = get_icons_fn("images/icon.png", "PDF Craft")
        self.qaction.setIcon(icon)
        self.qaction.triggered.connect(self.open_convert_dialog)

        self.menu = QMenu(self.gui)
        self.qaction.setMenu(self.menu)
        self._build_menu()

    def _build_menu(self):
        self.menu.clear()
        act_convert = self.menu.addAction("Convert / Translate Selected Book(s)...")
        act_convert.triggered.connect(self.open_convert_dialog)

        act_cfg = self.menu.addAction("Configure API Key && Defaults...")
        act_cfg.triggered.connect(self.show_configuration)

        self.menu.addSeparator()
        act_key = self.menu.addAction("Get API Key on pdfcraft.ai")
        act_key.triggered.connect(lambda: QDesktopServices.openUrl(QUrl(API_KEYS_URL)))

        act_web = self.menu.addAction("Open PDF Craft Online")
        act_web.triggered.connect(lambda: QDesktopServices.openUrl(QUrl(SITE_URL)))

    def apply_settings(self):
        self._build_menu()

    def show_configuration(self):
        self.interface_action_base_plugin.do_user_config(self.gui)

    def open_convert_dialog(self):
        rows = self.gui.library_view.selectionModel().selectedRows()
        if not rows:
            error_dialog(
                self,
                "No Book Selected",
                "Please select one or more PDF or EPUB books in your Calibre library first.",
                show=True,
            )
            return

        db = self.gui.current_db.new_api
        ids = list(map(self.gui.library_view.model().id, rows))
        jobs = []
        skipped = []
        for book_id in ids:
            mi = db.get_metadata(book_id)
            title = mi.title or f"Book {book_id}"
            fmts = {f.lower() for f in db.formats(book_id)}
            if "pdf" in fmts:
                path = db.format_abspath(book_id, "PDF")
                if path:
                    jobs.append({"book_id": book_id, "title": title, "path": path, "input_format": "pdf"})
                    continue
            if "epub" in fmts:
                path = db.format_abspath(book_id, "EPUB")
                if path:
                    jobs.append({"book_id": book_id, "title": title, "path": path, "input_format": "epub"})
                    continue
            skipped.append(title)

        if not jobs:
            error_dialog(
                self,
                "No Supported Formats Found",
                "PDF Craft supports PDF and EPUB books. None of the selected books contain a PDF or EPUB format.",
                show=True,
            )
            return

        if skipped:
            info_dialog(
                self,
                "Some Books Skipped",
                "Skipped books without PDF or EPUB format:\n" + "\n".join(skipped[:10]),
                show=True,
            )

        dlg = ConvertDialog(self.gui, jobs, parent=self.gui)
        dlg.exec()
