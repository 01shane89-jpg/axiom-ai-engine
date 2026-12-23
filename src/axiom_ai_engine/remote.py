"""Chat with a model on another computer of yours (for example a second laptop at home).

Off by default. One private address only (home network 10.x, 172.16-31.x, 192.168.x, or
Tailscale's 100.64-127.x), written as numbers so no name lookup can send it elsewhere.
The model key is sent as a Bearer token, kept in its own file in the data folder, and
never shown, logged or returned by the API.

The other computer can be away for days. A background check notices that within about
half a minute, and chat goes back to this computer's own model without a long wait at
each message. If a call fails before any words arrive, that turn is answered here.
"""

from __future__ import annotations

import ipaddress
import os
import socket
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from .safety import KEEP_HERE

CHECK_SECONDS = 30
CONNECT_SECONDS = 1.5
KEY_FILE = "model_key"
MAX_KEY = 512


HOME_NETWORKS = tuple(ipaddress.IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10"))


def private_host(host: str | None) -> bool:
    """A numeric home-network or Tailscale address. Never a name, never the internet."""
    try:
        address = ipaddress.IPv4Address(host or "")
    except ValueError:
        return False
    return any(address in net for net in HOME_NETWORKS)


def is_remote_model_url(url: str) -> bool:
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        return False
    return parts.scheme == "http" and private_host(parts.hostname) and port is not None and not parts.username and not parts.password and parts.path in ("", "/") and not parts.query and not parts.fragment


def reachable(url: str, seconds: float = CONNECT_SECONDS) -> bool:
    """Can a connection be opened at all? On a home network this answers in milliseconds,
    and a computer that is away fails within the short wait instead of a long one."""
    parts = urlsplit(url)
    try:
        with socket.create_connection((parts.hostname, parts.port or 80), timeout=seconds):
            return True
    except OSError:
        return False


class ModelKey:
    """The key the model server asks for. Its own file, never in settings.json."""

    def __init__(self, home: Path) -> None:
        self.path = home / KEY_FILE

    def get(self) -> str:
        try:
            return self.path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return ""

    def is_set(self) -> bool:
        return bool(self.get())

    def set(self, key: str) -> None:
        key = str(key or "").strip()
        if len(key) > MAX_KEY or any(ch.isspace() or not ch.isprintable() for ch in key):
            raise ValueError("That key isn't valid: no spaces, at most 512 characters.")
        if not key:
            self.path.unlink(missing_ok=True)
            return
        temp = self.path.with_suffix(".tmp")
        temp.write_text(key, encoding="utf-8")
        os.replace(temp, self.path)


class RemoteModel:
    """Watches the other computer's model server in the background."""

    def __init__(self, settings: Callable[[], dict[str, Any]], key: ModelKey, *, get: Callable[..., tuple[int, Any]] | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self._settings = settings
        self._key = key
        self._get = get
        self._clock = clock
        self._lock = threading.Lock()
        self.state = "off"  # off | checking | up | down
        self.error = ""
        self.url = ""
        self.model = ""
        self.checked_at = 0.0
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        # Called (with the state) after every check, so the app can free or reload this
        # computer's own model. Must be quick and must not raise.
        self.on_check: Callable[[str], None] | None = None

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="remote-model", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=5)

    def recheck(self) -> None:
        """Settings changed: look again now."""
        with self._lock:
            if self.state != "off":
                self.state = "checking"
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.check()
            except Exception as error:  # the watcher must never stop the app
                self._set("down", f"Check failed: {type(error).__name__}")
            self._wake.wait(CHECK_SECONDS)
            self._wake.clear()

    def check(self) -> str:
        settings = self._settings()
        url = str(settings.get("remote_model_url") or "")
        wanted = str(settings.get("remote_model_name") or "")
        if not url:
            self.url, self.model = "", ""
            return self._set("off", "")
        self.url = url
        if not reachable(url):
            return self._set("down", "The other computer isn't reachable. Chat uses this computer's model.")
        from .engine import _get, external_model_ids

        getter = self._get or _get
        code, payload = getter(f"{url}/v1/models", headers=self.headers())
        if code == 401:
            return self._set("down", "The other computer refused the model key.")
        if code != 200:
            return self._set("down", "No model server answered on the other computer.")
        names = external_model_ids(payload)
        if wanted and wanted not in names:
            return self._set("down", f"The other computer has no model called {wanted!r}.")
        self.model = wanted or (names[0] if names else "local")
        return self._set("up", "")

    def headers(self) -> dict[str, str]:
        key = self._key.get()
        return {"Authorization": f"Bearer {key}"} if key else {}

    def mark_down(self, reason: str) -> None:
        self._set("down", reason)
        self._wake.set()  # look again soon, in the background

    def _set(self, state: str, error: str) -> str:
        with self._lock:
            self.state, self.error, self.checked_at = state, error, self._clock()
        if self.on_check is not None:
            try:
                self.on_check(state)
            except Exception:  # the watcher must never stop the app
                pass
        return state

    def up(self) -> bool:
        return self.state == "up" and bool(self.url)

    def status(self) -> dict[str, Any]:
        # The address is the person's own setting; the key is never part of this.
        return {"state": self.state, "error": self.error, "model": self.model if self.state == "up" else "", "url": self.url}


def must_stay(messages: list[dict[str, Any]]) -> bool:
    """Does this hold text that may not leave this computer? (See safety.KEEP_HERE.)"""
    return any(KEEP_HERE in str(item.get("content") or "") for item in messages)


class FallbackClient:
    """Ask the other computer first. If it fails before any words arrive, mark it down
    and answer with this computer's model (when that one is running)."""

    def __init__(self, primary: Any, fallback: Callable[[], Any | None], on_fail: Callable[[str], None]) -> None:
        self.primary = primary
        self._fallback = fallback
        self._on_fail = on_fail
        self.model = getattr(primary, "model", "")
        self.used = "remote"

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None, on_text: Callable[[str], None] | None = None, **options: Any) -> dict[str, Any]:
        from .llm import LLMError

        if must_stay(messages):  # callers use this computer's model for these; this is the last gate
            here = self._fallback()
            if here is None:
                raise LLMError("this chat stays on this computer, and this computer's own model isn't running.")
            self.used = "local"
            return here.chat(messages, tools, on_text, **options)
        streamed = False

        def relay(text: str) -> None:
            nonlocal streamed
            streamed = True
            if on_text is not None:
                on_text(text)

        try:
            return self.primary.chat(messages, tools, relay if on_text is not None else None, **options)
        except LLMError as error:
            self._on_fail("The other computer stopped answering. Chat uses this computer's model.")
            backup = None if streamed else self._fallback()
            if backup is None:
                raise
            self.used = "local"
            return backup.chat(messages, tools, on_text, **options)

    def prime(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> None:
        prime = getattr(self.primary, "prime", None)
        if prime is not None and not must_stay(messages):
            prime(messages, tools)
