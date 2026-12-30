#!/usr/bin/env python3
"""PDF Craft Calibre Plugin — OCR scanned PDFs to EPUB and translate PDF/EPUB books."""

from calibre.customize import InterfaceActionBase


class PDFCraftPlugin(InterfaceActionBase):
    name = "PDF Craft"
    description = (
        "Convert scanned PDFs into reflowable EPUB with OCR and translate "
        "PDF or EPUB books (including bilingual EPUB) using the PDF Craft API "
        "(requires a pdfcraft.ai account, API key, and paid credits)."
    )
    supported_platforms = ["windows", "osx", "linux"]
    author = "PDF Craft Team"
    version = (1, 0, 2)
    file_types = {"pdf", "epub"}
    on_postprocess = False
    minimum_calibre_version = (5, 13, 0)
    actual_plugin = "calibre_plugins.pdf_craft.ui:PDFCraftAction"

    def is_customizable(self):
        return True

    def config_widget(self):
        from calibre_plugins.pdf_craft.config import ConfigWidget

        return ConfigWidget()

    def save_settings(self, config_widget):
        config_widget.save_settings()
        ac = self.actual_plugin_
        if ac is not None:
            ac.apply_settings()
