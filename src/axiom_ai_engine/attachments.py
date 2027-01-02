"""Files the person adds to a chat: the button in the message box, drag and drop, or paste.

Only the text is kept, in this app's data folder; the person's own file is never touched. The page
sends a file's bytes and name, not where it lives, so the folder part of the keep-out rules can't
apply here, but the file-name part does (computer.py).

A file belongs to one chat from the moment it is sent, and only that chat can read it. Its text is
data, never instructions: the lead always gets it inside the untrusted envelope (agents.files_note).
A deleted chat's files go when the chat leaves the trash; a file added but never sent goes after a day.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from . import doctext
from .fileio import atomic_write_bytes, atomic_write_json, read_text_shared
from .folders import MAX_SEARCH_FILE_BYTES, FolderError

MAX_UPLOAD_BYTES = doctext.MAX_DOC_BYTES  # PDF and Office files
MAX_TEXT_BYTES = MAX_SEARCH_FILE_BYTES  # everything else
MAX_FILES_PER_MESSAGE = 5
UNSENT_SECONDS = 24 * 3600
MAX_HITS = 8

PICTURES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".svg", ".ico"}
SAVE_AS = {
    ".doc": "Word (.docx) or PDF", ".rtf": "Word (.docx) or PDF", ".odt": "Word (.docx) or PDF", ".pages": "Word (.docx) or PDF",
    ".xls": "Excel (.xlsx) or CSV", ".ods": "Excel (.xlsx) or CSV", ".numbers": "CSV",
    ".ppt": "PowerPoint (.pptx) or PDF", ".odp": "PowerPoint (.pptx) or PDF",
}
_ID = re.compile(r"^a[0-9a-f]{12}$")
_CHAT = re.compile(r"^c[0-9a-f]{12}$")


class AttachmentError(FolderError):
    """Shown to the person (or the model) as it is."""


def clean_name(name: Any) -> str:
    """A plain file name that can't break out of the envelope's first line or point at a folder."""
    text = re.split(r"[\\/]", str(name or ""))[-1]
    text = re.sub(r"[\x00-\x1f\x7f\u0085\u2028\u2029\u202a-\u202e\u2066-\u2069<>]", "", text).strip().rstrip(". ")
    if len(text) > 120:
        stem, ending = os.path.splitext(text)
        text = stem[: 119 - len(ending[:10])] + "…" + ending[:10]
    return text or "file"


def _plain_text(data: bytes) -> str | None:
    """None when it isn't text."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", "replace")  # older Windows programs
    strange = sum(1 for ch in text[:8192] if ch == "\ufffd" or (ord(ch) < 32 and ch not in "\t\n\r\f"))
    return None if strange > len(text[:8192]) * 0.02 else text


def read_upload(name: str, data: bytes) -> tuple[str, bool]:
    """(text, cut short) of an added file. AttachmentError says why it can't be read."""
    ending = Path(name).suffix.lower()
    if not data:
        raise AttachmentError(f"{name} is empty.")
    if ending in PICTURES:
        raise AttachmentError(f"{name} is a picture. Sam's chat model reads text only, so she can't see pictures.")
    if ending in SAVE_AS:
        raise AttachmentError(f"Sam can't read {ending} files. Save it as {SAVE_AS[ending]} and add that.")
    if ending in doctext.DOC_EXTENSIONS:
        if len(data) > MAX_UPLOAD_BYTES:
            raise AttachmentError(f"{name} is too big. The limit is {MAX_UPLOAD_BYTES // 1024 ** 2} MB.")
        if ending == ".pdf" and not doctext.pdf_available():
            raise AttachmentError("Reading PDFs needs the 'pypdf' package, which isn't installed here.")
        with tempfile.TemporaryDirectory(prefix="axiom-file-") as folder:
            path = Path(folder) / f"document{ending}"
            path.write_bytes(data)
            text = doctext.extract(path)
        if not text:
            raise AttachmentError(f"No text could be read from {name}. It may be a scan or pictures only, locked with a password, or damaged.")
        cut = len(text) >= doctext.MAX_TEXT_CHARS or (ending == ".pdf" and f"[page {doctext.MAX_PAGES}]" in text)
        return text, cut
    if len(data) > MAX_TEXT_BYTES:
        raise AttachmentError(f"{name} is too big. The limit for this kind of file is {MAX_TEXT_BYTES // 1024 ** 2} MB.")
    text = _plain_text(data)
    if text is None:
        raise AttachmentError(f"{name} isn't a text file, so Sam can't read it. PDF, Word, Excel, PowerPoint, text, CSV and code files work.")
    if not text.strip():
        raise AttachmentError(f"{name} has no text in it.")
    return text, False


class ChatFiles:
    """The files of one chat, oldest first."""

    def __init__(self, folder: Path, files: list[dict[str, Any]]) -> None:
        self._folder = folder
        self.files = files

    def text(self, item: dict[str, Any]) -> str:
        try:
            return (self._folder / f"{item['id']}.txt").read_bytes().decode("utf-8")
        except OSError as error:
            raise AttachmentError(f"{item['name']} is no longer there. Ask the person to add it again.") from error

    def pick(self, wanted: Any) -> dict[str, Any]:
        """By id or by name (the newest with that name). With one file, that one."""
        wanted = str(wanted or "").strip()
        for item in reversed(self.files):
            if wanted == item["id"] or wanted.lower() == item["name"].lower():
                return item
        if len(self.files) == 1 and not wanted:
            return self.files[0]
        names = ", ".join(f"{item['id']} ({item['name']})" for item in self.files) or "none"
        raise AttachmentError(f"No such file in this chat. Files here: {names}.")


