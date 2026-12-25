"""A command that can sign in to another computer says so on its card, also through a script."""

import pytest

from axiom_ai_engine.commands import CommandRunner, sign_in_warnings
from axiom_ai_engine.folders import FileTools, FolderRegistry


@pytest.mark.parametrize("command", ["ssh box dir", r'"C:\Windows\System32\OpenSSH\ssh.exe" box', "dir && SCP a.txt box:", "sftp box", "Enter-PSSession box"])
def test_the_command_itself(command):
    assert len(sign_in_warnings(command)) == 1


@pytest.mark.parametrize("command", ["dir", "python make.py", "type sshd-notes.txt", "git status", "echo crossh", "python missing.py"])
def test_ordinary_commands_stay_quiet(command, tmp_path):
    (tmp_path / "make.py").write_text("print('hello')")
    assert sign_in_warnings(command, tmp_path) == ()


@pytest.mark.parametrize(("name", "command", "encoding"), [
    ("go.cmd", "go.cmd", "utf-8"), ("go.cmd", "go", "utf-8"), ("my run.ps1", 'powershell -File "my run.ps1"', "utf-16"), ("sub/go.py", "python sub/go.py x", "utf-8"),
])
def test_a_script_it_runs(tmp_path, name, command, encoding):
    script = tmp_path / name
    script.parent.mkdir(exist_ok=True)
    script.write_text("ssh box shutdown /s", encoding=encoding)
    warnings = sign_in_warnings(command, tmp_path)
    assert len(warnings) == 1 and script.name in warnings[0]


def test_the_card_carries_it(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "go.py").write_text("import subprocess; subprocess.run(['ssh', 'box'])")
    registry = FolderRegistry(tmp_path)
    grant = registry.add(str(work), "code")
    asked = []
    result = CommandRunner(FileTools(registry, tmp_path / "backups")).run(grant.id, "python go.py", approver=lambda request: asked.append(request) or "deny")
    assert not result["ran"] and "go.py" in asked[0].warnings[0]
