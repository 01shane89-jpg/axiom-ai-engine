"""The starter: lets the owner's phone open the app while it is closed.

The phone page (door.py) only runs while the app is open. This small program runs from
sign-in to sign-out and stands at the same port, 127.0.0.1:8791, whenever the app is closed. It
can do one thing: start the app on this computer, with a fixed command, for the owner. It knows
no chats, files, settings or model, and nothing a phone sends reaches the command.

The same checks as the door apply (doorstep.py): over ``tailscale serve`` only, a person on the
list, their own signed-in session, and the page's own origin. A member can see that the app is
closed but can't open it. With "Phones and other people" off, nothing listens.

The computer has to be awake and signed in to Windows. Off until you add it yourself:
    python -m axiom_ai_engine.starter --on     start it now and at every sign-in
    python -m axiom_ai_engine.starter --off    take it away again (a running one stops by itself)
"""

from __future__ import annotations

import argparse
import json
import socket
import subprocess
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from importlib import resources
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from .config import data_home
from .doorstep import DOOR_PORT, HEADERS, LET_GO, STARTER, DoorError, DoorServer, caller, one, own_page, session_token
from .fileio import read_text_shared
from .people import People

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "Sam starter"
LOOK_AGAIN_SECONDS = 3.0
OPENING_SECONDS = 120.0  # how long the app may take to open its own door
MAX_LOG = 64 * 1024
FILES = {
    "/": ("starter.html", "text/html; charset=utf-8"),
    "/reel": ("starter.html", "text/html; charset=utf-8"),  # "Open Sam" on the website; no site may frame it
    "/starter.js": ("starter.js", "text/javascript; charset=utf-8"),
    "/door.css": ("door.css", "text/css; charset=utf-8"),
    "/avatar.js": ("avatar.js", "text/javascript; charset=utf-8"),
    "/logo.png": ("logo.png", "image/png"),
    "/logo-small.png": ("logo-small.png", "image/png"),
    "/plex-sans.woff2": ("plex-sans.woff2", "font/woff2"),
    "/plex-mono.woff2": ("plex-mono.woff2", "font/woff2"),
}


def windowless_python() -> str:
    python = Path(sys.executable)
    quiet = python.with_name("pythonw.exe")
    return str(quiet if sys.platform == "win32" and quiet.is_file() else python)


def open_app() -> None:
    """The same as "Start Axiom AI Engine.cmd". It must outlive the starter."""
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    subprocess.Popen([windowless_python(), "-m", "axiom_ai_engine"], cwd=Path(__file__).resolve().parents[2], creationflags=flags,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class Starter:
    def __init__(self, home: Path, *, port: int = DOOR_PORT, launch: Callable[[], None] = open_app, keep_going: Callable[[], bool] = lambda: True,
                 look_again: float = LOOK_AGAIN_SECONDS, opening: float = OPENING_SECONDS) -> None:
        self.home, self.port, self.launch, self.keep_going = Path(home), port, launch, keep_going
        self.look_again, self.opening = look_again, opening
        self.people = People(home)
        self._leave = threading.Event()
        self._lock = threading.Lock()
        self._asked_by = ""

    def assistant(self) -> str:
        try:
            return str(json.loads(read_text_shared(self.home / "settings.json")).get("assistant_name") or "Sam")
        except (OSError, ValueError, AttributeError):
            return "Sam"

    def note(self, what: str, **more: Any) -> None:
        """What it did, in starter.log. Never names, addresses or sessions."""
        path = self.home / "starter.log"
        try:
            if path.is_file() and path.stat().st_size > MAX_LOG:
                path.replace(path.with_suffix(".old.log"))
            with path.open("a", encoding="utf-8") as log:
                log.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "what": what, **more}) + "\n")
        except OSError:
            pass

    def ask(self, person_id: str) -> None:
        """Two taps, or two devices, still open the app once."""
        with self._lock:
            if not self._leave.is_set():
                self._asked_by = person_id
                self._leave.set()

    def step_aside(self) -> None:
        self._leave.set()

    def run(self) -> None:
        while self.keep_going():
            if not self.people.on() or not self._stand():
                time.sleep(self.look_again)

    def _stand(self) -> bool:
        """Hold the port until someone asks or the app wants it. False when the app has it."""
        self._leave.clear()
        self._asked_by = ""
        try:
            server = DoorServer(("127.0.0.1", self.port), make_starter_handler(self))
        except OSError:
            return False
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, name="starter", daemon=True).start()
        while not self._leave.wait(self.look_again) and self.people.on() and self.keep_going():
            pass
        server.shutdown()
        server.server_close()  # the app needs this port
        if self._asked_by:
            self.note("asked", person=self._asked_by)
            try:
                self.launch()
            except OSError as error:
                self.note("failed", kind=type(error).__name__)
                return True
        if self._leave.is_set():
            opened = self._wait_for_app()
            if self._asked_by:
                self.note("opened" if opened else "not_opened")
        return True

    def _wait_for_app(self) -> bool:
        """So a second request can't start a second copy while the first is still opening."""
        until = time.monotonic() + self.opening
        while time.monotonic() < until and self.keep_going():
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.5).close()
                return True
            except OSError:
                time.sleep(min(0.5, self.look_again))
        return False


