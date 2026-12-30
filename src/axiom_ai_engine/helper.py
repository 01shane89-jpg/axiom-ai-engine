"""The helper: lets the assistant on ONE other computer of yours use this one.

    python -m axiom_ai_engine.helper --listen 192.168.50.2 --only 192.168.50.1

It listens on that one address, answers that one computer, and only when it knows the pairing
code this window shows. The rules are applied HERE, whatever the other side says: places that
hold passwords, keys and sign-ins stay shut, Windows and this program can't be changed, every
change keeps a backup, and commands and risky changes wait for the person's Allow, which shows
on the other computer. Every step is listed in this window and in helper/audit.jsonl.
Close this window and it is off.
"""

from __future__ import annotations

import argparse
import queue
import socket
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .audit import AuditLog
from .commands import CommandRunner
from .computer import Computer
from .config import DEFAULT_SETTINGS, SettingsStore, data_home
from .folders import COMPUTER_ID, FileTools, FolderError, FolderRegistry
from .other_computer import CALLS, QUIET_SECONDS, Channel, LinkError, PairingCode, Pinger, new_code
from .remote import private_host
from .sysinfo import SystemInfo
from .wall import look

DEFAULT_PORT = 8095
OWN = "127.0.0.1"  # this computer itself: then only its SSH server hands connections on
MAX_AT_ONCE = 8


class Helper:
    def __init__(
        self, home: Path, listen: str, only: str, port: int = DEFAULT_PORT, *, off_limits: list[Path] | None = None,
        root: Path | None = None, person: Path | None = None, say: Callable[[str], None] = lambda text: None, system: SystemInfo | None = None,
    ) -> None:
        self.home = home / "helper"
        self.home.mkdir(parents=True, exist_ok=True)
        self.only = only
        self.code = PairingCode(self.home)
        self.audit = AuditLog(self.home)
        self.say = say
        self.system = system or SystemInfo()
        self._settings = SettingsStore(home)  # of the app on this computer, if it is used here too
        # First this program, then what is shut altogether: its data (the code is in there) and what the person named.
        self._own = [Path(__file__).resolve().parents[2], home, *(off_limits or [])]
        self._root, self._person = root, person
        self._slots = threading.BoundedSemaphore(MAX_AT_ONCE)
        self._closing = threading.Event()
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform == "win32":
            # Otherwise another program could listen on the same port at the same time.
            self._server.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind((listen, port))
        self._server.listen(MAX_AT_ONCE)
        self._server.settimeout(0.5)
        self.port = self._server.getsockname()[1]

    # ---- connections -------------------------------------------------------------------
    def serve(self) -> None:
        while not self._closing.is_set():
            try:
                sock, (host, _port) = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            if host != self.only or not self._slots.acquire(blocking=False):
                sock.close()
                if host != self.only:
                    self._note("refused", ok=False, why=f"a connection from {host}")
                continue
            threading.Thread(target=self._answer, args=(sock,), daemon=True).start()

    def close(self) -> None:
        self._closing.set()
        self._server.close()

    def _note(self, step: str, *, ok: bool, why: str = "", **fields: Any) -> None:
        self.audit.record("helper", step=step, ok=ok, why=why or None, **fields)
        detail = next((str(fields[key]) for key in ("command", "path") if fields.get(key)), "")
        self.say(f"{datetime.now():%H:%M:%S}  {step}  {detail[:200]}{'' if ok else '  NOT DONE'}{'  ' + why if why else ''}".rstrip())

    def _answer(self, sock: socket.socket) -> None:
        channel = pinger = None
        gone = threading.Event()  # Stop was pressed, or the other computer went away
        try:
            channel = Channel(sock, self.code.get(), server=True)
            try:
                channel.greet()
            except (LinkError, ValueError) as error:
                self._note("refused", ok=False, why=str(error))
                return
            ask = channel.receive(30)
            if not ask or ask.get("k") != "call":
                return
            pinger = Pinger(channel)
            answers: queue.Queue[dict[str, Any]] = queue.Queue()
            threading.Thread(target=self._listen, args=(channel, answers, gone), daemon=True).start()
            channel.send(self._do(ask, channel, answers, gone))
        except (LinkError, ValueError, OSError):
            pass  # the other side is gone: _listen has stopped what ran
        finally:
            gone.set()
            if pinger is not None:
                pinger.stop()
            if channel is not None:
                channel.close()
            else:
                sock.close()
            self._slots.release()

    def _listen(self, channel: Channel, answers: queue.Queue, gone: threading.Event) -> None:
        heard = time.monotonic()
        while not gone.is_set() and not self._closing.is_set():
            try:
                item = channel.receive(0.5)
            except (LinkError, ValueError):
                break
            if item is None:
                if time.monotonic() - heard > QUIET_SECONDS:
                    break
                continue
            heard = time.monotonic()
            if item.get("k") == "stop":
                break
            if item.get("k") == "answer":
                answers.put(item)
        gone.set()

    # ---- one step ----------------------------------------------------------------------
    def _tools(self, keep_out: str) -> tuple[Computer, FileTools]:
        mine = self._settings.load()
        words = "\n".join(part for part in (str(mine.get("computer_keep_out") or ""), keep_out) if part)
        settings = {**DEFAULT_SETTINGS, "memory_vault": mine.get("memory_vault"), "tests_folder": mine.get("tests_folder"), "whole_computer": True, "computer_keep_out": words}
        computer = Computer(lambda: settings, self._own, self._root, self._person)
        # No folder list and no vault: only the computer itself, under its rules.
        return computer, FileTools(FolderRegistry(self.home, None, computer), self.home / "backups")

    def _do(self, ask: dict[str, Any], channel: Channel, answers: queue.Queue, gone: threading.Event) -> dict[str, Any]:
        name, args = str(ask.get("call") or ""), ask.get("args")
        if name not in CALLS or not isinstance(args, dict) or not set(args) <= CALLS[name]:
            self._note(name[:40], ok=False, why="not something the helper does")
            return {"k": "refused", "text": "The helper on the other computer doesn't do that. Is it the same version?"}
        asked = 0
        note = {"path": args.get("path") or args.get("name"), "command": args.get("command")}

        def approver(request: Any) -> str:
            nonlocal asked
            asked += 1
            channel.send({"k": "ask", "n": asked, "text": request.command, "cwd": request.cwd, "timeout": request.timeout})
            while not gone.is_set():
                try:
                    answer = answers.get(timeout=0.25)
                except queue.Empty:
                    continue
                if answer.get("n") == asked:
                    self._note("the person said " + ("yes" if answer.get("yes") is True else "no"), ok=True, **note)
                    return "allow" if answer.get("yes") is True else "deny"
            return "deny"

        try:
            result = self._run(name, args, str(ask.get("keep_out") or ""), channel, approver, gone)
        except FolderError as error:
            self._note(name, ok=False, why=str(error)[:200], **note)
            return {"k": "refused", "text": str(error)}
        except Exception as error:  # noqa: BLE001  - one odd request must not end the helper
            self._note(name, ok=False, why=type(error).__name__, **note)
            return {"k": "refused", "text": f"That failed on the other computer: {type(error).__name__}"}
        if name != "about":
            self._note(name, ok=result.get("ran", True), **note)
        return {"k": "done", "result": result}

    def _run(self, name: str, args: dict[str, Any], keep_out: str, channel: Channel, approver: Callable[[Any], str], gone: threading.Event) -> dict[str, Any]:
        computer, files = self._tools(keep_out)
        if name == "about":
            return {"root": computer.anyway().path, "home": computer.home}
        if name == "system_status":
            return self.system.report(str(args.get("view") or "overview"), str(args.get("filter") or ""))
        if name == "security_wall":
            return look()
        if name == "undo_change":
            return files.undo_change(str(args.get("change_id") or ""))
        if name == "run_command":
            return CommandRunner(files, _Out(channel, gone)).run(
                COMPUTER_ID, str(args.get("command") or ""), path=str(args.get("path") or "."), timeout=int(args.get("timeout") or 0), approver=approver, stop_flag=gone)
        if name in ("write_file", "edit_file"):
            args = {**args, "approver": approver}
        return getattr(files, name)(COMPUTER_ID, **args)


