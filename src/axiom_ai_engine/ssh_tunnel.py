"""Reach the helper on another computer through SSH, with a sign-in that already works by itself.

The address is then ``ssh:name:port``: a name from the person's own SSH settings, and the port the
helper listens on over there, on that computer's own 127.0.0.1. SSH encrypts everything and
nothing listens on the network. This app holds no key: Windows' own ssh program does the sign-in,
never asks for anything, and refuses a computer it doesn't know yet.
"""

from __future__ import annotations

import atexit
import re
import shutil
import socket
import subprocess
import sys
import threading
import time

ADDRESS = re.compile(r"ssh:([A-Za-z0-9][A-Za-z0-9_.-]{0,60}):(\d{1,5})")
START_SECONDS = 25.0  # a sign-in through a slow relay takes a while


class TunnelError(Exception):
    """In words for the person."""


def is_ssh_address(address: str) -> bool:
    found = ADDRESS.fullmatch(address)
    return bool(found) and 0 < int(found[2]) < 65536


def ssh_command(name: str, local: int, port: int) -> list[str]:
    program = shutil.which("ssh")
    if not program:
        raise TunnelError("The ssh program isn't installed on this computer.")
    options = ["BatchMode=yes", "StrictHostKeyChecking=yes", "ExitOnForwardFailure=yes", "ServerAliveInterval=10", "ServerAliveCountMax=2", "ForwardAgent=no"]
    return [program, "-N", "-T", *(part for option in options for part in ("-o", option)), "-L", f"127.0.0.1:{local}:127.0.0.1:{port}", "--", name]


class SshTunnel:
    """One tunnel, kept open while it is used and started again when it breaks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self._address = ""
        self._local = 0
        atexit.register(self.stop)

    def open(self, address: str) -> tuple[str, int]:
        """Where to connect on this computer to come out at the helper."""
        with self._lock:
            if self._process is None or self._process.poll() is not None or self._address != address:
                self._end()
                self._start(address)
            return "127.0.0.1", self._local

    def stop(self) -> None:
        with self._lock:
            self._end()

    def _start(self, address: str) -> None:
        found = ADDRESS.fullmatch(address)
        if not found:
            raise TunnelError("The SSH address isn't valid.")
        with socket.socket() as spare:
            spare.bind(("127.0.0.1", 0))
            self._local = spare.getsockname()[1]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        try:
            process = subprocess.Popen(ssh_command(found[1], self._local, int(found[2])), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=flags)
        except OSError as error:
            raise TunnelError(f"ssh could not start: {type(error).__name__}.") from error
        self._process, self._address = process, address
        said: list[bytes] = []
        reader = threading.Thread(target=self._read, args=(process, said), daemon=True)
        reader.start()
        deadline = time.monotonic() + START_SECONDS
        while time.monotonic() < deadline:
            if process.poll() is not None:
                reader.join(2)
                last = b"".join(said).decode("utf-8", "replace").strip().splitlines()
                raise TunnelError(f"SSH to {found[1]} didn't work: {last[-1][:200] if last else 'no reason given'}")
            try:
                # Open once ssh has signed in: only then does it listen here.
                socket.create_connection(("127.0.0.1", self._local), timeout=0.5).close()
                return
            except OSError:
                time.sleep(0.1)
        self._end()
        raise TunnelError(f"SSH to {found[1]} took too long.")

    @staticmethod
    def _read(process: subprocess.Popen, said: list[bytes]) -> None:
        # Read to the end, so ssh never waits for a full pipe. Only the start is kept.
        for line in process.stderr or ():
            if len(said) < 20:
                said.append(line[:500])

    def _end(self) -> None:
        process, self._process, self._address = self._process, None, ""
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(5)
