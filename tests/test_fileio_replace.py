from __future__ import annotations

import os
from pathlib import Path

import pytest

from axiom_ai_engine import fileio
from axiom_ai_engine.guard import Guard
from axiom_ai_engine.people import People
from axiom_ai_engine.store import ConversationStore


def test_replace_retries_while_a_reader_holds_the_file(tmp_path, monkeypatch):
    target = tmp_path / "chat.json"
    target.write_text("old", encoding="utf-8")
    real, calls = os.replace, []

    def busy_twice(source, dest):
        calls.append(1)
        if len(calls) <= 2:
            raise PermissionError(5, "Access is denied")
        real(source, dest)

    monkeypatch.setattr(fileio.os, "replace", busy_twice)
    monkeypatch.setattr(fileio.time, "sleep", lambda s: None)
    fileio.atomic_write_json(target, {"turns": [1]})
    assert len(calls) == 3 and '"turns"' in target.read_text(encoding="utf-8")
    assert [p.name for p in tmp_path.iterdir()] == ["chat.json"]  # no temporary file left


def test_replace_gives_up_after_a_while(tmp_path, monkeypatch):
    def always_busy(source, dest):
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(fileio.os, "replace", always_busy)
    monkeypatch.setattr(fileio.time, "sleep", lambda s: None)
    with pytest.raises(PermissionError):
        fileio.atomic_write_json(tmp_path / "x.json", {})
    assert list(tmp_path.iterdir()) == []


def refuse_first(monkeypatch, name, times):
    """Path.read_text on this file is refused, as Windows does while the file is being saved."""
    real, refused = Path.read_text, []

    def read_text(self, *args, **kwargs):
        if self.name == name and len(refused) < times:
            refused.append(1)
            raise PermissionError(13, "Permission denied")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(fileio.time, "sleep", lambda _seconds: None)
    return refused


def test_a_chat_opens_and_stays_listed_while_it_is_being_saved(tmp_path, monkeypatch):
    store = ConversationStore(tmp_path)
    chat = store.create("Weather")
    refused = refuse_first(monkeypatch, f"{chat['id']}.json", 3)
    assert store.get(chat["id"])["title"] == "Weather"
    refused.clear()
    assert [item["id"] for item in store.list()] == [chat["id"]]


def test_a_busy_file_never_empties_the_list_or_opens_the_lock(tmp_path, monkeypatch):
    people = People(tmp_path)
    people.set_up(on=True, address="sam.example.ts.net:8444")
    refuse_first(monkeypatch, "people.json", 3)
    assert people.on()
    guard = Guard(tmp_path)
    fileio.atomic_write_json(guard.path, {"enabled": True, "pin_hash": "x"})
    refuse_first(monkeypatch, guard.path.name, 3)
    assert guard.enabled()


def test_a_file_that_stays_refused_is_still_an_error(tmp_path, monkeypatch):
    (tmp_path / "x.json").write_text("{}", encoding="utf-8")
    refuse_first(monkeypatch, "x.json", 1000)
    with pytest.raises(PermissionError):
        fileio.read_text_shared(tmp_path / "x.json")