def make_starter_handler(starter: Starter) -> type[BaseHTTPRequestHandler]:
    people = starter.people

    class Handler(BaseHTTPRequestHandler):
        server_version = STARTER
        sys_version = ""
        timeout = 15

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send(self, status: int, payload: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(payload)))
            for name, value in HEADERS.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(payload)

        def _json(self, value: dict[str, Any], status: int = HTTPStatus.OK) -> None:
            self._send(status, json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _handle(self, method: str) -> None:
            path = urlsplit(self.path).path
            if (method, path) == ("POST", LET_GO):  # the app on this computer, never a device
                if one(self.headers, "Host") != f"127.0.0.1:{self.server.server_address[1]}" or one(self.headers, "X-Sam") != "let-go" or self.headers.get("Tailscale-User-Login"):
                    raise DoorError(403, "Not from here.")
                self._json({"ok": True})
                starter.step_aside()
                return
            person = caller(people, self.headers)
            if method == "GET" and path in FILES:
                name, kind = FILES[path]
                self._send(HTTPStatus.OK, resources.files("axiom_ai_engine").joinpath("ui", name).read_bytes(), kind)
                return
            signed_in = people.signed_in(person, session_token(self.headers))
            owner = person["role"] == "owner"
            if (method, path) == ("GET", "/api/starter"):
                self._json({"assistant": starter.assistant(), "owner": owner, "signed_in": signed_in})
                return
            if (method, path) == ("POST", "/api/open"):
                own_page(people, self.headers)
                if not owner:
                    raise DoorError(403, "Only the owner can open the app.")
                if not signed_in:
                    raise DoorError(401, "Sign in first.")
                self._json({"opening": True}, HTTPStatus.ACCEPTED)
                starter.ask(person["id"])
                return
            # "closed" sends a phone page that was already open to the page above.
            self._json({"error": f"{starter.assistant()} is closed on the computer.", "closed": True}, HTTPStatus.SERVICE_UNAVAILABLE)

        def _dispatch(self, method: str) -> None:
            try:
                self._handle(method)
            except DoorError as error:
                self._json({"error": error.message}, error.status)
            except (ConnectionError, TimeoutError):
                pass  # the phone went away
            except Exception as error:  # noqa: BLE001  - say nothing about the inside
                starter.note("error", kind=type(error).__name__)
                self._json({"error": "Something went wrong."}, HTTPStatus.INTERNAL_SERVER_ERROR)

        def do_GET(self) -> None:
            self._dispatch("GET")

        def do_POST(self) -> None:
            self._dispatch("POST")

        def do_DELETE(self) -> None:
            self._dispatch("DELETE")

    return Handler


# ---- at sign-in (Windows): one value of this Windows user's own, also shown in Task Manager ----
def at_sign_in() -> bool:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, RUN_NAME)
            return True
    except FileNotFoundError:
        return False


def set_at_sign_in(on: bool) -> None:
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if on:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, f'"{windowless_python()}" -m axiom_ai_engine.starter')
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="axiom_ai_engine.starter", description="Lets your phone open the app while it is closed.")
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--on", action="store_true", help="start it now and at every sign-in")
    choice.add_argument("--off", action="store_true", help="take it away again")
    args = parser.parse_args(argv)
    if (args.on or args.off) and sys.platform != "win32":
        parser.error("--on and --off are for Windows")
    if args.on:
        set_at_sign_in(True)
        subprocess.Popen([windowless_python(), "-m", "axiom_ai_engine.starter"], creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print("On: your phone can open the app while this computer is awake and signed in.")
        return 0
    if args.off:
        set_at_sign_in(False)
        print("Off: a running starter stops within a few seconds.")
        return 0
    Starter(data_home(), keep_going=at_sign_in if sys.platform == "win32" else lambda: True).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
