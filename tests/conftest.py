from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest

from axiom_ai_engine.agents import AgentTeam, Run
from axiom_ai_engine.audit import AuditLog
from axiom_ai_engine.commands import CommandRunner
from axiom_ai_engine.config import DEFAULT_SETTINGS
from axiom_ai_engine.folders import FileTools, FolderRegistry


class ScriptedClient:
    """A fake model: returns scripted replies in order, recording what it was sent."""

    def __init__(self, replies: list[dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.calls: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def chat(self, messages, tools=None, on_text=None, must_call=False, no_calls=False):
        with self._lock:
            self.calls.append({"messages": json.loads(json.dumps(messages)), "tools": [tool["function"]["name"] for tool in tools or []], "must_call": must_call, "no_calls": no_calls})
            reply = self.replies.pop(0) if self.replies else {"content": "done", "tool_calls": [], "usage": {}}
        if on_text is not None and reply["content"]:
            for piece in reply["content"].split(" "):
                on_text(piece + " ")
        return reply


def tool_call(name: str, call_id: str = "1", **arguments: Any) -> dict[str, Any]:
    return {"content": "", "tool_calls": [{"id": call_id, "name": name, "arguments": json.dumps(arguments)}], "usage": {}}


def answer(text: str) -> dict[str, Any]:
    return {"content": text, "tool_calls": [], "usage": {}}


@pytest.fixture
def home(tmp_path: Path) -> Path:
    path = tmp_path / "home"
    path.mkdir()
    return path


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    path = tmp_path / "project"
    path.mkdir()
    (path / "notes.txt").write_text("hello world\nsecond line\n", encoding="utf-8")
    (path / "src").mkdir()
    (path / "src" / "app.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    return path


@pytest.fixture
def parts(home: Path):
    registry = FolderRegistry(home)
    files = FileTools(registry, home / "backups")
    return registry, files, CommandRunner(files), AuditLog(home)


def make_team(parts, client, **overrides) -> AgentTeam:
    registry, files, commands, audit = parts
    settings = {**DEFAULT_SETTINGS, **overrides}
    return AgentTeam(client=client, folders=registry, files=files, commands=commands, audit=audit, settings=settings)


def auto_answer(run: Run, decision: str) -> threading.Thread:
    """Answer the first command approval the run asks for."""

    def worker() -> None:
        seen = 0
        while True:
            for event in run.events_after(seen, wait=5):
                seen = event["seq"]
                if event["type"] == "approval_needed":
                    run.answer(event["approval_id"], decision)
                    return
            if run.done:
                return

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    return thread
