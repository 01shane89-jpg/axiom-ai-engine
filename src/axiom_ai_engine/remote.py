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
import platform
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from .safety import KEEP_HERE
from .wake import WAIT_SECONDS, WakeBook, neighbour_mac, same_network, send_packet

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


def connect(host: str, port: int, seconds: float = CONNECT_SECONDS) -> tuple[str, float]:
    """Open a connection once: 'open', 'refused' (the computer answered but nothing listens on that
    port), 'timeout' (no answer at all: asleep, off, cable out, or a firewall or VPN dropping it) or
    'unreachable' (no route from here). Also the time it took, in milliseconds."""
    began = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=seconds):
            outcome = "open"
    except ConnectionRefusedError:
        outcome = "refused"
    except (socket.timeout, TimeoutError):
        outcome = "timeout"
    except OSError:
        outcome = "unreachable"
    return outcome, round((time.monotonic() - began) * 1000)


def own_address_for(host: str) -> str:
    """This computer's address on the way to host (no packet is sent). Empty if there is no route."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect((host, 9))
            return probe.getsockname()[0]
    except OSError:
        return ""


def on_cable(host: str, run: Callable[..., Any] = subprocess.run) -> bool | None:
    """Does the other computer answer at the network-card level (ARP)? True even when its firewall
    drops everything else, so it tells 'there but blocking' from 'not there'. None if it can't be told.
    One fixed command with a checked numeric address, read only."""
    if not private_host(host):
        return None
    command = ["arp", "-a", host] if platform.system() == "Windows" else ["ip", "neigh", "show", host]
    try:
        out = run(command, capture_output=True, text=True, timeout=3).stdout or ""
    except (OSError, subprocess.SubprocessError):
        return None
    out = out.lower()
    if host not in out:
        return False
    return not any(word in out for word in ("failed", "incomplete", "no entries"))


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
        self.context = 0  # the other computer's served context per request (llama-server /props), 0 = unknown
        self.checked_at = 0.0
        self._stop = threading.Event()
        self._wake = threading.Event()
        self.wake_book = WakeBook(key.path.parent)  # the other computer's network card (wake.py)
        self._learned: set[str] = set()
        self._waking = threading.Lock()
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
        self.context = served_context(getter, url, self.headers())
        self._learn_card(urlsplit(url).hostname or "")
        return self._set("up", "")

    def _learn_card(self, host: str) -> None:
        """While it is awake, note its network card, so it can be woken later. Once per run."""
        if host in self._learned:
            return
        try:
            mac = neighbour_mac(host)
            if mac:
                self.wake_book.learn(host, mac)
                self._learned.add(host)
        except OSError:  # a full or locked disk must not stop the chat
            pass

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

    def diagnose(self, *, cable: Callable[[str], bool | None] = on_cable) -> dict[str, Any]:
        """Check the other computer now, step by step, in plain words: is it set up, is it on the cable,
        does its model server answer, does it take the key. Read only. Also updates the background
        watcher, so chat switches at once."""
        settings = self._settings()
        url = str(settings.get("remote_model_url") or "")
        steps: list[dict[str, Any]] = []
        if not url:
            return {"connected": False, "summary": "No other computer is set up (Settings, other computer's model).", "steps": steps}
        parts = urlsplit(url)
        host, port = parts.hostname or "", parts.port or 80
        mine = own_address_for(host)
        steps.append({"step": "route", "ok": bool(mine), "detail": f"This computer reaches {host} from {mine}." if mine else f"No network route to {host}: the cable or network is not connected here."})
        seen = cable(host) if mine else None
        outcome, ms = connect(host, port) if mine else ("unreachable", 0)
        if outcome == "open":
            seen = True
        if seen is not None:
            steps.append({"step": "cable", "ok": bool(seen), "detail": "The other computer answers on the network." if seen else "Nothing answers at that address: it is asleep, off, or the cable is out."})
        port_words = {
            "open": f"Its model server port {port} is open ({ms} ms).",
            "refused": f"The other computer is there, but nothing listens on port {port}: its model server is not running.",
            "timeout": f"Port {port} gives no answer. " + ("The computer is on the cable, so either its model server has stopped (Windows then drops the connection instead of refusing it) or a firewall or VPN is blocking it. On the other computer, check the model server is running, then that the VPN allows local network connections and the cable network is Private." if seen else "It is asleep, off, or something blocks it."),
            "unreachable": f"Port {port} can't be reached from here.",
        }
        steps.append({"step": "port", "ok": outcome == "open", "detail": port_words[outcome]})
        if outcome == "open":
            state = self.check()  # the real model call, with the key; also updates chat at once
            steps.append({"step": "model", "ok": state == "up", "detail": f"The model answers: {self.model}." if state == "up" else self.error})
        else:
            self.mark_down(port_words[outcome])
        seen_awake = outcome in ("open", "refused")
        connected = all(step["ok"] for step in steps)
        summary = (f"Connected: chat runs on the other computer ({self.model})." if connected
                   else next(step["detail"] for step in steps if not step["ok"]) + " Until then chat uses this computer's own model.")
        can_wake = not seen_awake and same_network(mine, host) and bool(self.wake_book.get(host))
        return {"connected": connected, "address": host, "summary": summary, "steps": steps, "can_wake": can_wake}

    def wake(self, *, wait: float = WAIT_SECONDS, send: Callable[[str, str, str], None] = send_packet,
             pause: Callable[[float], None] = time.sleep) -> dict[str, Any]:
        """Wake the other computer over the cable and wait until it answers. In plain words."""
        url = str(self._settings().get("remote_model_url") or "")
        if not url:
            return {"awake": False, "summary": "No other computer is set up (Settings, other computer's model)."}
        parts = urlsplit(url)
        host, port = parts.hostname or "", parts.port or 80
        if connect(host, port)[0] in ("open", "refused"):
            return {"awake": True, "summary": "The other computer is already awake. " + self._model_words()}
        mine = own_address_for(host)
        if not same_network(mine, host):
            return {"awake": False, "summary": "This computer isn't on the other computer's cable right now, so a wake signal can't reach it. Check the cable. If it is plugged in, the other computer is fully off or its network card is asleep too: press its power button."}
        mac = self.wake_book.get(host)
        if not mac:
            return {"awake": False, "summary": "I don't know the other computer's network card yet. I learn it by myself the next time it is awake and connected."}
        if not self._waking.acquire(blocking=False):
            return {"awake": False, "summary": "I'm already waking it. Give it a moment."}
        try:
            began = time.monotonic()
            while True:
                try:
                    send(mine, host, mac)
                except OSError:
                    return {"awake": False, "summary": "The wake signal couldn't be sent: the cable connection just dropped."}
                if connect(host, port)[0] in ("open", "refused"):
                    took = round(time.monotonic() - began)
                    return {"awake": True, "seconds": took, "summary": f"The other computer is awake ({took} seconds). " + self._model_words()}
                if time.monotonic() - began >= wait:
                    return {"awake": False, "summary": f"I sent the wake signal for {round(wait)} seconds and it didn't answer. It may be fully off, which this can't wake, or awake with its model server stopped. Press its power button."}
                pause(1)
        finally:
            self._waking.release()

    def _model_words(self) -> str:
        return f"Chat runs on it ({self.model})." if self.check() == "up" else self.error

    def status(self) -> dict[str, Any]:
        # The address is the person's own setting; the key is never part of this.
        return {"state": self.state, "error": self.error, "model": self.model if self.state == "up" else "", "url": self.url}


def must_stay(messages: list[dict[str, Any]]) -> bool:
    """Does this hold text that may not leave this computer? (See safety.KEEP_HERE.)"""
    return any(KEEP_HERE in str(item.get("content") or "") for item in messages)


def served_context(getter: Callable[..., tuple[int, Any]], url: str, headers: dict[str, str]) -> int:
    """How much one request may hold on that server: llama-server's /props n_ctx (per slot).
    0 when it doesn't say, and the setting's own context_size is used instead."""
    try:
        code, payload = getter(f"{url}/props", headers=headers)
        n_ctx = int(((payload or {}).get("default_generation_settings") or {}).get("n_ctx") or 0) if code == 200 else 0
    except (TypeError, ValueError, AttributeError, OSError):
        return 0
    return n_ctx if 2048 <= n_ctx <= 262144 else 0


class FallbackClient:
    """Ask the other computer first. If it fails before any words arrive, mark it down
    and answer with this computer's model (when that one is running)."""

    def __init__(self, primary: Any, fallback: Callable[[], Any | None], on_fail: Callable[[str], None]) -> None:
        self.primary = primary
        self._fallback = fallback
        self._on_fail = on_fail
        self.model = getattr(primary, "model", "")
        self.used = "remote"

    @property
    def context_size(self) -> int:
        """The other computer's window while it answers; once this computer's model has taken
        over, 0, so the conversation is trimmed to this computer's own setting again."""
        return int(getattr(self.primary, "context_size", 0) or 0) if self.used == "remote" else 0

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
