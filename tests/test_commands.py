from __future__ import annotations

import sys

import pytest

from axiom_ai_engine.commands import safe_environment
from axiom_ai_engine.folders import FolderError

PY = f'"{sys.executable}"'


def test_command_needs_code_mode(parts, workspace):
    registry, files, commands, _ = parts
    grant = registry.add(str(workspace), "draft")
    asked = []
    with pytest.raises(FolderError):
        commands.run(grant.id, "echo hi", approver=lambda request: asked.append(request) or "allow")
    assert asked == []


def test_denied_command_does_not_run(parts, workspace):
    registry, files, commands, _ = parts
    grant = registry.add(str(workspace), "code")
    result = commands.run(grant.id, f"{PY} -c \"open('ran.txt','w').write('x')\"", approver=lambda request: "deny")
    assert result["ran"] is False and result["denied"] is True
    assert not (workspace / "ran.txt").exists()


def test_allowed_command_runs_in_folder_and_captures_output(parts, workspace):
    registry, files, commands, _ = parts
    grant = registry.add(str(workspace), "code")
    seen = []
    result = commands.run(grant.id, f"{PY} -c \"import os; print(sorted(os.listdir('.')))\"", approver=lambda request: seen.append(request) or "allow")
    assert seen[0].folder_label == workspace.name and seen[0].cwd == "."
    assert result["ran"] and result["exit_code"] == 0 and "notes.txt" in result["output"]


def test_command_times_out(parts, workspace):
    registry, files, commands, _ = parts
    grant = registry.add(str(workspace), "code")
    result = commands.run(grant.id, f"{PY} -c \"import time; time.sleep(30)\"", timeout=1, approver=lambda request: "allow")
    assert result["timed_out"] is True


def test_command_output_is_capped(parts, workspace):
    registry, files, commands, _ = parts
    grant = registry.add(str(workspace), "code")
    result = commands.run(grant.id, f"{PY} -c \"print('x' * 200000)\"", approver=lambda request: "allow")
    assert result["output_truncated"] is True and len(result["output"]) <= 64 * 1024


def test_secrets_are_not_passed_to_commands(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "abc")
    monkeypatch.setenv("MY_API_KEY", "abc")
    monkeypatch.setenv("HARMLESS", "ok")
    env = safe_environment()
    assert "GITHUB_TOKEN" not in env and "MY_API_KEY" not in env and env["HARMLESS"] == "ok"
