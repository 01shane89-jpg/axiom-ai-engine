"""PDF and Word files in the file brain (a writing library of papers, reports)."""

from __future__ import annotations

import zipfile

import pytest

from axiom_ai_engine import doctext
from axiom_ai_engine.brain import FileIndex
from axiom_ai_engine.folders import FolderError, FolderRegistry


def tiny_pdf(text: str) -> bytes:
    """A one-page PDF with real text, built by hand (no writer library needed)."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def tiny_docx(paragraphs: list[str]) -> bytes:
    import io
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = ('<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
           f"<w:body>{body}</w:body></w:document>")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", xml)
    return buffer.getvalue()


@pytest.mark.skipif(not doctext.pdf_available(), reason="pypdf not installed (extra: documents)")
def test_a_pdf_in_the_writing_library_can_be_searched_and_cited_by_page(home, tmp_path):
    library = tmp_path / "vault" / "Writing library"
    library.mkdir(parents=True)
    (library / "estimative language.pdf").write_bytes(tiny_pdf("Analysts should express likelihood with calibrated estimative terms"))
    brain = FileIndex(home, FolderRegistry(home), vault=lambda: str(tmp_path / "vault"))
    hits = brain.search("calibrated estimative likelihood")
    assert hits and hits[0]["path"] == "Writing library/estimative language.pdf"
    assert "[page 1]" in hits[0]["text"]


def test_a_word_document_can_be_searched(home, tmp_path):
    vault = tmp_path / "vault"
    (vault / "Writing library").mkdir(parents=True)
    (vault / "Writing library" / "style.docx").write_bytes(tiny_docx(["Bottom line up front.", "Every claim names its source."]))
    brain = FileIndex(home, FolderRegistry(home), vault=lambda: str(vault))
    hits = brain.search("claim names its source")
    assert hits and hits[0]["path"] == "Writing library/style.docx"


def test_broken_or_hostile_documents_are_skipped_not_fatal(home, tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "broken.pdf").write_bytes(b"%PDF-1.4 this is not a real pdf")
    (vault / "broken.docx").write_bytes(b"not a zip")
    (vault / "note.md").write_text("The harbour ban passed.\n", encoding="utf-8")
    brain = FileIndex(home, FolderRegistry(home), vault=lambda: str(vault))
    assert brain.search("harbour ban")[0]["path"] == "note.md"
    assert doctext.extract(vault / "broken.pdf") is None and doctext.extract(vault / "broken.docx") is None


def test_a_docx_that_unpacks_huge_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(doctext, "MAX_DOC_BYTES", 100)
    path = tmp_path / "big.docx"
    path.write_bytes(tiny_docx(["x" * 500]))
    assert doctext.extract(path) is None


def test_read_file_opens_pdf_and_word_files_as_text(parts, workspace):
    """A search hit in a library PDF must be openable: read_file returns the text, and page jumps to a page."""
    pytest.importorskip("pypdf")
    registry, files, *_ = parts
    (workspace / "paper.pdf").write_bytes(tiny_pdf("Devils advocacy tests a held view"))
    (workspace / "memo.docx").write_bytes(tiny_docx(["Main point first.", "Then the evidence."]))
    grant = registry.add(str(workspace), "read")
    pdf = files.read_file(grant.id, "paper.pdf")
    assert pdf["text"].startswith("[page 1]") and "Devils advocacy" in pdf["text"] and pdf["extracted_text"]
    assert "Devils advocacy" in files.read_file(grant.id, "paper.pdf", page=1)["text"]
    with pytest.raises(FolderError):
        files.read_file(grant.id, "paper.pdf", page=9)
    word = files.read_file(grant.id, "memo.docx", start_line=2)
    assert word["text"].startswith("Then the evidence") and word["first_line"] == 2


def test_unreadable_documents_and_page_on_text_files_are_refused(parts, workspace):
    registry, files, *_ = parts
    (workspace / "broken.pdf").write_bytes(b"%PDF-1.4 not really")
    grant = registry.add(str(workspace), "read")
    with pytest.raises(FolderError):
        files.read_file(grant.id, "broken.pdf")
    with pytest.raises(FolderError):
        files.read_file(grant.id, "notes.txt", page=1)
