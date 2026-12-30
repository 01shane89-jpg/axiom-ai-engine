"""Use another computer of yours (a second laptop on a cable, say) while it is connected.
There is room for two, each with its own switch, address and pairing code.

Off by default. On that computer runs the helper (helper.py). It applies the same file and
command rules there as computer.py does here: this side only passes on what was asked, shows
the person the card when the helper says a step needs a yes, and shows a command's output in
the terminal window.

The link: one numeric home-network or Tailscale address, one port. Both sides know a pairing code that the
person types once. The code is never sent: each side proves it knows it, and every line of a
call is signed with a key made for that call alone, so nothing can be replayed, changed on the
way or sent by another machine. What is sent can be read by someone tapping the cable, just
like the chat with a model on that computer. Between Tailscale addresses, Tailscale encrypts it.
With an address like ``ssh:name:8095`` SSH does, and the helper listens only on its own computer.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import select
import socket
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .commands import CommandRequest, Terminal, _EitherStop, sign_in_warnings
from .computer import FileRequest
from .folders import OTHER_ID, SECOND_OTHER_ID, FolderError, FolderGrant
from .remote import ModelKey, is_remote_model_url
from .ssh_tunnel import SshTunnel, TunnelError, is_ssh_address

CHECK_SECONDS = 15
CONNECT_SECONDS = 1.5
PING_SECONDS = 2.0
QUIET_SECONDS = 15.0  # no sign of life for this long: the other side is gone
MAX_LINE = 16 * 1024 * 1024
MAX_FIRST_LINE = 1024
HELLO = "sam-helper-1"
CODE_CHARS = 24  # base32: 120 bits
# What may be asked, and with which arguments. The helper refuses anything else.
CALLS: dict[str, set[str]] = {
    "about": set(),
    "list_folder": {"path"},
    "read_file": {"path", "offset", "max_bytes", "start_line", "page"},
    "search_files": {"query", "path", "glob", "regex"},
    "file_info": {"path"},
    "write_draft": {"name", "content"},
    "write_file": {"path", "content"},
    "edit_file": {"path", "old_text", "new_text", "replace_all"},
    "undo_change": {"change_id"},
    "run_command": {"command", "path", "timeout"},
    "system_status": {"view", "filter"},
    "security_wall": set(),
}


class LinkError(FolderError):
    """The other computer isn't there, or didn't answer as it should."""


class LostError(LinkError):
    """The connection ended in the middle."""


def new_code() -> str:
    text = base64.b32encode(secrets.token_bytes(15)).decode("ascii")
    return "-".join(text[at:at + 4] for at in range(0, CODE_CHARS, 4))


def clean_code(text: str) -> str:
    code = re.sub(r"[\s-]", "", str(text or "")).upper()
    if code and not re.fullmatch(rf"[A-Z2-7]{{{CODE_CHARS}}}", code):
        raise ValueError(f"A pairing code is {CODE_CHARS} letters and digits, as the helper on the other computer shows it.")
    return code


class PairingCode(ModelKey):
    """In its own file in the data folder: never in the settings, shown, logged or sent."""

    def __init__(self, home: Path, second: bool = False) -> None:
        self.path = home / ("pairing_code_2" if second else "pairing_code")

    def set(self, key: str) -> None:
        super().set(clean_code(key))


def is_cable_address(address: str) -> bool:
    """host:port as a number: on a cable, on your own network at home, or on Tailscale. Or through SSH."""
    return is_ssh_address(address) or (is_remote_model_url(f"http://{address}") and "/" not in address)


class Channel:
    """Signed lines of JSON over one connection. Each line carries its number and direction in
    the signature, so a line that is dropped, repeated, moved or sent back ends the call."""

    def __init__(self, sock: socket.socket, code: str, *, server: bool) -> None:
        if not code:
            raise ValueError("No pairing code.")
        self._sock = sock
        self._code = hashlib.sha256(b"sam-helper code " + code.encode("ascii")).digest()
        self._server = server
        self._key = b""
        self._sent = self._read = 0
        self._buffer = bytearray()
        self._scanned = 0
        self._lock = threading.Lock()
        sock.settimeout(QUIET_SECONDS)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    # ---- greeting --------------------------------------------------------------------
    def greet(self) -> None:
        """Both sides prove they know the code before anything else is said."""
        mine = secrets.token_hex(16)
        if self._server:
            self._send_raw(f"{HELLO} {mine}\n".encode("ascii"))
            theirs = self._greeting(("",))
            self._make_key(mine, theirs)
            if self.receive(5) != {"k": "hello"}:
                raise LinkError("The pairing code is wrong.")
            self.send({"k": "hello"})
            return
        theirs = self._greeting((HELLO,))
        self._make_key(theirs, mine)
        self._send_raw(f"{mine}\n".encode("ascii"))
        self.send({"k": "hello"})
        try:
            answer = self.receive(5)
        except LinkError as error:
            raise LinkError("The other computer refused the pairing code.") from error
        if answer != {"k": "hello"}:
            raise LinkError("The other computer refused the pairing code.")

    def _greeting(self, words: tuple[str, ...]) -> str:
        line = self._line(5, MAX_FIRST_LINE)
        if line is None:
            raise LostError("Nothing answered in time at that address.")
        parts = line.decode("ascii", errors="replace").split()
        want = [word for word in words if word]
        if len(parts) != len(want) + 1 or parts[:-1] != want or not re.fullmatch(r"[0-9a-f]{32}", parts[-1]):
            raise LinkError("Something else answered at that address.")
        return parts[-1]

    def _make_key(self, server: str, client: str) -> None:
        self._key = hmac.new(self._code, f"{HELLO} {server} {client}".encode("ascii"), hashlib.sha256).digest()

    # ---- lines -----------------------------------------------------------------------
    def _sign(self, from_server: bool, number: int, body: bytes) -> bytes:
        return hmac.new(self._key, f"{'s' if from_server else 'c'}{number} ".encode("ascii") + body, hashlib.sha256).hexdigest().encode("ascii")

    def _send_raw(self, data: bytes) -> None:
        try:
            self._sock.sendall(data)
        except OSError as error:
            raise LostError("The connection to the other computer was lost.") from error

    def send(self, item: dict[str, Any]) -> None:
        body = json.dumps(item).encode("ascii")  # no raw line breaks inside
        if len(body) > MAX_LINE - 100:
            raise LinkError("That is too large to send to the other computer in one step.")
        with self._lock:
            self._send_raw(self._sign(self._server, self._sent, body) + b" " + body + b"\n")
            self._sent += 1

    def receive(self, wait: float) -> dict[str, Any] | None:
        """The next line, or None when none came in time."""
        line = self._line(wait, MAX_LINE)
        if line is None:
            return None
        mark, _, body = line.partition(b" ")
        if not hmac.compare_digest(mark, self._sign(not self._server, self._read, body)):
            raise LinkError("The other side does not know the pairing code.")
        self._read += 1
        item = json.loads(body)
        if not isinstance(item, dict):
            raise LinkError("The other computer sent something unexpected.")
        return item

    def _line(self, wait: float, limit: int) -> bytes | None:
        until = time.monotonic() + wait
        while True:
            end = self._buffer.find(b"\n", self._scanned)
            if end >= 0:
                line = bytes(self._buffer[:end])
                del self._buffer[:end + 1]
                self._scanned = 0
                return line
            self._scanned = len(self._buffer)
            if self._scanned > limit:
                raise LinkError("The other computer sent too much at once.")
            try:
                if not select.select([self._sock], [], [], max(0.0, until - time.monotonic()))[0]:
                    return None
                block = self._sock.recv(65536)
            except (OSError, ValueError) as error:
                raise LostError("The connection to the other computer was lost.") from error
            if not block:
                raise LostError("The connection to the other computer was lost.")
            self._buffer += block

    def close(self) -> None:
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._sock.close()


class Pinger:
    """Says "still here" while a side is busy or waits for the person."""

    def __init__(self, channel: Channel) -> None:
        self._done = threading.Event()
        self._channel = channel
        threading.Thread(target=self._loop, name="other-computer-ping", daemon=True).start()

    def _loop(self) -> None:
        while not self._done.wait(PING_SECONDS):
            try:
                self._channel.send({"k": "ping"})
            except LinkError:
                return

    def stop(self) -> None:
        self._done.set()


class OtherComputer:
    """This side of the link. FileTools and CommandRunner hand over what is asked for there."""

    def __init__(self, settings: Callable[[], dict[str, Any]], code: PairingCode, locked: Callable[[], bool] = lambda: False, second: bool = False) -> None:
        self.id = SECOND_OTHER_ID if second else OTHER_ID
        self._slot = "_2" if second else ""  # how its settings end
        self._settings = settings
        self._code = code
        self._locked = locked
        self.state = "off"  # off | checking | up | down
        self.error = ""
        self.about: dict[str, Any] = {}
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._tunnel = SshTunnel()

    # ---- is it there? ------------------------------------------------------------------
    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name=self.id, daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self._tunnel.stop()

    def recheck(self) -> None:
        if self.on():
            self.state = "checking"
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.check()
            self._wake.wait(CHECK_SECONDS)
            self._wake.clear()

    def on(self) -> bool:
        settings = self._settings()
        return settings.get(f"other_computer{self._slot}") is True and bool(settings.get(f"other_computer_address{self._slot}"))

    def check(self) -> str:
        if not self.on():
            self.state, self.error, self.about = "off", "", {}
            self._tunnel.stop()
        elif not self._code.is_set():
            self.state, self.error = "down", "No pairing code yet."
        else:
            try:
                about = self._call("about", {})
                self.about = {"root": str(about["root"])[:200], "home": str(about["home"])[:400]}
                self.state, self.error = "up", ""
            except LinkError as error:
                self.state, self.error = "down", str(error)
            except Exception as error:  # noqa: BLE001  - the watcher must never stop the app
                self.state, self.error = "down", f"Check failed: {type(error).__name__}"
        return self.state

    @property
    def label(self) -> str:
        return str(self._settings().get(f"other_computer_name{self._slot}") or "") or ("The second other computer" if self._slot else "The other computer")

    def status(self) -> dict[str, Any]:
        return {"id": self.id, "state": self.state, "error": self.error, "name": self.label, "code_set": self._code.is_set()}

    def grant(self) -> FolderGrant | None:
        """The other computer as one folder, only while it is on, connected and nothing is locked."""
        if self.state != "up" or not self.about or not self.on() or self._locked():
            return None
        return FolderGrant(id=self.id, path=self.about["root"], mode="code", label=self.label, created_at="")

    # ---- asking it something -------------------------------------------------------------
    def file_tool(self, name: str, args: dict[str, Any], approver: Callable[[Any], str] | None = None) -> dict[str, Any]:
        result = self.call(name, args, approver=approver)
        if "folder" in result:
            result["folder"] = self.label
        return result

    def run_command(self, command: str, path: str, timeout: int, approver: Callable[[Any], str], stop_flag: Any, terminal: Terminal) -> dict[str, Any]:
        shown: dict[str, Any] = {}

        def ask(request: CommandRequest) -> str:
            decision = approver(request)
            if decision in ("allow", "allow_session"):
                shown["key"], shown["stop"] = terminal.start(command, f"{self.label}: {request.cwd}")
            return decision

        class Stop:
            @staticmethod
            def is_set() -> bool:
                return _EitherStop(stop_flag, shown.get("stop")).is_set()

        outcome, ok = "the connection was lost; the helper there ends the command", False
        try:
            result = self.call("run_command", {"command": command, "path": path, "timeout": timeout}, approver=ask, stop_flag=Stop,
                               on_output=lambda text: terminal.output(shown["key"], text) if "key" in shown else None)
            if result.get("ran"):
                ok = result["exit_code"] == 0 and not result["timed_out"] and not result["stopped"]
                outcome = "timed out" if result["timed_out"] else "stopped" if result["stopped"] else f"exit {result['exit_code']}"
                outcome += f", {result['seconds']} s" + (", the rest of the output was cut" if result["output_truncated"] else "")
            return result
        except FolderError as error:
            if not isinstance(error, LinkError):
                outcome = "could not start"
            raise
        finally:
            if "key" in shown:
                terminal.end(shown["key"], outcome, ok)

    def call(self, name: str, args: dict[str, Any], **handlers: Any) -> dict[str, Any]:
        if self.on() and self._locked():
            raise FolderError("The app is locked, so the other computer is off limits.")
        if self.grant() is None:
            raise LinkError(f"{self.label} isn't connected right now." if self.on() else "Using another computer is switched off (Settings > Another computer).")
        try:
            return self._call(name, args, **handlers)
        except LinkError as error:
            self.state, self.error = "down", str(error)
            self._wake.set()  # look again soon, in the background
            raise

    def _call(
        self, name: str, args: dict[str, Any], *, approver: Callable[[Any], str] | None = None,
        on_output: Callable[[str], None] | None = None, stop_flag: Any = None,
    ) -> dict[str, Any]:
        settings = self._settings()
        address = str(settings.get(f"other_computer_address{self._slot}") or "")
        if not is_cable_address(address):
            raise LinkError("The other computer's address isn't valid.")
        host, _, port = address.rpartition(":")
        try:
            if is_ssh_address(address):
                host, port = self._tunnel.open(address)
            sock = socket.create_connection((host, int(port)), timeout=CONNECT_SECONDS)
        except TunnelError as error:
            raise LinkError(str(error)) from error
        except OSError as error:
            raise LinkError(f"{self.label} isn't reachable. Is it on, connected, and is its helper running?") from error
        try:
            channel = Channel(sock, self._code.get(), server=False)
        except (OSError, ValueError) as error:
            sock.close()
            raise LinkError("The pairing code can't be read.") from error
        pinger = None
        try:
            try:
                channel.greet()
            except LostError as error:
                if not is_ssh_address(address):
                    raise
                # Through SSH the connection opens even when nobody listens over there.
                raise LinkError(f"SSH works, but the helper on {self.label} didn't answer. Is its window open?") from error
            # This computer's keep-out list counts there too.
            channel.send({"k": "call", "call": name, "args": args, "keep_out": str(settings.get("computer_keep_out") or "")})
            pinger = Pinger(channel)
            heard = time.monotonic()
            stopping = False
            while True:
                if not stopping and stop_flag is not None and stop_flag.is_set():
                    channel.send({"k": "stop"})
                    stopping = True
                item = channel.receive(0.2)
                if item is None:
                    if time.monotonic() - heard > QUIET_SECONDS:
                        raise LinkError("The other computer stopped answering.")
                    continue
                kind = item.get("k")
                if kind == "output" and on_output is not None:
                    on_output(str(item.get("text") or ""))
                elif kind == "ask":
                    channel.send({"k": "answer", "n": item.get("n"), "yes": self._ask(name, args, item, approver)})
                elif kind == "done" and isinstance(item.get("result"), dict):
                    return item["result"]
                elif kind == "refused":
                    raise FolderError(str(item.get("text") or "The other computer refused that."))
                heard = time.monotonic()
        except FolderError:
            raise
        except (ValueError, KeyError) as error:
            raise LinkError("The other computer sent something unexpected.") from error
        finally:
            if pinger is not None:
                pinger.stop()
            channel.close()

    def _ask(self, name: str, args: dict[str, Any], item: dict[str, Any], approver: Callable[[Any], str] | None) -> bool:
        if approver is None or self._locked():
            return False
        if name == "run_command":
            # The card shows the command from this side, so what the person allows is what was asked.
            request: Any = CommandRequest(self.id, self.label, str(item.get("cwd") or ""), str(args["command"]).strip(), int(item.get("timeout") or 0), sign_in_warnings(str(args["command"])))
        else:
            request = FileRequest(command=str(item.get("text") or ""), folder_label=self.label, folder_id=self.id)
        return approver(request) in ("allow", "allow_session") and not self._locked()
