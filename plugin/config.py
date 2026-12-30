#!/usr/bin/env python3
"""Configuration storage and Preferences widget for the PDF Craft Calibre plugin."""

from calibre.utils.config import JSONConfig
from qt.core import (
    QCheckBox,
    QComboBox,
    QDesktopServices,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QUrl,
    QVBoxLayout,
    QWidget,
)

from calibre_plugins.pdf_craft.client import (
    API_BASE,
    API_KEYS_URL,
    RENDERING_MODES,
    SITE_URL,
    TARGET_LANGUAGES,
)

prefs = JSONConfig("plugins/pdf_craft")
prefs.defaults["api_key"] = ""
prefs.defaults["api_base"] = API_BASE
prefs.defaults["default_target_language"] = "en"
prefs.defaults["default_rendering_mode"] = "bilingual"
prefs.defaults["default_refinement"] = False
prefs.defaults["import_as_new_book"] = True


class ConfigWidget(QWidget):
    """Settings widget shown under Preferences -> Plugins -> PDF Craft."""

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)

        intro = QLabel(
            "<b>PDF Craft</b> converts scanned PDFs into clean reflowable EPUB with OCR and "
            "translates whole PDF/EPUB books while preserving tables, formulas, and layout.<br>"
            "Requires a pdfcraft.ai account and API key (paid credits; pay-as-you-go top-ups available without a subscription)."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        form = QFormLayout()
        layout.addLayout(form)

        # API Key input + Get Key button
        key_row = QHBoxLayout()
        self.api_key_edit = QLineEdit(self)
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
        self.api_key_edit.setPlaceholderText("Paste your PDF Craft API key here")
        self.api_key_edit.setText(prefs["api_key"])
        key_row.addWidget(self.api_key_edit, 1)

        get_key_btn = QPushButton("Get API Key (pdfcraft.ai)", self)
        get_key_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(API_KEYS_URL)))
        key_row.addWidget(get_key_btn)
        form.addRow("API Key:", key_row)

        # Default target language
        self.lang_combo = QComboBox(self)
        for code, label in TARGET_LANGUAGES:
            self.lang_combo.addItem(f"{label} ({code})", code)
        idx = self.lang_combo.findData(prefs["default_target_language"])
        if idx >= 0:
            self.lang_combo.setCurrentIndex(idx)
        form.addRow("Default Target Language:", self.lang_combo)

        # Default rendering mode
        self.mode_combo = QComboBox(self)
        for code, label in RENDERING_MODES:
            self.mode_combo.addItem(label, code)
        midx = self.mode_combo.findData(prefs["default_rendering_mode"])
        if midx >= 0:
            self.mode_combo.setCurrentIndex(midx)
        form.addRow("Default Translation Layout:", self.mode_combo)

        # Footnote refinement
        self.refine_cb = QCheckBox(
            "Enable footnote extraction & page refinement by default (for complex scanned PDFs)", self
        )
        self.refine_cb.setChecked(bool(prefs["default_refinement"]))
        form.addRow("", self.refine_cb)

        # Import mode
        self.new_book_cb = QCheckBox(
            "Import translated/converted output as a new book entry (keeps original book untouched)", self
        )
        self.new_book_cb.setToolTip(
            "When unchecked, output is attached to the selected book and any existing format is backed up as ORIGINAL_<FMT>."
        )
        self.new_book_cb.setChecked(bool(prefs["import_as_new_book"]))
        form.addRow("", self.new_book_cb)

        # Footer links
        links_row = QHBoxLayout()
        web_btn = QPushButton("Open PDF Craft Website", self)
        web_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(SITE_URL)))
        links_row.addWidget(web_btn)
        links_row.addStretch(1)
        layout.addLayout(links_row)
        layout.addStretch(1)

    def save_settings(self):
        prefs["api_key"] = self.api_key_edit.text().strip()
        prefs["default_target_language"] = self.lang_combo.currentData() or "en"
        prefs["default_rendering_mode"] = self.mode_combo.currentData() or "bilingual"
        prefs["default_refinement"] = self.refine_cb.isChecked()
        prefs["import_as_new_book"] = self.new_book_cb.isChecked()
