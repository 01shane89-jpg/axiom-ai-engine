"""Run commands in a code-mode folder, only after the person allows each one.

The app never runs a command on its own say-so. The agent asks; the person sees the
exact command and the folder, and picks Allow once, Allow for this chat (same exact
command), or Deny. No answer within the wait time counts as Deny.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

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
    stop_flag: threading.Event | None = None,
    max_bytes: int = MAX_OUTPUT_BYTES,
    errors_to_output: bool = True,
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

    def reader() -> None:
        nonlocal size, truncated
        assert process.stdout is not None
        for block in iter(lambda: process.stdout.read(4096), b""):
            if size < max_bytes:
                keep = block[: max_bytes - size]
                chunks.append(keep)
                size += len(keep)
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


class CommandRunner:
    def __init__(self, files: FileTools) -> None:
        self.files = files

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
        grant, root = self.files._grant(folder_id, need="code")
        from .folders import resolve_inside

        cwd = resolve_inside(root, path)
        if not cwd.is_dir():
            raise FolderError("The working folder for the command does not exist.")
        command = str(command or "").strip()
        if not command or "\x00" in command:
            raise FolderError("Give a command to run.")
        if len(command) > 4000:
            raise FolderError("That command is too long.")
        timeout = max(1, min(int(timeout or DEFAULT_TIMEOUT), MAX_TIMEOUT))
        request = CommandRequest(grant.id, grant.label, _display(root, cwd), command, timeout)
        decision = approver(request)
        if decision not in ("allow", "allow_session"):
            return {"ran": False, "denied": True, "message": "The person did not allow this command. Do not try to get around that; ask them or take another approach."}

        done = run_process(command, cwd=str(cwd), shell=True, timeout=timeout, stop_flag=stop_flag)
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
