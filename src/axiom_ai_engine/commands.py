"""Run commands in a code-mode folder, only after the person allows each one.

The app never runs a command on its own say-so. The agent asks; the person sees the
exact command and the folder, and picks Allow once, Allow for this answer (same exact
command), or Deny. No answer within the wait time counts as Deny.
"""

from __future__ import annotations

import codecs
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from .folders import FileTools, FolderError, _display

MAX_OUTPUT_BYTES = 64 * 1024
DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 900
_SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|CREDENTIAL|PRIVATE_?KEY|ACCESS_?KEY", re.I)


@dataclass
class CommandRequest:
    folder_id: str
    folder_label: str
    cwd: str
    command: str
    timeout: int
    warnings: tuple[str, ...] = ()


# A sign-in to another computer, in a command or in a script it runs. Undo and the off-limits
# list don't reach that far, so the card says so.
_SIGNS_IN = re.compile(r"(?<![\w-])(ssh|scp|sftp|plink|pscp)(\.exe)?(?![\w-])|paramiko|(Enter|New)-PSSession", re.I | re.A)
_SCRIPTS = (".cmd", ".bat", ".ps1", ".py", ".pyw", ".sh", ".vbs", ".js", ".mjs")
_WORDS = re.compile(r'"([^"]+)"|\'([^\']+)\'|([^\s"\'&|;<>()]+)')
SIGNS_IN_WARNING = "This can sign in to another computer (ssh){}. What it does there can't be undone here, and the off-limits list doesn't apply there. Read it before you allow it."


def sign_in_warnings(command: str, cwd: Path | None = None) -> tuple[str, ...]:
    if _SIGNS_IN.search(command):
        return (SIGNS_IN_WARNING.format(""),)
    for word in {"".join(parts) for parts in _WORDS.findall(command)} if cwd else ():
        for name in (word, *(word + ending for ending in _SCRIPTS[:3])):  # Windows finds deploy.cmd for "deploy"
            if not name.lower().endswith(_SCRIPTS):
                continue
            try:
                with (cwd / name).open("rb") as script:
                    text = script.read(1024 * 1024).replace(b"\0", b"").decode("latin-1")  # also UTF-16
            except (OSError, ValueError):
                continue
            if _SIGNS_IN.search(text):
                return (SIGNS_IN_WARNING.format(f" through the script {Path(name).name}"),)
    return ()


# Returns "allow", "allow_session" or "deny".
Approver = Callable[[CommandRequest], str]


def safe_environment() -> dict[str, str]:
    """The person's environment minus anything that looks like a secret, so a command's
    output can't carry a key into the model's context."""

    return {name: value for name, value in os.environ.items() if not _SECRET_NAME.search(name)}


def _kill_tree(process: subprocess.Popen) -> None:
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True, timeout=15)
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        process.kill()
    except OSError:
        pass


@dataclass
class Finished:
    exit_code: int
    timed_out: bool
    stopped: bool
    seconds: float
    output: str
    truncated: bool


