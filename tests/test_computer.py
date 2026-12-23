"""The whole computer as a folder: what stays shut, what asks, what goes ahead."""

from __future__ import annotations

import json
import os

import pytest

from axiom_ai_engine.agents import AgentTeam, Run, run_turn
from axiom_ai_engine.audit import AuditLog
from axiom_ai_engine.commands import CommandRunner
from axiom_ai_engine.computer import Computer
from axiom_ai_engine.config import DEFAULT_SETTINGS, SettingsError, validate_settings
from axiom_ai_engine.folders import FileTools, FolderError, FolderRegistry
from conftest import ScriptedClient, answer, auto_answer, tool_call

SHUT = [
    "Users/me/AppData/Local/Google/Login Data", "Users/me/.ssh/config", "Users/me/Documents/my passwords.txt", "Users/me/Documents/Recovery codes.docx",
    "Users/me/project/.env", "Users/me/project/.env.local", "Users/me/project/server.pem", "Users/me/project/app-store-keys/readme.txt",
    "Users/me/Documents/vault.kdbx", "ProgramData/x/y.txt", "Users/me/NTUSER.DAT", "Users/me/Documents/Taxes 2026/sum.txt",
    "Users/me/SamData/settings.json", "Users/me/.codex/auth.json", "Users/me/.claude.json", "Users/me/.config/gh/hosts.yml", "Users/me/.bash_history", "Users/me/Documents/rclone.conf", "Users/me/OneDrive - Home/.config/x.txt", "Users/other/.android/adbkey", "Users/me/project/.git/config", "Users/me/Documents/github token.txt", "Users/me/AppData./x.txt",
]
OPEN = ["Users/me/project/.github/notes.md", "Users/me/Documents/plan.md", "Users/me/project/tokens.py", "Windows/notes.txt", "Users/me/Documents/monkey.txt", "Users/me/Documents/tokenized funds.md", "Sam/app.py"]


@pytest.fixture
def pc(tmp_path):
    root = (tmp_path / "drive").resolve()
    for name in SHUT + OPEN:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("find me\n", encoding="utf-8", newline="\n")
    settings = {**DEFAULT_SETTINGS, "whole_computer": True, "computer_keep_out": "taxes"}
    home = tmp_path / "data"
    home.mkdir()
    registry = FolderRegistry(home, None, Computer(lambda: settings, [root / "Sam", root / "Users/me/SamData"], root, root / "Users/me"))
    return root, settings, registry, FileTools(registry, home / "backups"), AuditLog(home)


def test_off_unless_switched_on(pc):
    _, settings, registry, files, _ = pc
    assert DEFAULT_SETTINGS["whole_computer"] is False and [grant.id for grant in registry.for_agents()] == ["computer"]
    assert registry.list() == []  # not in the sidebar, and not in the file brain's index
    settings["whole_computer"] = False
    assert registry.for_agents() == []
    with pytest.raises(FolderError, match="No approved folder"):
        files.read_file("computer", "Users/me/Documents/plan.md")
    with pytest.raises(SettingsError):
        validate_settings({**DEFAULT_SETTINGS, "whole_computer": "yes"})


def test_places_for_secrets_stay_shut(pc):
    root, _, _, files, _ = pc
    yes = lambda request: "allow"  # noqa: E731  - not even with a yes
    for name in SHUT:
        for attempt in (lambda: files.read_file("computer", name), lambda: files.file_info("computer", name),
                        lambda: files.write_file("computer", name, "x", approver=yes), lambda: files.edit_file("computer", name, "find", "x", approver=yes)):
            with pytest.raises(FolderError, match="off limits|keep-out|more than one way|inside .git"):
                attempt()
        assert (root / name).read_text() == "find me\n"
    for name in OPEN:
        assert files.read_file("computer", name)["text"] == "find me\n"
    listed = {entry["name"] for entry in files.list_folder("computer", "Users/me")["entries"]}
    assert listed == {"Documents", "project", "OneDrive - Home"}
    found = files.search_files("computer", "find me")  # starts at the person's own files
    assert {match["path"] for match in found["matches"]} == {name for name in OPEN if name.startswith("Users/me")}
    assert files.search_files("computer", "password")["file_name_matches"] == []
    with pytest.raises(FolderError, match="outside|allowed"):
        files.read_file("computer", "../data/settings.json")
    with pytest.raises(FolderError, match="off limits"):
        CommandRunner(files).run("computer", "dir", path="Users/me/.ssh", approver=yes)


def test_names_are_found_after_the_reading_limit(pc, monkeypatch):
    root, _, _, files, _ = pc
    monkeypatch.setattr("axiom_ai_engine.folders.MAX_SEARCH_FILES", 1)
    late = root / "Users/me/zz/late report.txt"
    late.parent.mkdir()
    late.write_text("x")
    assert files.search_files("computer", "late report")["file_name_matches"] == ["Users/me/zz/late report.txt"]


