"""Conversations and the projects that group them, saved on this computer only."""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from .fileio import atomic_write_json, read_text_shared

_ID = re.compile(r"^c[0-9a-f]{12}$")
_PROJECT_ID = re.compile(r"^p[0-9a-f]{10}$")
MAX_TITLE = 120
MAX_MEMORY = 2000
MAX_FACT = 300


def clean_memory(value: Any) -> str:
    """A memory note: plain lines, at most MAX_MEMORY characters (oldest lines go first)."""
    lines = [" ".join(line.split()) for line in str(value or "").replace("\r", "").split("\n")]
    lines = [line for line in lines if line]
    while lines and len("\n".join(lines)) > MAX_MEMORY:
        lines.pop(0)
    return "\n".join(lines)


def add_fact(memory: str, fact: Any) -> str:
    """Add one remembered fact as a line, unless it is already there."""
    line = " ".join(str(fact or "").split())
    if not line:
        raise ValueError("Say what to remember.")
    if len(line) > MAX_FACT:
        raise ValueError(f"Keep one fact under {MAX_FACT} characters.")
    line = line if line.startswith("- ") else f"- {line}"
    lines = memory.split("\n") if memory else []
    if line.casefold() not in (item.casefold() for item in lines):
        lines.append(line)
    return clean_memory("\n".join(lines))


VAULT_NOTE = "Axiom Memory.md"
VAULT_HEADER = "---\ntags: [axiom-memory]\n---\n# Axiom Memory\n\nFacts the Axiom AI Engine keeps for every chat. Edit freely: one fact per line. Link people and topics with [[Note name]] so it can pull those notes in too.\n\n"


class MemoryStore:
    """Facts kept for every chat ("All chats" memory).

    Without a vault they live in memory.txt in the engine's data folder. With an
    Obsidian vault set, they live in the note "Axiom Memory.md" in that vault, so the
    person can read and edit them in Obsidian (and on their phone if the vault syncs).
    """

    def __init__(self, home: Path, vault: Callable[[], str] | None = None) -> None:
        self.local = home / "memory.txt"
        self._vault = vault or (lambda: "")
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        vault = self._vault()
        if vault and Path(vault).is_dir():
            return Path(vault) / VAULT_NOTE
        return self.local

    def _read(self, path: Path) -> str:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return ""
        if path.name == VAULT_NOTE:
            text = _strip_note(text)
        return clean_memory(text)

    def load(self) -> str:
        path = self.path
        if path != self.local and not path.exists():
            # First time with a vault: the facts kept so far move into the note.
            local = self._read(self.local)
            if local:
                with self._lock:
                    self._write(path, local)
            return local
        return self._read(path)

    def _write(self, path: Path, text: str) -> None:
        if path.name == VAULT_NOTE:
            body = VAULT_HEADER + (text + "\n" if text else "")
        else:
            body = text + ("\n" if text else "")
        path.write_text(body, encoding="utf-8")

    def save(self, text: Any) -> str:
        text = clean_memory(text)
        with self._lock:
            self._write(self.path, text)
        return text

    def merge(self, text: Any) -> str:
        """Add each line not already kept (used when a vault is first chosen, so neither
        the vault's note nor the facts kept so far are lost)."""
        current = self.load()
        with self._lock:
            for line in clean_memory(text).split("\n"):
                if line:
                    try:
                        current = add_fact(current, line)
                    except ValueError:
                        continue
            self._write(self.path, current)
        return current

    def add(self, fact: Any) -> str:
        current = self.load()
        with self._lock:
            text = add_fact(current, fact)
            self._write(self.path, text)
        return text


MAX_RULES = 6000


def read_rules(vault: str, note: str) -> str:
    """The text of the rules note in the vault, without its frontmatter. Empty when there
    is no vault, no such note, or it can't be read. Longer notes are cut at MAX_RULES."""
    if not vault or not note:
        return ""
    folder = Path(vault)
    path = folder / note
    try:
        if path.is_symlink() or not path.is_file() or path.resolve().parent != folder.resolve():
            return ""
        text = path.read_text(encoding="utf-8").replace("\r", "")
    except (OSError, UnicodeDecodeError):
        return ""
    lines = text.split("\n")
    if lines and lines[0].strip() == "---":
        end = next((index for index in range(1, len(lines)) if lines[index].strip() == "---"), None)
        if end is not None:
            lines = lines[end + 1:]
    text = "\n".join(lines).strip()
    return text[:MAX_RULES]


