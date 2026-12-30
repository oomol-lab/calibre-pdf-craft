# PDF Craft — Calibre Plugin

Convert scanned PDFs into clean, reflowable EPUBs with built-in OCR and translate whole PDF or EPUB books (including bilingual side-by-side EPUBs) directly inside [Calibre](https://calibre-ebook.com/), powered by [PDF Craft](https://pdfcraft.ai/?utm_source=calibre_plugin&utm_medium=github&utm_campaign=calibre-pdf-craft).

## What It Solves

Standard PDF-to-EPUB conversion breaks on scanned books, two-column academic papers, tables, formulas, and headers/footers. PDF Craft uses an open-source layout-aware OCR and book-translation pipeline (`oomol-lab/pdf-craft` & `oomol-lab/epub-translator`) to produce clean reflowable ebooks and automatically import them back into your Calibre library.

### Features

- **Scanned PDF to Reflowable EPUB (OCR):** Rebuilds paragraphs, chapters, tables, and formulas while stripping headers/footers, ready for Kindle, Kobo, BOOX, and iPad.
- **Whole-Book Translation (22 Target Languages):** Translate PDF or EPUB books into English, Japanese, Korean, Simplified Chinese, German, French, Spanish, Italian, Portuguese, Russian, and more.
- **Bilingual EPUB Output:** Export original + translated text together (`bilingual` or `bilingual-inline`) or clean replacement (`replace`).
- **Layout-Preserving Translated PDF:** Translate complex two-column academic papers while keeping the original layout intact.
- **Optional Footnote Refinement:** Enhanced extraction for footnote-heavy books and scholarly papers.
- **Non-Blocking Background Processing:** Live stage and page/word progress inside Calibre, automatically adding the finished book or attaching the new format to your library (preserving any existing format as `ORIGINAL_<FMT>` before replacing it).
- **Cross-Platform:** Works on Windows, macOS, and Linux (Calibre 5.13+, Qt5 and Qt6 compatible, zero external Python dependencies).

## Installation

### Option 1: Install from Calibre Plugin Index (recommended once indexed)

1. Open Calibre and go to **Preferences -> Plugins -> Get new plugins**.
2. Search for **PDF Craft** and click **Install**.
3. Restart Calibre.

### Option 2: Install from Release ZIP

1. Download `PDFCraft-v1.0.1.zip` from the [GitHub Releases](https://github.com/oomol-lab/calibre-pdf-craft/releases/latest) page.
2. Open Calibre and go to **Preferences -> Plugins -> Load plugin from file**.
3. Select the downloaded `.zip` file, click **Yes**, and restart Calibre.

## Setup (1 Minute)

1. Create a free account and generate an API key at [pdfcraft.ai/workspace/api-keys](https://pdfcraft.ai/workspace/api-keys?utm_source=calibre_plugin&utm_medium=github&utm_campaign=calibre-pdf-craft) (pay-as-you-go credits, no forced subscription).
2. In Calibre, click the **PDF Craft** toolbar icon -> **Configure API Key & Defaults** (or paste your key directly in the conversion dialog).
3. Select any PDF or EPUB book in your Calibre library, click **PDF Craft**, choose your output format and language, and click **Start Conversion**.

## Privacy & Security

- Your API key is stored locally in Calibre's plugin configuration (`plugins/pdf_craft.json`) and sent only to `https://api.pdfcraft.ai/v1/pcc-api` over HTTPS.
- Signed upload/download storage requests never include your API key header and disable automatic HTTP credential redirects.

## Development & Testing

```bash
python3 -m unittest discover -s tests -v
python3 scripts/build_zip.py
```

## License

MIT License. See [LICENSE](LICENSE).
