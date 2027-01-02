"""Text out of Excel (.xlsx, .xlsm) and PowerPoint (.pptx) files, with the standard library only.

Both are zips of XML. The files are untrusted: how much a file may unpack to is capped, so a small file
can't fill the memory, and anything damaged or unexpected reads as None. Nothing in a file is run: a
formula gives the result Excel saved with it.
"""

from __future__ import annotations

import posixpath
import re
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterator
from xml.etree import ElementTree

MAX_UNPACKED = 50 * 1024 * 1024
MAX_CHARS = 2_000_000
MAX_GAP = 10  # empty cells kept between two filled ones, so columns still line up

_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_DRAW = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_SLIDE = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_LINK = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_BROKEN = (zipfile.BadZipFile, KeyError, IndexError, ElementTree.ParseError, OSError, ValueError, OverflowError,
           NotImplementedError, RuntimeError, EOFError)  # the last three: unknown packing, a password, a cut-off file


class _Parts:
    """The XML parts of one file, within one limit on what they unpack to together."""

    def __init__(self, archive: zipfile.ZipFile) -> None:
        self.archive = archive
        self.names = set(archive.namelist())
        self.left = MAX_UNPACKED

    def xml(self, name: str) -> ElementTree.Element:
        with self.archive.open(name) as stream:
            data = stream.read(self.left + 1)  # not the size the file claims: that can be a lie
        self.left -= len(data)
        if self.left < 0:
            raise ValueError("unpacks to too much")
        return ElementTree.fromstring(data)

    def links(self, name: str) -> dict[str, tuple[str, str]]:
        """id -> (kind, part) for what a part points to inside the file."""
        folder, base = posixpath.split(name)
        rels = f"{folder}/_rels/{base}.rels"
        if rels not in self.names:
            return {}
        found = {}
        for item in self.xml(rels):
            if item.get("TargetMode") != "External":
                target = item.get("Target", "")
                part = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(folder, target))
                found[item.get("Id", "")] = (item.get("Type", "").rsplit("/", 1)[-1], part)
        return found


def sheets(path: Path) -> str | None:
    """Each sheet under a [sheet Name] line, one row per line, cells parted by " | "."""
    try:
        with zipfile.ZipFile(path) as archive:
            return _workbook(_Parts(archive))
    except _BROKEN:
        return None


def _workbook(parts: _Parts) -> str | None:
    book = parts.xml("xl/workbook.xml")
    links = parts.links("xl/workbook.xml")
    shared = []
    if "xl/sharedStrings.xml" in parts.names:
        shared = [_words(item) for item in parts.xml("xl/sharedStrings.xml").findall(f"{_MAIN}si")]
    dates = _date_styles(parts)
    settings = book.find(f"{_MAIN}workbookPr")
    epoch = datetime(1904, 1, 1) if settings is not None and settings.get("date1904") in ("1", "true") else datetime(1899, 12, 30)
    out: list[str] = []
    size = 0
    for sheet in book.iter(f"{_MAIN}sheet"):
        kind, part = links.get(sheet.get(_LINK, ""), ("", ""))
        if kind != "worksheet" or part not in parts.names:
            continue
        title = f"[sheet {_line(sheet.get('name', ''))}{' (hidden)' if sheet.get('state', 'visible') != 'visible' else ''}]"
        for row in _rows(parts.xml(part), shared, dates, epoch):
            if title:  # an empty sheet isn't named
                out.append(title)
                title = ""
            out.append(row)
            size += len(row) + 1
            if size > MAX_CHARS:
                return "\n".join(out)
        if not title:
            out.append("")
    return "\n".join(out).strip() or None


def _rows(sheet: ElementTree.Element, shared: list[str], dates: set[int], epoch: datetime) -> Iterator[str]:
    for row in sheet.iter(f"{_MAIN}row"):
        cells: list[str] = []
        last = 0
        for cell in row.findall(f"{_MAIN}c"):
            column = _column(cell.get("r", "")) or last + 1
            value = _cell(cell, shared, dates, epoch)
            if not value:
                continue
            if cells:
                cells.extend([""] * min(max(0, column - last - 1), MAX_GAP))
            cells.append(value)
            last = column
        if cells:
            yield " | ".join(cells)


