"""Plain text out of PDF, Word, Excel and PowerPoint files, so the file brain can search them.

Documents are untrusted: a hostile or broken file must never hang or crash the engine. PDF text is read by
pypdf (optional extra "documents") in a separate Python process with a time limit; the Office files need
only the standard library (a zip of XML). The text is for searching and citing, never shown as instructions.
"""

from __future__ import annotations

import re
import subprocess
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from . import office

SHEET_EXTENSIONS = {".xlsx", ".xlsm"}
OFFICE_EXTENSIONS = {".docx", ".pptx"} | SHEET_EXTENSIONS
COPIED_EXTENSIONS = {".pptx"} | SHEET_EXTENSIONS  # from before Sam could read these, some have a text copy beside them
DOC_EXTENSIONS = {".pdf"} | OFFICE_EXTENSIONS
MAX_DOC_BYTES = 50 * 1024 * 1024
MAX_TEXT_CHARS = 2_000_000
MAX_PAGES = 600
PDF_SECONDS = 60
ENCRYPTED_EXIT = 4  # the worker's exit code for an encrypted PDF it can't open

_PDF_WORKER = r"""
import sys
try:
    from pypdf import PdfReader
except ImportError:
    sys.exit(3)
try:
    reader = PdfReader(sys.argv[1])
    if reader.is_encrypted:
        reader.decrypt("")  # publisher copies are often encrypted with an empty password
    pages = reader.pages[: int(sys.argv[2])]
except Exception as error:
    # Opening an AES-encrypted PDF needs the cryptography package (pypdf raises DependencyError).
    sys.exit(4 if "crypt" in f"{type(error).__name__} {error}".lower() else 1)
out, size = [], 0
for number, page in enumerate(pages, 1):
    try:
        text = page.extract_text() or ""
    except Exception:
        text = ""
    block = f"[page {number}]\n{text.strip()}\n"
    out.append(block)
    size += len(block)
    if size > int(sys.argv[3]):
        break
sys.stdout.buffer.write("\n".join(out).encode("utf-8", "replace"))
"""


def pdf_available() -> bool:
    try:
        import pypdf  # noqa: F401
    except ImportError:
        return False
    return True


def extract(path: Path) -> str | None:
    """The document's text, or None if it can't be read (no pypdf, broken, encrypted, too big, too slow)."""
    return extract_why(path)[0]


def extract_why(path: Path) -> tuple[str | None, str]:
    """(text, "") or (None, why): why is "encrypted" for an encrypted PDF this computer can't open
    (pypdf needs the cryptography package for those), else "unreadable"."""
    suffix = path.suffix.lower()
    try:
        if path.stat().st_size > MAX_DOC_BYTES:
            return None, "unreadable"
    except OSError:
        return None, "unreadable"
    if suffix in OFFICE_EXTENSIONS:
        text = _docx(path) if suffix == ".docx" else office.slides(path) if suffix == ".pptx" else office.sheets(path)
        text = text[:MAX_TEXT_CHARS] if text else None
        return text, "" if text is not None else "unreadable"
    if suffix == ".pdf":
        return _pdf(path)
    return None, "unreadable"


def _pdf(path: Path) -> tuple[str | None, str]:
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-c", _PDF_WORKER, str(path), str(MAX_PAGES), str(MAX_TEXT_CHARS)],
            capture_output=True, timeout=PDF_SECONDS, check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None, "unreadable"
    if done.returncode != 0:
        return None, "encrypted" if done.returncode == ENCRYPTED_EXIT else "unreadable"
    text = done.stdout.decode("utf-8", "replace")[:MAX_TEXT_CHARS]
    # a scanned PDF with no text layer reads as nothing
    return (text, "") if re.search(r"\w{3,}", text) else (None, "unreadable")


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx(path: Path) -> str | None:
    try:
        with zipfile.ZipFile(path) as archive:
            info = archive.getinfo("word/document.xml")
            if info.file_size > MAX_DOC_BYTES:  # a zip bomb unpacks far past the file's own size
                return None
            root = ElementTree.fromstring(archive.read(info))
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, OSError, ValueError):
        return None
    paragraphs = []
    for para in root.iter(W + "p"):
        text = "".join(node.text or "" for node in para.iter() if node.tag in (W + "t", W + "tab"))
        paragraphs.append(text)
    text = "\n".join(paragraphs).strip()[:MAX_TEXT_CHARS]
    return text or None
