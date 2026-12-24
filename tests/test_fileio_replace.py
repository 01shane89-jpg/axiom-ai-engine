from __future__ import annotations

import os

import pytest

from axiom_ai_engine import fileio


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
