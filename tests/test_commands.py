from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import axiom_ai_engine
from axiom_ai_engine.app import WindowApi
from axiom_ai_engine.commands import Terminal, safe_environment
from axiom_ai_engine.folders import FolderError
from axiom_ai_engine.server import Services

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


def test_terminal_shows_a_command_while_it_runs(parts, workspace):
    registry, files, commands, _ = parts
    grant = registry.add(str(workspace), "code")
    terminal, opened = commands.terminal, []
    terminal.on_start = lambda: opened.append(1)
    commands.run(grant.id, "echo no", approver=lambda request: "deny")
    assert terminal.since(0)["events"] == [] and not opened
    done = []
    script = "import time; print('first', flush=True); time.sleep(30)"
    worker = threading.Thread(target=lambda: done.append(commands.run(grant.id, f'{PY} -c "{script}"', approver=lambda request: "allow")))
    worker.start()
    deadline = time.monotonic() + 15
    while not any("first" in event["text"] for event in terminal.since(0)["events"] if event["kind"] == "output") and time.monotonic() < deadline:
        time.sleep(0.05)
    seen = terminal.since(0)
    kinds = [event["kind"] for event in seen["events"]]
    assert kinds[0] == "start" and set(kinds[1:]) == {"output"} and len(seen["running"]) == 1 and opened == [1]
    assert seen["events"][0]["place"] == str(workspace.resolve())
    assert terminal.stop() == 1
    worker.join(20)
    assert done[0]["stopped"] is True
    later = terminal.since(seen["last"])
    assert later["events"][-1]["kind"] == "end" and later["events"][-1]["ok"] is False and later["running"] == []


def test_terminal_keeps_a_limited_amount():
    terminal = Terminal()
    terminal.MAX_CHARS = 100
    key, _ = terminal.start("x", ".")
    for _ in range(50):
        terminal.output(key, "0123456789")
    assert sum(len(event["text"]) for event in terminal.since(0)["events"]) <= 100
    epoch = terminal.epoch
    terminal.clear()
    assert terminal.since(0)["events"] == [] and terminal.epoch != epoch


def test_terminal_window_opens_once_and_stays_closed(monkeypatch):
    class Event:
        def __init__(self):
            self.calls = []

        def __iadd__(self, call):
            self.calls.append(call)
            return self

    made = []

    def create_window(*args, **options):
        window = SimpleNamespace(events=SimpleNamespace(closed=Event()), restore=lambda: None, show=lambda: None, url=args[1], options=options)
        made.append(window)
        return window

    monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(create_window=create_window))
    api = WindowApi()
    api._url, api._title = "http://127.0.0.1:1/", "Sam"
    api._command_started()
    api._command_started()
    assert [window.url for window in made] == ["http://127.0.0.1:1/terminal.html"] and "js_api" not in made[0].options
    made[0].events.closed.calls[0]()
    api._command_started()
    assert len(made) == 1  # closed by the person: only the button brings it back
    api.open_terminal()
    assert len(made) == 2


def test_terminal_routes_are_shut_while_locked(tmp_path):
    services = Services(tmp_path / "data")
    try:
        assert not any(services.allowed_while_locked(*route) for route in (("GET", "/api/terminal"), ("POST", "/api/terminal/stop"), ("POST", "/api/terminal/clear")))
    finally:
        services.remote.stop()


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
def test_terminal_shows_plain_text(tmp_path):
    page = Path(axiom_ai_engine.__file__).parent / "ui" / "terminal.js"
    raw = "\x1b[32mgreen\x1b[0m\r\n10%\r50%\r100%\r\n\x1b]0;title\x07end"
    script = f"const t=require({json.dumps(str(page))}); process.stdout.write(JSON.stringify(t.plainOutput({json.dumps(raw)})))"
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60, check=True)
    assert json.loads(result.stdout) == "green\n100%\nend"


def test_closing_the_app_ends_running_commands(tmp_path, workspace):
    services = Services(tmp_path / "data")
    try:
        grant = services.folders.add(str(workspace), "code")
        done = []
        script = "import time,os; print(os.getpid(), flush=True); time.sleep(30)"
        run = lambda: done.append(services.commands.run(grant.id, f'{PY} -c "{script}"', approver=lambda request: "allow"))  # noqa: E731
        worker = threading.Thread(target=run)
        worker.start()
        deadline = time.monotonic() + 15
        while not any(event["kind"] == "output" for event in services.commands.terminal.since(0)["events"]) and time.monotonic() < deadline:
            time.sleep(0.05)
        started = time.monotonic()
        services.stop_work(wait=20)
        assert services.commands.terminal.since(0)["running"] == [] and time.monotonic() - started < 19
        worker.join(5)
        run()  # one that was about to start
        assert [result["stopped"] for result in done] == [True, True] and done[1]["seconds"] < 15
    finally:
        services.remote.stop()