class _Out:
    """Stands in for the terminal window: what a command prints goes to the other computer as it comes."""

    def __init__(self, channel: Channel, gone: threading.Event) -> None:
        self._channel, self._gone = channel, gone

    def start(self, command: str, place: str) -> tuple[str, threading.Event]:
        return "", threading.Event()

    def output(self, key: str, text: str) -> None:
        try:
            self._channel.send({"k": "output", "text": text})
        except LinkError:
            self._gone.set()

    def end(self, key: str, outcome: str, ok: bool) -> None:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="axiom_ai_engine.helper", description="Let the assistant on one other computer of yours use this one.")
    parser.add_argument("--listen", required=True, help="This computer's own address on the cable, home network or Tailscale, e.g. 192.168.50.2")
    parser.add_argument("--only", required=True, help="The one computer that may connect, e.g. 192.168.50.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--off-limits", action="append", default=[], metavar="PATH", help="A folder or file to keep shut altogether. Can be given more than once.")
    parser.add_argument("--new-code", action="store_true", help="Make a new pairing code. The old one stops working.")
    args = parser.parse_args(argv)
    if not (args.listen == args.only == OWN) and not (private_host(args.listen) and private_host(args.only)):
        parser.error(f"--listen and --only must be home-network or Tailscale numbers, like 192.168.50.2, or both {OWN} to be reached through SSH")
    folders = [Path(folder) for folder in args.off_limits]
    if missing := [str(folder) for folder in folders if not folder.is_absolute() or not folder.exists()]:
        parser.error("--off-limits needs the full path of a folder or file that exists: " + ", ".join(missing))
    try:
        helper = Helper(data_home(), args.listen, args.only, args.port, off_limits=[folder.resolve() for folder in folders], say=lambda text: print(text, flush=True))
    except OSError as error:
        print(f"Could not listen on {args.listen}:{args.port} ({error}). Is that network connected, and is the helper already running?", file=sys.stderr)
        return 1
    if args.new_code or not helper.code.is_set():
        code = new_code()
        helper.code.set(code)
        print(f"\nPairing code, to type once on the other computer (Settings > Another computer):\n\n    {code}\n\nIt is shown only now. To make a new one, start with --new-code.\n")
    print(f"The helper is on at {args.listen}:{helper.port}, for {args.only} only. Close this window to turn it off.", flush=True)
    try:
        helper.serve()
    except KeyboardInterrupt:
        pass
    finally:
        helper.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