def run_process(
    command: str | list[str],
    *,
    cwd: str | None = None,
    shell: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
    stop_flag: threading.Event | _EitherStop | None = None,
    max_bytes: int = MAX_OUTPUT_BYTES,
    errors_to_output: bool = True,
    on_output: Callable[[str], None] | None = None,
) -> Finished:
    """Run one program with no input, no secrets in its environment and no window, and
    end it (with everything it started) on time-out or when the person presses Stop."""
    kwargs: dict = {
        "cwd": cwd,
        "shell": shell,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT if errors_to_output else subprocess.DEVNULL,
        "env": safe_environment(),
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True
    started = time.monotonic()
    process = subprocess.Popen(command, **kwargs)
    chunks: list[bytes] = []
    size = 0
    truncated = False
    text = codecs.getincrementaldecoder("utf-8")(errors="replace")

    def reader() -> None:
        nonlocal size, truncated
        assert process.stdout is not None
        for block in iter(lambda: process.stdout.read1(4096), b""):
            if size < max_bytes:
                keep = block[: max_bytes - size]
                chunks.append(keep)
                size += len(keep)
                if on_output is not None:
                    on_output(text.decode(keep))
                if len(keep) < len(block):
                    truncated = True
            else:
                truncated = True

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    timed_out = stopped = False
    while process.poll() is None:
        if time.monotonic() - started > timeout:
            timed_out = True
            _kill_tree(process)
            break
        if stop_flag is not None and stop_flag.is_set():
            stopped = True
            _kill_tree(process)
            break
        time.sleep(0.05)
    process.wait(timeout=30)
    thread.join(timeout=5)
    output = b"".join(chunks).decode("utf-8", errors="replace")
    return Finished(process.returncode, timed_out, stopped, round(time.monotonic() - started, 2), output, truncated)


class Terminal:
    """What the terminal window shows: each command the person allowed and its output, as it
    happens. Only to look at (and to stop a command): nothing can be started from here. It
    lives in memory, so it is gone when the app closes."""

    MAX_CHARS = 400_000

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: deque[dict[str, Any]] = deque()
        self._chars = 0
        self._count = 0
        self._running: dict[str, threading.Event] = {}
        self.epoch = uuid4().hex[:8]
        self._closed = False
        self.on_start: Callable[[], None] | None = None  # the app opens the window with this

    def _add(self, **event: Any) -> None:
        with self._lock:
            self._count += 1
            event["n"] = self._count
            self._events.append(event)
            self._chars += len(event.get("text", ""))
            while self._chars > self.MAX_CHARS and len(self._events) > 1:
                self._chars -= len(self._events.popleft().get("text", ""))

    def start(self, command: str, place: str) -> tuple[str, threading.Event]:
        key, stop = uuid4().hex[:10], threading.Event()
        with self._lock:
            self._running[key] = stop
            if self._closed:
                stop.set()
        self._add(kind="start", id=key, text=command, place=place, at=time.time())
        if self.on_start is not None:
            try:
                self.on_start()
            except Exception:  # noqa: BLE001  - a window that won't open must not stop the command
                pass
        return key, stop

    def output(self, key: str, text: str) -> None:
        if text:
            self._add(kind="output", id=key, text=text)

    def end(self, key: str, outcome: str, ok: bool) -> None:
        with self._lock:
            self._running.pop(key, None)
        self._add(kind="end", id=key, text=outcome, ok=ok)

    def since(self, after: int) -> dict[str, Any]:
        with self._lock:
            return {"epoch": self.epoch, "last": self._count, "running": list(self._running), "events": [event for event in self._events if event["n"] > after]}

    def stop(self) -> int:
        with self._lock:
            flags = list(self._running.values())
        for flag in flags:
            flag.set()
        return len(flags)

    def close(self) -> None:
        """The app is closing: stop what runs, and anything that would still start."""
        with self._lock:
            self._closed = True
        self.stop()

    def clear(self) -> None:
        with self._lock:
            self._events.clear()
            self._chars = 0
            self.epoch = uuid4().hex[:8]


class _EitherStop:
    """Stopped from the chat or from the terminal window."""

    def __init__(self, *flags: threading.Event | None) -> None:
        self._flags = [flag for flag in flags if flag is not None]

    def is_set(self) -> bool:
        return any(flag.is_set() for flag in self._flags)


class CommandRunner:
    def __init__(self, files: FileTools, terminal: Terminal | None = None) -> None:
        self.files = files
        self.terminal = terminal or Terminal()

    def run(
        self,
        folder_id: str,
        command: str,
        *,
        path: str = ".",
        timeout: int = DEFAULT_TIMEOUT,
        approver: Approver,
        stop_flag: threading.Event | None = None,
    ) -> dict:
        other = self.files.registry.other(folder_id)
        if other is not None:
            return other.run_command(str(command or ""), path, timeout, approver, stop_flag, self.terminal)
        grant, root = self.files._grant(folder_id, need="code")
        cwd = self.files._open(grant, root, path)
        if not cwd.is_dir():
            raise FolderError("The working folder for the command does not exist.")
        command = str(command or "").strip()
        if not command or "\x00" in command:
            raise FolderError("Give a command to run.")
        if len(command) > 4000:
            raise FolderError("That command is too long.")
        timeout = max(1, min(int(timeout or DEFAULT_TIMEOUT), MAX_TIMEOUT))
        request = CommandRequest(grant.id, grant.label, _display(root, cwd), command, timeout, sign_in_warnings(command, cwd))
        decision = approver(request)
        if decision not in ("allow", "allow_session"):
            return {"ran": False, "denied": True, "message": "The person did not allow this command. Do not try to get around that; ask them or take another approach."}

        key, stop_here = self.terminal.start(command, str(cwd))
        outcome, ok = "could not start", False
        try:
            done = run_process(
                command, cwd=str(cwd), shell=True, timeout=timeout, stop_flag=_EitherStop(stop_flag, stop_here),
                on_output=lambda text: self.terminal.output(key, text),
            )
            ok = done.exit_code == 0 and not done.timed_out and not done.stopped
            outcome = "timed out" if done.timed_out else "stopped" if done.stopped else f"exit {done.exit_code}"
            outcome += f", {done.seconds} s" + (", the rest of the output was cut" if done.truncated else "")
        finally:
            self.terminal.end(key, outcome, ok)
        return {
            "ran": True,
            "exit_code": done.exit_code,
            "timed_out": done.timed_out,
            "stopped": done.stopped,
            "seconds": done.seconds,
            "output": done.output,
            "output_truncated": done.truncated,
            "cwd": request.cwd,
        }