def test_notes_go_ahead_and_the_rest_asks(pc):
    root, settings, _, files, _ = pc
    asked = []

    def no(request):
        asked.append(request.command)
        return "deny"

    note = "Users/me/Documents/plan.md"
    change = files.edit_file("computer", note, "find", "found", approver=no)
    files.write_file("computer", "Users/me/Documents/new.md", "hi", approver=no)
    assert asked == [] and (root / note).read_text() == "found me\n"
    for attempt in (lambda: files.write_file("computer", note, "gone", approver=no), lambda: files.write_file("computer", "Users/me/Desktop/run.cmd", "del *", approver=no),
                    lambda: files.edit_file("computer", "Users/me/project/tokens.py", "find", "x", approver=no), lambda: files.write_file("computer", "Users/me/project/.config/notes.txt", "x", approver=no),
                    lambda: files.write_file("computer", "Users/me/Desktop/other.bat", "x")):  # nobody to ask
        with pytest.raises(FolderError, match="did not allow"):
            attempt()
    assert len(asked) == 4 and "del *" in asked[1] and (root / note).read_text() == "found me\n" and not (root / "Users/me/Desktop/run.cmd").exists()
    for name in ("Windows/notes.txt", "Sam/app.py", "note.txt"):
        with pytest.raises(FolderError, match="not changed|own program|top of the drive"):
            files.write_file("computer", name, "x", approver=lambda request: "allow")
    settings["memory_vault"] = str(root / "Users/me/Documents")
    with pytest.raises(FolderError, match="did not allow"):
        files.edit_file("computer", note, "found", "x", approver=no)
    settings["whole_computer"] = False  # a change can still be undone after switching it off
    files.undo_change(change["change_id"])
    assert (root / note).read_text() == "find me\n"


def test_a_turn_uses_it_with_a_click(pc):
    root, settings, registry, files, audit = pc
    client = ScriptedClient([tool_call("write_file", folder_id="computer", path="Users/me/Desktop/run.cmd", content="echo hi"), answer("Made it.")])
    team, run = AgentTeam(client=client, folders=registry, files=files, commands=CommandRunner(files), audit=audit, settings=settings), Run("c1")
    auto_answer(run, "allow")
    run_turn(team, run, [], "make a script", lambda finished, history: None)
    asked = [event for event in run.events if event["type"] == "approval_needed"]
    assert [event["request_kind"] for event in asked] == ["file"] and "echo hi" in asked[0]["command"] and (root / "Users/me/Desktop/run.cmd").read_text() == "echo hi"
    assert "are under Users/me" in client.calls[0]["messages"][0]["content"] and "run_command" in client.calls[0]["tools"]
    assert "echo hi" not in json.dumps([line for line in audit.path.read_text().splitlines()])


def test_search_names_first_then_the_newest_files(pc, monkeypatch):
    root, _, _, files, _ = pc
    for age, name in enumerate(("Users/me/Desktop/found.txt", "Users/me/aaa/found.txt", "Users/me/OneDrive - Home/found.txt")):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("needle\n", encoding="utf-8")
        os.utime(root / name, (2e9 - age, 2e9 - age))
    result = files.search_files("computer", "needle")
    assert [hit["path"].split("/")[2] for hit in result["matches"]] == ["Desktop", "aaa", "OneDrive - Home"] and "note" not in result  # newest first
    assert [path.split("/")[2] for path in files.search_files("computer", "found")["file_name_matches"]] == ["Desktop", "OneDrive - Home", "aaa"]
    monkeypatch.setattr("axiom_ai_engine.folders.NAME_SEARCH_SECONDS", -1)
    result = files.search_files("computer", "needle")
    assert result["truncated"] and "one folder" in result["note"]


def test_search_does_not_download_files_that_are_only_online(pc, monkeypatch):
    root, _, _, files, _ = pc
    monkeypatch.setattr("axiom_ai_engine.folders.ONLINE_ONLY", 1)
    monkeypatch.setattr("axiom_ai_engine.folders.getattr", lambda info, name, default=None: 1 if name == "st_file_attributes" else getattr(info, name, default), raising=False)
    result = files.search_files("computer", "find me")
    assert result["matches"] == [] and result["online_only_not_read"] > 0


def test_a_plain_file_that_a_script_may_read_asks(pc):
    root, _, _, files, _ = pc
    folder = root / "Users/me/start"
    folder.mkdir()
    for name in ("start.cmd", "where.txt", "readme.md", "AGENTS.md"):
        (folder / name).write_text("old\n", encoding="utf-8")
    for name in ("where.txt", "AGENTS.md"):
        with pytest.raises(FolderError, match="did not allow"):
            files.edit_file("computer", f"Users/me/start/{name}", "old", "new", approver=lambda request: "deny")
    files.edit_file("computer", "Users/me/start/readme.md", "old", "new", approver=lambda request: "deny")
    assert (folder / "where.txt").read_text() == "old\n"