def _strip_note(text: str) -> str:
    """The facts in an Obsidian note: no frontmatter, headings or the intro line."""
    lines = text.replace("\r", "").split("\n")
    if lines and lines[0].strip() == "---":
        end = next((index for index in range(1, len(lines)) if lines[index].strip() == "---"), None)
        if end is not None:
            lines = lines[end + 1:]
    kept = [line for line in lines if line.strip() and not line.lstrip().startswith("#") and not line.startswith("Facts the Axiom AI Engine keeps")]
    return "\n".join(kept)


def clean_name(value: Any, what: str) -> str:
    """A chat title or project name: one line, not empty, not too long."""
    text = " ".join(str(value or "").split())
    if not text:
        raise ValueError(f"Give the {what} a name.")
    if len(text) > MAX_TITLE:
        raise ValueError(f"Keep the {what} name under {MAX_TITLE} characters.")
    return text


TRASH_DAYS = 30
CHAT_FLAGS = ("pinned", "unread", "archived")


class ConversationStore:
    """Chats, one JSON file each. Deleting moves a chat to trash/ so it can be undone;
    the trash is emptied of chats deleted more than TRASH_DAYS ago when the app starts."""

    def __init__(self, home: Path) -> None:
        self.root = home / "conversations"
        self.root.mkdir(parents=True, exist_ok=True)
        self.trash = self.root / "trash"
        self._lock = threading.Lock()
        self._empty_old_trash()

    def _empty_old_trash(self) -> None:
        if not self.trash.is_dir():
            return
        cutoff = datetime.now(timezone.utc).timestamp() - TRASH_DAYS * 86400
        for path in self.trash.glob("c*.json"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
            except OSError:
                continue

    def _path(self, conversation_id: str) -> Path:
        if not _ID.match(conversation_id or ""):
            raise KeyError("Unknown conversation.")
        return self.root / f"{conversation_id}.json"

    def create(self, title: str = "New chat", project_id: str | None = None, *, safe: bool = False, osap: bool = False) -> dict[str, Any]:
        """safe=True: a chat started while the app was locked. It stays in safe mode for good
        (see guard.py); nothing in the page can turn that off.
        osap=True: a chat from the panel in the OSAP desktop program (panel.py). What is open
        there can be sent to it, so it is private from its first word, also for good."""
        now = datetime.now(timezone.utc).isoformat()
        conversation = {"id": f"c{uuid4().hex[:12]}", "title": title, "created_at": now, "updated_at": now, "project_id": project_id, "turns": [], "history": []}
        if safe:
            conversation["safe"] = True
        if osap:
            conversation.update(osap=True, private=True, section="OSAP")
        with self._lock:
            atomic_write_json(self._path(conversation["id"]), conversation)
        return conversation

    def get(self, conversation_id: str) -> dict[str, Any]:
        path = self._path(conversation_id)
        if not path.is_file():
            raise KeyError("Unknown conversation.")
        return json.loads(read_text_shared(path))

    def list(self) -> list[dict[str, Any]]:
        items = []
        for path in self.root.glob("c*.json"):
            try:
                data = json.loads(read_text_shared(path))
            except (OSError, json.JSONDecodeError):
                continue
            item = {"id": data["id"], "title": data.get("title", "Chat"), "updated_at": data.get("updated_at", ""), "project_id": data.get("project_id"), "section": data.get("section") or None, "safe": bool(data.get("safe"))}
            item.update({flag: bool(data.get(flag)) for flag in CHAT_FLAGS})
            items.append(item)
        return sorted(items, key=lambda item: item["updated_at"], reverse=True)

    def save_turn(self, conversation_id: str, turn: dict[str, Any], history: list[dict[str, Any]], *, private: bool = False, packets: bool = False, course: Any = ...) -> None:
        """private: this chat holds something from her own website (agents.PRIVATE_TOOLS). It
        stays private for good; nothing in the page can turn that off.
        packets: this chat has read recorded network traffic (agents.PACKETS_REFUSAL), also for good.
        course: the course this chat is teaching from now on (courses.py), None = none; left out = no change."""
        with self._lock:
            conversation = self.get(conversation_id)
            conversation["turns"].append(turn)
            conversation["history"] = history
            if private:
                conversation["private"] = True
            if packets:
                conversation["packets"] = True
            if course is not ...:
                conversation["course"] = course
            if not conversation.get("title_set") and conversation.get("title") in ("New chat", "") and turn.get("user"):
                conversation["title"] = turn["user"].strip().splitlines()[0][:60] or "Chat"
            conversation["updated_at"] = datetime.now(timezone.utc).isoformat()
            atomic_write_json(self._path(conversation_id), conversation)

    def set_course(self, conversation_id: str, course: dict[str, Any], title: str) -> dict[str, Any]:
        with self._lock:
            conversation = self.get(conversation_id)
            conversation.update(course=course, title=clean_name(title[:MAX_TITLE], "chat"), title_set=True)
            atomic_write_json(self._path(conversation_id), conversation)
        return conversation

    def memory(self, conversation_id: str) -> str:
        return clean_memory(self.get(conversation_id).get("memory"))

    def set_memory(self, conversation_id: str, text: Any) -> str:
        with self._lock:
            conversation = self.get(conversation_id)
            conversation["memory"] = clean_memory(text)
            atomic_write_json(self._path(conversation_id), conversation)
        return conversation["memory"]

    def add_memory(self, conversation_id: str, fact: Any) -> str:
        with self._lock:
            conversation = self.get(conversation_id)
            conversation["memory"] = add_fact(clean_memory(conversation.get("memory")), fact)
            atomic_write_json(self._path(conversation_id), conversation)
        return conversation["memory"]

    def update(self, conversation_id: str, *, title: Any = None, project_id: Any = ..., section: Any = ..., **flags: bool) -> dict[str, Any]:
        """Rename a chat, move it into a project or a sidebar section (None = none), or set
        pinned / unread / archived. Does not touch its turns, and does not count as new
        activity."""
        unknown = set(flags) - set(CHAT_FLAGS)
        if unknown:
            raise ValueError(f"Unknown chat setting: {sorted(unknown)[0]}.")
        with self._lock:
            conversation = self.get(conversation_id)
            if title is not None:
                conversation["title"] = clean_name(title, "chat")
                conversation["title_set"] = True
            if project_id is not ...:
                conversation["project_id"] = project_id
            if section is not ...:
                conversation["section"] = None if section in (None, "") else clean_name(section, "section")
            for flag, value in flags.items():
                conversation[flag] = bool(value)
            atomic_write_json(self._path(conversation_id), conversation)
        return conversation

    def clear_project(self, project_id: str) -> int:
        moved = 0
        with self._lock:
            for path in self.root.glob("c*.json"):
                try:
                    data = json.loads(read_text_shared(path))
                except (OSError, json.JSONDecodeError):
                    continue
                if data.get("project_id") == project_id:
                    data["project_id"] = None
                    atomic_write_json(path, data)
                    moved += 1
        return moved

    def delete(self, conversation_id: str) -> bool:
        """Move the chat to the trash. restore() puts it back."""
        path = self._path(conversation_id)
        with self._lock:
            if not path.is_file():
                return False
            self.trash.mkdir(exist_ok=True)
            target = self.trash / path.name
            path.replace(target)
            target.touch()  # the trash is emptied by age since deletion
        return True

    def restore(self, conversation_id: str) -> bool:
        path = self._path(conversation_id)
        source = self.trash / path.name
        with self._lock:
            if not source.is_file() or path.exists():
                return False
            source.replace(path)
        return True


class ProjectStore:
    """Named groups of chats. Deleting a project keeps its chats; they just leave it."""

    def __init__(self, home: Path) -> None:
        self.path = home / "projects.json"
        self._lock = threading.Lock()

    def _load(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        projects = data.get("projects") if isinstance(data, dict) else None
        return [item for item in projects or [] if isinstance(item, dict) and _PROJECT_ID.match(str(item.get("id", "")))]

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            return sorted(self._load(), key=lambda item: str(item.get("name", "")).lower())

    def exists(self, project_id: str) -> bool:
        return any(item["id"] == project_id for item in self.list())

    def create(self, name: Any) -> dict[str, Any]:
        project = {"id": f"p{uuid4().hex[:10]}", "name": clean_name(name, "project"), "created_at": datetime.now(timezone.utc).isoformat()}
        with self._lock:
            projects = self._load()
            if len(projects) >= 500:
                raise ValueError("That's a lot of projects. Delete some first.")
            projects.append(project)
            atomic_write_json(self.path, {"projects": projects})
        return project

    def rename(self, project_id: str, name: Any) -> dict[str, Any]:
        name = clean_name(name, "project")
        with self._lock:
            projects = self._load()
            for item in projects:
                if item["id"] == project_id:
                    item["name"] = name
                    atomic_write_json(self.path, {"projects": projects})
                    return item
        raise KeyError("Unknown project.")

    def delete(self, project_id: str) -> bool:
        with self._lock:
            projects = self._load()
            kept = [item for item in projects if item["id"] != project_id]
            if len(kept) == len(projects):
                return False
            atomic_write_json(self.path, {"projects": kept})
        return True
