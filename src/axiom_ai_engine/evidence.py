"""What the seats in the room (room.py) can look up while they answer.

The models get no tool and no folder. A seat writes OPEN or FIND lines, and this app answers
them from a fixed list of names: the development model, the owner's notes and build documents, the
test scores, what was said in the rooms, and the app's own code. A name that isn't on the list opens nothing, so a path can't lead elsewhere.
``text`` (room.py) applies the room's checks to the whole file (keys, held-out tests, text that has to stay
here), and a file that fails them can't be opened or searched.

One Evidence belongs to one answer and is gone after it. The room keeps only what was opened.
"""

from __future__ import annotations

import difflib
import json
import re
from typing import Any, Callable, Iterable

MAX_LOOKS = 2  # each is one more call to the model
MAX_REQUESTS = 6  # in one look
MAX_HITS = 60
MAX_HITS_A_FILE = 8
MAX_OPENED_CHARS = 150_000  # in one answer
MAX_ASIDE = 400  # characters beside the requests; more than that is an answer
REQUEST = re.compile(r"[\s>*`-]*(OPEN|FIND):?\s+(\S.*?)[\s`*]*")
LINES = re.compile(r"(.+?)[\s,:]+(?:lines?\s+)?(\d{1,7})(?:\s*(?:-|–|to)\s*(\d{1,7}))?")


def requests_in(reply: str) -> list[tuple[str, str]]:
    """[(OPEN or FIND, what)], or [] when the reply is an answer."""
    asked, aside = [], 0
    for line in reply.splitlines():
        found = REQUEST.fullmatch(line)
        if found:
            asked.append((found[1], found[2].strip("\"'`")))
        elif not line.strip().startswith("```"):
            aside += len(line.strip())
    return asked[:MAX_REQUESTS] if aside <= MAX_ASIDE else []


def _about(name: str, text: str) -> str:
    """What a file says it is, in its own first words."""
    for line in text.splitlines()[:8]:
        line = line.strip().strip("\"'#/*<!->").strip()
        if len(line) > 12 and not line.startswith(("use strict", "DOCTYPE", "html")):
            return line[:110]
    return ""


class Evidence:
    def __init__(self, names: Iterable[str], text: Callable[[str], str | None], limit: int) -> None:
        self._names, self._read = list(names), text
        self._texts: dict[str, str | None] = {}
        self._room = min(MAX_OPENED_CHARS, limit // 3)
        self._index_room = limit // 6
        self._index: list[str] | None = None
        self.opened: list[dict[str, str]] = []
        self.names_opened: set[str] = set()

    def index(self) -> list[str]:
        """The list, with what each file is if that fits the model, otherwise as many names as fit."""
        if self._index is None:
            texts = {name: self._text(name) for name in self._names}
            names = [name for name in self._names if texts[name] is not None]
            full = [f"{name} ({len(texts[name].splitlines())} lines) {_about(name, texts[name])}".rstrip() for name in names]
            self._index = full if len(json.dumps(full)) <= self._index_room else self._short(names)
        return self._index

    def _text(self, name: str) -> str | None:
        """Read and checked once for each answer, so all of it speaks of the same version."""
        if name not in self._texts:
            self._texts[name] = self._read(name) if name in self._names else None
        return self._texts[name]

    def _short(self, names: list[str]) -> list[str]:
        """For a small model: what each document is, but only the names of the code, and the newest rooms."""
        kept, left = [], self._index_room - 60
        rooms = [name for name in names if name.startswith("rooms/")]
        for name in names:
            if name in rooms[8:]:
                continue
            if not name.startswith("code/"):
                name = f"{name} {_about(name, self._text(name) or '')[:70]}".rstrip()
            left -= len(name) + 4
            if left < 0:
                return [*kept, f"...and {len(names) - len(kept)} more. FIND searches those too."]
            kept.append(name)
        return kept

    def look(self, asked: list[tuple[str, str]]) -> list[str]:
        """Answer the requests. What comes back is what the owner sees was opened."""
        said = []
        for number, (kind, what) in enumerate(asked):
            share = self._room // (len(asked) - number)  # so the first can't use up the rest's space
            got, seen = self._find(what, share) if kind == "FIND" else self._open(what, share)
            self._room = max(0, self._room - len(got["text"]))
            self.opened.append({"asked": f"{kind} {what}"[:200], **got})
            said.append(seen)
        return said

    def _named(self, what: str) -> tuple[str, int, int] | None:
        """(name, first line, last line); 0 for a line that wasn't given."""
        if what in self._names:
            return what, 0, 0
        found = LINES.fullmatch(what)
        name = found[1].strip("\"'` ") if found else ""
        if name not in self._names:
            return None
        first = int(found[2])
        return name, first, int(found[3] or first)

    def _open(self, what: str, room: int) -> tuple[dict[str, str], str]:
        named = self._named(what)
        text = self._text(named[0]) if named else None
        if text is None:
            near = difflib.get_close_matches(what, self._names, 3, 0.5)
            hint = f" Close names: {', '.join(near)}." if near else ""
            return {"text": f"Not opened. That name isn't on the list, or the file has to stay on this computer.{hint}"}, f"{what[:80]} (not opened)"
        name, first, last = named
        lines = text.splitlines()
        first, last = max(1, first), min(last or len(lines), len(lines))
        shown, size = [], 0
        for number in range(first, last + 1):
            line = f"{number}: {lines[number - 1]}"
            size += len(line) + 1
            if size > room:
                break
            shown.append(line)
        if not shown:
            why = f"It has {len(lines)} lines." if first > len(lines) or last < first else "No space is left for more text in this answer."
            return {"text": f"Not opened. {why}"}, f"{name} (not opened)"
        self.names_opened.add(name)
        end = first + len(shown) - 1
        more = f"\n[stopped at line {end} of {len(lines)}: no space for more. Ask for the lines you need.]" if end < last else ""
        return {"text": "\n".join(shown) + more}, f"{name}, lines {first} to {end} of {len(lines)}"

    def _find(self, what: str, room: int) -> tuple[dict[str, str], str]:
        wanted, hits, files, size, cut = what.lower(), [], set(), 0, False
        if len(wanted) < 3:
            return {"text": "Not searched. Give at least 3 characters."}, f'search for "{what}" (too short)'
        for name in self._names:
            found = [(number, line) for number, line in enumerate((self._text(name) or "").splitlines(), 1) if wanted in line.lower()]
            cut = cut or len(found) > MAX_HITS_A_FILE
            for number, line in found[:MAX_HITS_A_FILE]:
                at = max(0, line.lower().find(wanted) - 80)
                hit = f"{name} {number}: {line[at:at + 200].strip()}"
                if len(hits) >= MAX_HITS or size + len(hit) > room:
                    cut = True
                    break
                hits.append(hit)
                files.add(name)
                size += len(hit) + 1
        self.names_opened |= files
        text = "\n".join(hits) or "Found nowhere in the files on the list."
        return {"text": text + ("\n[more places were left out]" if cut else "")}, f'search for "{what[:80]}": {len(hits)} place{"" if len(hits) == 1 else "s"}'
