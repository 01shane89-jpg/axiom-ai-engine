"""The development model: one living document that everyone in the room (room.py) works on.

The models can only propose. A proposal is a small, exact change (one section, old text, new text,
the reason), kept with the message it came in. Nothing changes until the owner keeps it, and the
owner can also edit the text directly. Each decision is recorded with who proposed it, why, and the
version before and after, and rejected ones stay on record so they aren't proposed again.

Text, decisions and earlier versions are one file, written in one go, so they can't disagree.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .fileio import atomic_write_json, is_link_or_junction, read_text_shared

START = "room-plan.md"  # the first version, read once: <data folder>/room-plan.md
MAX_PLAN_CHARS = 20_000
MAX_CHANGE_CHARS = 3000
MAX_PROPOSALS = 2  # in one answer
MAX_VERSIONS = 50
FIELDS = ("PROPOSE", "SECTION", "OLD", "NEW", "WHY")
FIELD = re.compile(rf"[\s>*`-]*({'|'.join(FIELDS)})\**:\**[ \t]?(.*)")
END = re.compile(r"[\s>*`-]*END[\s*`]*")
NOTHING = {"", "nothing", "none", "(nothing)", "(none)", "n/a", "-"}


class PlanError(ValueError):
    pass


def version(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def proposals_in(answer: str) -> tuple[str, list[dict[str, str]]]:
    """(the answer without its proposals, the proposals). A block that isn't whole stays in the text."""
    rest: list[str] = []
    found: list[dict[str, str]] = []
    block: dict[str, list[str]] = {}
    raw: list[str] = []
    field = ""

    def close() -> None:
        nonlocal block, raw, field
        whole = {name: "\n".join(lines).strip().strip("`").strip() for name, lines in block.items()}
        if whole.get("PROPOSE") and whole.get("SECTION") and whole.get("NEW") and whole.get("WHY") and len(found) < MAX_PROPOSALS:
            old = whole.get("OLD", "")
            found.append({"title": whole["PROPOSE"][:200], "section": whole["SECTION"].lstrip("# ").strip()[:200], "old": "" if old.lower() in NOTHING else old,
                          "new": whole["NEW"], "why": whole["WHY"][:1500]})
        else:
            rest.extend(raw)
        block, raw, field = {}, [], ""

    for line in answer.splitlines():
        start = FIELD.fullmatch(line)
        if start and start[1] == "PROPOSE":
            close()
        if start and (start[1] == "PROPOSE" or (block and start[1] not in block)):
            field = start[1]
            block[field] = [start[2]]
            raw.append(line)
        elif block and END.fullmatch(line):
            raw.append(line)
            close()
        elif block:
            block[field].append(line)
            raw.append(line)
        else:
            rest.append(line)
    close()
    return "\n".join(rest).strip(), found


def _section(text: str, name: str) -> tuple[int, int] | None:
    """Where the text under a heading starts and ends, sections below it included."""
    headings = [(found.start(), found.end(), len(found[1]), found[2].strip()) for found in re.finditer(r"(?m)^(#{1,4}) +(.+)$", text)]
    same = [index for index, heading in enumerate(headings) if heading[3].lower() == name.lower()]
    if len(same) != 1:
        return None
    _, start, level, _ = headings[same[0]]
    end = next((heading[0] for heading in headings[same[0] + 1:] if heading[2] <= level), len(text))
    return start, end


def changed(text: str, proposal: dict[str, str]) -> str:
    """The text with the change made, or a PlanError that says why it doesn't fit."""
    where = _section(text, proposal["section"])
    if where is None:
        raise PlanError(f"The development model has no single section called \"{proposal['section']}\".")
    start, end = where
    part, old, new = text[start:end], proposal["old"], proposal["new"]
    if len(new) > MAX_CHANGE_CHARS:
        raise PlanError(f"The new text is too long ({len(new):,} characters, the limit is {MAX_CHANGE_CHARS:,}).")
    if old and part.count(old) != 1:
        raise PlanError("The text it wants to replace isn't there word for word." if old not in part else "The text it wants to replace is there more than once.")
    part = part.replace(old, new) if old else f"{part.rstrip()}\n\n{new}\n\n"
    result = f"{text[:start]}{part}{text[end:]}".rstrip() + "\n"
    if len(result) > MAX_PLAN_CHARS:
        raise PlanError(f"The development model would get too long (the limit is {MAX_PLAN_CHARS:,} characters). Shorten something first.")
    return result