def _cell(cell: ElementTree.Element, shared: list[str], dates: set[int], epoch: datetime) -> str:
    kind = cell.get("t", "n")
    if kind == "inlineStr":
        inside = cell.find(f"{_MAIN}is")
        return _line(_words(inside)) if inside is not None else ""
    raw = cell.findtext(f"{_MAIN}v") or ""
    if not raw:
        return ""
    if kind == "s":
        return _line(shared[int(raw)])
    if kind == "b":
        return "TRUE" if raw == "1" else "FALSE"
    if kind == "n" and int(cell.get("s", "0")) in dates:
        return _date(float(raw), epoch)
    if kind == "n":
        try:
            return f"{float(raw):.15g}" if "." in raw else raw  # 0.1, not the 0.10000000000000001 in the file
        except ValueError:
            return _line(raw)
    return _line(raw)


def _date(days: float, epoch: datetime) -> str:
    """Excel keeps dates as a count of days. Without this, 2 Jan 2027 would read as 46389."""
    moment = epoch + timedelta(seconds=round(days * 86400))
    if 0 <= days < 1:
        return f"{moment:%H:%M}"
    return f"{moment:%Y-%m-%d}" if days == int(days) else f"{moment:%Y-%m-%d %H:%M}"


def _date_styles(parts: _Parts) -> set[int]:
    """Which cell styles show a number as a date or time."""
    if "xl/styles.xml" not in parts.names:
        return set()
    styles = parts.xml("xl/styles.xml")
    formats = set(range(14, 23)) | set(range(45, 48))  # Excel's built-in ones
    for item in styles.iter(f"{_MAIN}numFmt"):
        code = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]', "", item.get("formatCode", "")).lower()
        if re.search(r"[ymdhs]", code):
            formats.add(int(item.get("numFmtId", "0")))
    used = styles.find(f"{_MAIN}cellXfs")
    return set() if used is None else {number for number, item in enumerate(used) if int(item.get("numFmtId", "0")) in formats}


def _column(reference: str) -> int:
    """C7 -> 3."""
    number = 0
    for letter in re.match(r"[A-Z]{0,3}", reference).group():  # type: ignore[union-attr]
        number = number * 26 + ord(letter) - 64
    return number


def _words(item: ElementTree.Element) -> str:
    """The text of a cell, without the pronunciation hints some languages keep beside it."""
    runs = [item.find(f"{_MAIN}t"), *(run.find(f"{_MAIN}t") for run in item.findall(f"{_MAIN}r"))]
    return "".join(run.text or "" for run in runs if run is not None)


def _line(text: str) -> str:
    return " ".join(text.split())


def slides(path: Path) -> str | None:
    """Each slide under a [slide N] line, in the order they are shown, with its speaker notes."""
    try:
        with zipfile.ZipFile(path) as archive:
            return _deck(_Parts(archive))
    except _BROKEN:
        return None


def _deck(parts: _Parts) -> str | None:
    links = parts.links("ppt/presentation.xml")
    out: list[str] = []
    size, filled = 0, False
    for number, item in enumerate(parts.xml("ppt/presentation.xml").iter(f"{_SLIDE}sldId"), 1):
        part = links.get(item.get(_LINK, ""), ("", ""))[1]
        if part not in parts.names:
            continue
        lines = _paragraphs(parts.xml(part))
        for kind, notes in parts.links(part).values():
            if kind == "notesSlide" and notes in parts.names:
                said = [line for line in _paragraphs(parts.xml(notes)) if not line.isdigit()]  # the slide number is in there too
                if said:
                    lines += ["Speaker notes:", *said]
        filled = filled or bool(lines)
        out += [f"[slide {number}]", *lines, ""]
        size += sum(len(line) + 1 for line in lines)
        if size > MAX_CHARS:
            break
    return "\n".join(out).strip() if filled else None


def _paragraphs(part: ElementTree.Element) -> list[str]:
    found = []
    for paragraph in part.iter(f"{_DRAW}p"):
        text = _line("".join(" " if node.tag == f"{_DRAW}br" else node.text or "" for node in paragraph.iter() if node.tag in (f"{_DRAW}t", f"{_DRAW}br")))
        if text:
            found.append(text)
    return found
