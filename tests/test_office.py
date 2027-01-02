"""Excel and PowerPoint files read as text (office.py)."""

from __future__ import annotations

import io
import zipfile

import pytest

from axiom_ai_engine import doctext, office
from axiom_ai_engine.attachments import read_upload
from axiom_ai_engine.brain import FileIndex
from axiom_ai_engine.folders import FolderRegistry

S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
P = ('xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
     'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')
KIND = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"


def zipped(parts: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in parts.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def rels(**items: tuple[str, str]) -> str:
    inside = "".join(f'<Relationship Id="{key}" Type="{KIND}{kind}" Target="{target}"/>' for key, (kind, target) in items.items())
    return f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{inside}</Relationships>'


def workbook(rows: str, *, second: str = "", settings: str = "") -> bytes:
    return zipped({
        "xl/workbook.xml": f'<workbook {S}>{settings}<sheets><sheet name="Source log" sheetId="1" r:id="r1"/>'
                           '<sheet name="Lists" sheetId="2" state="hidden" r:id="r2"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": rels(r1=("worksheet", "worksheets/sheet1.xml"), r2=("worksheet", "/xl/worksheets/sheet2.xml")),
        "xl/sharedStrings.xml": f"<sst {S}><si><t>Source</t></si><si><r><t>Date </t></r><r><t>seen</t></r></si><si><t>Harbour\nboard</t></si></sst>",
        "xl/styles.xml": f'<styleSheet {S}><numFmts><numFmt numFmtId="170" formatCode="dd\\-mmm\\-yy"/><numFmt numFmtId="171" formatCode="0.0&quot; days&quot;"/></numFmts>'
                         '<cellXfs><xf numFmtId="0"/><xf numFmtId="170"/><xf numFmtId="171"/></cellXfs></styleSheet>',
        "xl/worksheets/sheet1.xml": f"<worksheet {S}><sheetData>{rows}</sheetData></worksheet>",
        "xl/worksheets/sheet2.xml": f"<worksheet {S}><sheetData>{second}</sheetData></worksheet>",
    })


ROWS = ('<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="D1" t="inlineStr"><is><t>Grade</t></is></c></row><row r="2"/>'
        '<row r="3"><c r="A3" t="s"><v>2</v></c><c r="B3" s="1"><v>46389</v></c><c r="C3" s="2"><v>2.5</v></c><c r="D3" t="str"><f>"B"&amp;2</f><v>B2</v></c>'
        '<c r="E3"><v>0.10000000000000001</v></c><c r="F3" t="b"><v>1</v></c></row>')


def read(tmp_path, name, data):
    path = tmp_path / name
    path.write_bytes(data)
    return doctext.extract(path)


def test_a_spreadsheet_reads_as_rows_with_real_dates_and_saved_results(tmp_path):
    text = read(tmp_path, "log.xlsx", workbook(ROWS, second='<row><c t="inlineStr"><is><t>A to F</t></is></c></row>'))
    assert text.splitlines() == ["[sheet Source log]", "Source | Date seen |  | Grade", "Harbour board | 2027-01-02 | 2.5 | B2 | 0.1 | TRUE", "",
                                 "[sheet Lists (hidden)]", "A to F"]


def test_a_spreadsheet_from_an_old_mac_counts_its_days_from_1904(tmp_path):
    assert "2027-01-02" in read(tmp_path, "mac.xlsx", workbook(ROWS.replace("46389", "44927"), settings='<workbookPr date1904="1"/>'))


def deck() -> bytes:
    def slide(*lines: str) -> str:
        return f"<p:sld {P}>" + "".join(f"<a:p><a:r><a:t>{line}</a:t></a:r></a:p>" for line in lines) + "</p:sld>"
    return zipped({
        "ppt/presentation.xml": f'<p:presentation {P}><p:sldIdLst><p:sldId id="256" r:id="r2"/><p:sldId id="257" r:id="r1"/></p:sldIdLst></p:presentation>',
        "ppt/_rels/presentation.xml.rels": rels(r1=("slide", "slides/slide1.xml"), r2=("slide", "slides/slide2.xml")),
        "ppt/slides/slide1.xml": slide("Measure the distance"),
        "ppt/slides/slide2.xml": slide("Pin the harbour", "Then check the shadow"),
        "ppt/slides/_rels/slide2.xml.rels": rels(n=("notesSlide", "../notesSlides/notesSlide1.xml")),
        "ppt/notesSlides/notesSlide1.xml": slide("Ask who has used this before", "1"),
    })


def test_slides_come_in_the_order_they_are_shown_with_their_notes(tmp_path):
    assert read(tmp_path, "gis.pptx", deck()).splitlines() == [
        "[slide 1]", "Pin the harbour", "Then check the shadow", "Speaker notes:", "Ask who has used this before", "", "[slide 2]", "Measure the distance"]


@pytest.mark.parametrize("data", [
    b"not a zip", zipped({"other.xml": "<a/>"}), workbook(""), workbook('<row><c r="A1" t="s"><v>99</v></c></row>'), workbook("<row>"),
    workbook('<row><c r="A1" s="1"><v>1e300</v></c></row>'), workbook(ROWS)[:-400],
])
def test_a_damaged_or_empty_file_reads_as_nothing(tmp_path, data):
    assert read(tmp_path, "bad.xlsx", data) is None and read(tmp_path, "bad.pptx", data) is None


def test_a_small_file_that_unpacks_to_a_huge_one_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(office, "MAX_UNPACKED", 100_000)
    data = workbook(ROWS + "<row/>" * 50_000)
    assert len(data) < 20_000 and read(tmp_path, "bomb.xlsx", data) is None


def test_a_cell_far_to_the_right_does_not_make_a_mile_of_blanks(tmp_path):
    text = read(tmp_path, "far.xlsx", workbook('<row><c r="A1"><v>1</v></c><c r="XFD1"><v>2</v></c></row>'))
    assert len(text) < 80 and text.endswith("| 2")


def test_sheets_and_slides_can_be_added_to_a_chat():
    assert "Harbour board" in read_upload("log.xlsx", workbook(ROWS))[0] and "Pin the harbour" in read_upload("gis.pptx", deck())[0]


def test_the_file_brain_finds_them_but_leaves_a_file_with_a_text_copy_to_its_copy(home, tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "log.xlsx").write_bytes(workbook(ROWS))
    (vault / "gis.pptx").write_bytes(deck())
    (vault / "gis.pptx.md").write_text("Pin the harbour, tidied by hand.", encoding="utf-8")
    brain = FileIndex(home, FolderRegistry(home), vault=lambda: str(vault))
    assert {hit["path"] for hit in brain.search("harbour")} == {"log.xlsx", "gis.pptx.md"}
