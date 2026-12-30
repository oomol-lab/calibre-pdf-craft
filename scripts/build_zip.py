#!/usr/bin/env python3
"""Build a Calibre-ready plugin ZIP archive (PDFCraft-vX.Y.Z.zip)."""

from pathlib import Path
import re
import zipfile

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = ROOT / "plugin"
DIST_DIR = ROOT / "dist"


def read_version():
    init_text = (PLUGIN_DIR / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r"version\s*=\s*\((\d+),\s*(\d+),\s*(\d+)\)", init_text)
    if not m:
        raise RuntimeError("Could not parse plugin version tuple from plugin/__init__.py")
    return ".".join(m.groups())


def build(dist_dir=None):
    version = read_version()
    target_dir = Path(dist_dir) if dist_dir is not None else DIST_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    out_zip = target_dir / f"PDFCraft-v{version}.zip"
    if out_zip.exists():
        out_zip.unlink()

    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(PLUGIN_DIR.rglob("*")):
            if path.is_dir():
                continue
            if "__pycache__" in path.parts or path.suffix in (".pyc", ".pyo") or path.name == ".DS_Store":
                continue
            arcname = path.relative_to(PLUGIN_DIR).as_posix()
            zf.write(path, arcname)

    print(f"Built {out_zip} ({out_zip.stat().st_size} bytes)")
    with zipfile.ZipFile(out_zip, "r") as zf:
        for info in zf.infolist():
            print(f"  {info.filename} ({info.file_size} bytes)")
    return out_zip


if __name__ == "__main__":
    build()