class DevelopmentPlan:
    def __init__(self, home: Path) -> None:
        self.path = home / "room-plan.json"
        self.start = home / START
        self._lock = threading.RLock()

    def load(self) -> dict[str, Any]:
        """{"text", "decisions", "versions"}. A file that can't be read is an error, never an empty
        plan: saving over it would lose the real one."""
        try:
            value = json.loads(read_text_shared(self.path))
            if isinstance(value, dict) and isinstance(value.get("text"), str):
                return {"decisions": [], "versions": [], **value}
        except FileNotFoundError:
            return {"text": self._first(), "decisions": [], "versions": []}
        except (OSError, ValueError):
            pass
        raise PlanError("The development model's file can't be read. It was left as it is.")

    def _first(self) -> str:
        try:
            text = "" if is_link_or_junction(self.start) else self.start.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            return ""
        return text if len(text) <= MAX_PLAN_CHARS else ""

    def _save(self, plan: dict[str, Any], text: str, by: str) -> None:
        before = plan["text"]
        if before and before != text:
            plan["versions"] = [*plan["versions"], {"until": datetime.now(timezone.utc).isoformat(), "changed_by": by, "version": version(before), "text": before}][-MAX_VERSIONS:]
        plan["text"] = text
        atomic_write_json(self.path, plan)

    def edit(self, text: str, seen: str) -> dict[str, Any]:
        """The owner's own edit. ``seen`` is the version they started from."""
        text = str(text or "").replace("\r\n", "\n").strip() + "\n"
        if len(text) > MAX_PLAN_CHARS:
            raise PlanError(f"Keep it under {MAX_PLAN_CHARS:,} characters.")
        with self._lock:
            plan = self.load()
            if version(plan["text"]) != seen:
                raise PlanError("The development model changed since you opened it. Copy your text, open it again, and add your change.")
            self._save(plan, text, "the owner's edit")
            return plan

    def problem(self, proposal: dict[str, str]) -> str:
        """Why it can't be kept as it stands, or ''."""
        try:
            changed(self.load()["text"], proposal)
        except PlanError as error:
            return str(error)
        return ""

    def decide(self, proposal: dict[str, Any], *, room: str, by: str, keep: bool, reason: str) -> str:
        """The owner keeps or rejects one proposal. Returns its state, also when it was decided
        before: a second tap, or a retry after a crash, changes nothing."""
        with self._lock:
            plan = self.load()
            earlier = next((item for item in plan["decisions"] if item["id"] == proposal["id"]), None)
            if earlier:
                return earlier["state"]
            text = changed(plan["text"], proposal) if keep else plan["text"]
            state = "kept" if keep else "rejected"
            plan["decisions"].append({**{key: proposal[key] for key in ("id", "title", "section", "old", "new", "why")}, "state": state, "proposed_by": by, "decided_by": "Owner",
                                      "at": datetime.now(timezone.utc).isoformat(), "reason": reason, "room": room, "before": version(plan["text"]), "after": version(text)})
            self._save(plan, text, f"proposal {proposal['id']}")
            return state

    def decisions(self, plan: dict[str, Any]) -> str:
        """All of them as text, newest first, for looking up."""
        parts = []
        for item in reversed(plan["decisions"]):
            lines = [f"## {item['state'].capitalize()}: {item['title']}", f"{item['at'][:10]}, proposed by {item['proposed_by']} in rooms/{item['room']}, for the section \"{item['section']}\"."]
            lines += [f"Why it was proposed: {item['why']}"] + ([f"The owner's reason: {item['reason']}"] if item["reason"] else [])
            lines += ([f"Old text: {item['old']}"] if item["old"] else []) + [f"New text: {item['new']}"]
            parts.append("\n".join(lines))
        return "# What the owner decided about proposed changes to the development model\n\n" + "\n\n".join(parts) + "\n"

    def for_seats(self, limit: int) -> dict[str, Any]:
        """What each seat gets with every question: the text as it is now, and the newest decisions."""
        plan = self.load()
        text = plan["text"]
        if len(text) > limit:
            text = text[:limit] + "\n[...the rest was left out: OPEN plan/Development model.md]"
        decided = [f"{item['at'][:10]} {item['state']}: {item['title']}{' (' + item['reason'] + ')' if item['reason'] else ''}"[:200] for item in plan["decisions"][-12:]]
        return {"text": text, "decided": decided}