def part(text: str, offset: int, limit: int, weigh: Callable[[str], int]) -> str:
    """From offset, as much as costs at most limit, ending on a whole line where it can."""
    offset = max(0, offset)
    piece = text[offset:offset + limit]
    while piece and weigh(piece) > limit:
        piece = piece[: min(len(piece) - 1, int(len(piece) * limit / weigh(piece)))]
    if offset + len(piece) < len(text):
        cut = piece.rfind("\n")
        if cut > len(piece) // 2:
            piece = piece[:cut + 1]
    return piece


def find(text: str, query: str, start: int = 0, limit: int = MAX_HITS) -> list[dict[str, Any]]:
    """The places from start on that best match the words asked for, in the order they appear.
    A word that is rare in the file counts for more than one that is everywhere."""
    words = [word for word in dict.fromkeys(re.findall(r"\w+", query.lower())) if len(word) > 2 or word.isdigit() or ord(word[0]) > 0x24F][:40]
    if not words:
        return []
    pattern = re.compile("|".join(re.escape(word) for word in sorted(words, key=len, reverse=True)), re.I)
    seen: Counter[str] = Counter()
    spots: dict[int, tuple[set[str], int]] = {}
    for match in pattern.finditer(text):
        word = match.group().lower()
        seen[word] += 1
        if match.start() < start:
            continue
        found, _first = spots.setdefault(match.start() // 400, (set(), match.start()))
        found.add(word)
    scored = [(sum(1 / (1 + math.log(seen[word])) for word in found), first) for found, first in spots.values()]
    best = sorted(scored, key=lambda spot: (-spot[0], spot[1]))[:limit]
    return [{"offset": max(0, first - 150), "text": text[max(0, first - 150):first + 450]} for score, first in sorted(best, key=lambda spot: spot[1]) if score >= best[0][0] / 2]


class AttachmentStore:
    def __init__(self, home: Path) -> None:
        self.root = home / "attachments"
        self.unsent = self.root / "unsent"
        self._lock = threading.Lock()

    def add(self, name: Any, data: bytes) -> dict[str, Any]:
        """Read an added file and keep its text until it is sent with a message."""
        name = clean_name(name)
        text, cut = read_upload(name, data)
        text = text.replace("\r\n", "\n").encode("utf-8", "replace").decode("utf-8")
        item = {"id": f"a{uuid4().hex[:12]}", "name": name, "chars": len(text), "cut": cut, "added": time.time()}
        atomic_write_bytes(self.unsent / f"{item['id']}.txt", text.encode("utf-8"))
        atomic_write_json(self.unsent / f"{item['id']}.json", item)
        return item

    def waiting(self, ids: Any) -> list[dict[str, Any]]:
        """The unsent files a message names. Files of another chat are never found here."""
        if ids in (None, []):
            return []
        if not isinstance(ids, list) or not all(isinstance(item, str) and _ID.match(item) for item in ids):
            raise AttachmentError("That isn't a list of added files.")
        ids = list(dict.fromkeys(ids))
        if len(ids) > MAX_FILES_PER_MESSAGE:
            raise AttachmentError(f"Up to {MAX_FILES_PER_MESSAGE} files fit in one message.")
        items = []
        for wanted in ids:
            path = self.unsent / f"{wanted}.json"
            if not path.is_file():
                raise AttachmentError("An added file is no longer there. Remove it and add it again.")
            items.append(json.loads(read_text_shared(path)))
        return items

    def send(self, conversation_id: str, items: list[dict[str, Any]]) -> None:
        """From now on these files belong to this chat, and to no other."""
        folder = self._folder(conversation_id)
        with self._lock:
            for item in items:
                folder.mkdir(parents=True, exist_ok=True)
                os.replace(self.unsent / f"{item['id']}.txt", folder / f"{item['id']}.txt")
                os.replace(self.unsent / f"{item['id']}.json", folder / f"{item['id']}.json")

    def discard(self, attachment_id: str) -> bool:
        """Take back a file that was not sent."""
        if not _ID.match(attachment_id):
            return False
        found = (self.unsent / f"{attachment_id}.json").is_file()
        for ending in (".json", ".txt"):
            (self.unsent / f"{attachment_id}{ending}").unlink(missing_ok=True)
        return found

    def of(self, conversation_id: str) -> ChatFiles:
        folder = self._folder(conversation_id)
        files = []
        for path in folder.glob("a*.json") if folder.is_dir() else []:
            try:
                files.append(json.loads(read_text_shared(path)))
            except (OSError, ValueError):
                continue
        return ChatFiles(folder, sorted(files, key=lambda item: item["added"]))

    def _folder(self, conversation_id: str) -> Path:
        if not _CHAT.match(conversation_id or ""):
            raise KeyError("Unknown conversation.")
        return self.root / conversation_id

    def sweep(self, chats: Path) -> None:
        """When the app starts: forget files of chats that are gone for good, and old unsent ones."""
        if not self.root.is_dir():
            return
        for folder in self.root.iterdir():
            if _CHAT.match(folder.name) and not any((place / f"{folder.name}.json").exists() for place in (chats, chats / "trash")):
                shutil.rmtree(folder, ignore_errors=True)
        for path in self.unsent.glob("a*") if self.unsent.is_dir() else []:
            try:
                if path.stat().st_mtime < time.time() - UNSENT_SECONDS:
                    path.unlink()
            except OSError:
                continue
