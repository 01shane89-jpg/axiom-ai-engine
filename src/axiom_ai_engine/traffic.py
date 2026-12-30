"""Which programs on this computer go online, and where to. It only watches.

Every two seconds, while the app is open and the person has switched it on, this reads the list of
open connections that Windows shows any program. Nothing is blocked, slowed or changed, and it needs
no administrator rights. The names of places come from what Windows itself looked up a moment ago, so
no question about them ever leaves the computer. On a computer where that list is empty (seen with a
VPN that answers look-ups itself) the start of the address is shown instead, and the page says so.

What it can't see is said on the page rather than hidden: a connection that opens and closes between
two looks, where UDP traffic goes (much of a browser's traffic), and anything while the app is closed.

For browsers, only the number of connections is kept, never the places: that would be a list of the
sites the person visited. The record stays in the data home, is dropped after thirty days, and can be
emptied at any time.
"""

from __future__ import annotations

import ctypes
import hashlib
import ipaddress
import json
import os
import re
import socket
import struct
import sys
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, NamedTuple

from .commands import run_process
from .fileio import atomic_write_json

LOOK_EVERY = 2.0
SAVE_EVERY = 60.0
NAMES_EVERY = 60.0
KEEP_DAYS = 30
LEARN_DAYS = 7       # until it has watched this many days, nothing is called new
MAX_PROGRAMS = 400
MAX_PLACES = 150
MAX_NAMES = 5000
BROWSERS = {"chrome", "msedge", "msedgewebview2", "firefox", "brave", "opera", "vivaldi", "iexplore", "arc", "librewolf", "chromium"}
HOME = "Your own network"
_TWO_PART = {"ac", "co", "com", "edu", "go", "gov", "ne", "net", "or", "org"}
NAMES_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Get-DnsClientCache | Where-Object { $_.Type -eq 1 -or $_.Type -eq 28 } | ForEach-Object { $_.Entry + ' ' + $_.Data }
"""


class Link(NamedTuple):
    pid: int
    near: tuple[str, int]
    far: tuple[str, int]


class Program(NamedTuple):
    path: str     # empty when Windows doesn't say, as for some of its own services
    exe: str
    title: str    # what the file says about itself: a claim, not a proof
    maker: str


def site(name: str) -> str:
    """The part of a place's name that says whose it is: a.b.example.co.jp -> example.co.jp."""
    parts = name.lower().strip(".").split(".")
    keep = 3 if len(parts) > 2 and len(parts[-1]) == 2 and parts[-2] in _TWO_PART else 2
    return ".".join(parts[-keep:])


def _address(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        found = ipaddress.ip_address(text.split("%")[0])
    except ValueError:
        return None
    return getattr(found, "ipv4_mapped", None) or found


def near_home(text: str) -> bool:
    """Another device of yours: the home network, a cable between computers, or Tailscale's own range."""
    found = _address(text)
    if found is None:
        return False
    return found.is_private or found.is_link_local or (found.version == 4 and found in ipaddress.ip_network("100.64.0.0/10"))


def unnamed(text: str) -> str:
    """A place whose name isn't known: the start of its address, so one company's many addresses stay one line."""
    found = _address(text)
    if found is None:
        return "An address it couldn't read"
    return "Addresses at " + (".".join(str(found).split(".")[:2]) + ".x.x" if found.version == 4 else ":".join(found.exploded.split(":")[:2]) + ":…")


def folder_kind(path: str) -> str:
    """Where the program sits, in words. A program that runs from Downloads or a temporary folder is worth a look."""
    low = path.lower().replace("/", "\\")
    if not low:
        return "Windows doesn't say where it is"
    if "\\temp\\" in low or "\\tmp\\" in low:
        return "a temporary folder"
    if "\\downloads\\" in low:
        return "your Downloads folder"
    if re.match(r"^[a-z]:\\windows\\", low):
        return "the Windows folder"
    if re.match(r"^[a-z]:\\program files( \(x86\))?\\", low):
        return "Program Files"
    return "your own user folder" if re.match(r"^[a-z]:\\users\\", low) else "another folder"


# ---- asking Windows -----------------------------------------------------------------------
class WindowsTable:
    """The connections Windows has open, and which program holds each. Read-only."""

    def __init__(self) -> None:
        from ctypes import wintypes

        self._w = wintypes
        self._ip = ctypes.WinDLL("iphlpapi", use_last_error=True)
        self._k = ctypes.WinDLL("kernel32", use_last_error=True)
        self._v = ctypes.WinDLL("version", use_last_error=True)
        self._ip.GetExtendedTcpTable.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL, wintypes.ULONG, ctypes.c_int, wintypes.ULONG]
        self._k.OpenProcess.argtypes, self._k.OpenProcess.restype = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE
        self._k.CloseHandle.argtypes = [wintypes.HANDLE]
        self._k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        self._k.CreateToolhelp32Snapshot.argtypes, self._k.CreateToolhelp32Snapshot.restype = [wintypes.DWORD, wintypes.DWORD], wintypes.HANDLE
        self._k.Process32FirstW.argtypes = self._k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        self._v.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p]
        self._v.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
        self._v.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
        self._about: dict[str, tuple[str, str]] = {}

    def _rows(self, family: int, size: int) -> list[bytes]:
        need = self._w.DWORD(0)
        self._ip.GetExtendedTcpTable(None, ctypes.byref(need), False, family, 5, 0)
        for _ in range(4):  # the table can grow between asking its size and reading it
            buffer = ctypes.create_string_buffer(need.value + 4096)
            need = self._w.DWORD(len(buffer))
            code = self._ip.GetExtendedTcpTable(buffer, ctypes.byref(need), False, family, 5, 0)
            if code == 0:
                count = struct.unpack_from("<I", buffer.raw, 0)[0]
                return [buffer.raw[4 + n * size: 4 + (n + 1) * size] for n in range(count)] if count else []
            if code != 122:
                raise OSError(code, "Windows didn't show its connections.")
        raise OSError("The list of connections kept changing.")

    def links(self) -> list[Link]:
        """Connections this computer opened itself. One that came in from outside is an open door, not this."""
        rows: list[tuple[int, int, tuple[str, int], tuple[str, int]]] = []
        port = lambda raw: struct.unpack(">H", raw[:2])[0]  # noqa: E731
        for row in self._rows(socket.AF_INET, 24):
            state, pid = struct.unpack_from("<I", row, 0)[0], struct.unpack_from("<I", row, 20)[0]
            rows.append((state, pid, (socket.inet_ntop(socket.AF_INET, row[4:8]), port(row[8:])), (socket.inet_ntop(socket.AF_INET, row[12:16]), port(row[16:]))))
        for row in self._rows(socket.AF_INET6, 56):
            state, pid = struct.unpack_from("<II", row, 48)
            rows.append((state, pid, (socket.inet_ntop(socket.AF_INET6, row[0:16]), port(row[20:])), (socket.inet_ntop(socket.AF_INET6, row[24:40]), port(row[44:]))))
        doors = {(pid, near[1]) for state, pid, near, _ in rows if state == 2}
        return [Link(pid, near, far) for state, pid, near, far in rows if state in (3, 5) and (pid, near[1]) not in doors]

    def _exes(self) -> dict[int, str]:
        w = self._w

        class Entry(ctypes.Structure):
            _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD), ("heap", ctypes.c_void_p), ("module", w.DWORD), ("threads", w.DWORD),
                        ("parent", w.DWORD), ("priority", w.LONG), ("flags", w.DWORD), ("exe", w.WCHAR * 260)]

        entry, found = Entry(), {}
        entry.size = ctypes.sizeof(Entry)
        snapshot = self._k.CreateToolhelp32Snapshot(2, 0)
        if snapshot in (None, ctypes.c_void_p(-1).value):
            return found
        try:
            more = self._k.Process32FirstW(snapshot, ctypes.byref(entry))
            while more:
                found[int(entry.pid)] = str(entry.exe)
                more = self._k.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            self._k.CloseHandle(snapshot)
        return found

    def _path(self, pid: int) -> str:
        handle = self._k.OpenProcess(0x1000, False, pid)
        if not handle:
            return ""
        try:
            size = self._w.DWORD(1024)
            text = ctypes.create_unicode_buffer(size.value)
            return text.value if self._k.QueryFullProcessImageNameW(handle, 0, text, ctypes.byref(size)) else ""
        finally:
            self._k.CloseHandle(handle)

    def _says(self, path: str) -> tuple[str, str]:
        if path in self._about:
            return self._about[path]
        answer = ("", "")
        size = self._v.GetFileVersionInfoSizeW(path, None)
        if size:
            data, spot, length = ctypes.create_string_buffer(size), ctypes.c_void_p(), self._w.UINT()
            if self._v.GetFileVersionInfoW(path, 0, size, data) and self._v.VerQueryValueW(data, "\\VarFileInfo\\Translation", ctypes.byref(spot), ctypes.byref(length)) and length.value >= 4:
                language, page = struct.unpack("<HH", ctypes.string_at(spot, 4))
                words = []
                for name in ("FileDescription", "CompanyName"):
                    ok = self._v.VerQueryValueW(data, f"\\StringFileInfo\\{language:04x}{page:04x}\\{name}", ctypes.byref(spot), ctypes.byref(length))
                    words.append(ctypes.wstring_at(spot).strip() if ok and length.value else "")
                answer = (words[0], words[1])
        self._about[path] = answer
        return answer

    def programs(self, pids: set[int]) -> dict[int, Program]:
        exes = self._exes()
        found = {}
        for pid in pids:
            path = self._path(pid)
            exe = path.rsplit("\\", 1)[-1] or exes.get(pid, "")
            if exe:
                found[pid] = Program(path, exe, *(self._says(path) if path else ("", "")))
        return found

    def names(self) -> dict[str, str]:
        done = run_process(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", NAMES_SCRIPT], timeout=30, errors_to_output=False, max_bytes=1024 * 1024)
        return read_names(done.output)


def read_names(text: str) -> dict[str, str]:
    """Lines of "name address" from Windows' own list of recent look-ups: address -> name."""
    found = {}
    for line in text.splitlines():
        name, _, address = line.strip().partition(" ")
        try:
            found[str(ipaddress.ip_address(address.strip()))] = name.lower().rstrip(".")
        except ValueError:
            continue
    return found


# ---- the record ---------------------------------------------------------------------------
class TrafficWatch:
    def __init__(self, home: Path, *, table: Callable[[], Any] | None = None, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.path = home / "network-watch.json"
        self._make = table or (WindowsTable if sys.platform == "win32" else None)
        self._table: Any = None
        self._clock = clock
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._open: set[Link] = set()
        self._who: dict[int, Program] = {}
        self._names: dict[str, str] = {}
        self._asked_names = float("-inf")
        self._nameless = False  # Windows was asked for names and had none at all
        self._saved = float("-inf")
        self._problem = ""
        self._data = self._load()

    @property
    def possible(self) -> bool:
        return self._make is not None

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data = data if isinstance(data, dict) else {}
        good = isinstance(data.get("programs"), dict) and isinstance(data.get("watched"), dict)
        return data if good else {"on": False, "since": "", "watched": {}, "programs": {}}

    def _save(self) -> None:
        atomic_write_json(self.path, self._data)
        self._saved = time.monotonic()

    def _today(self) -> str:
        return self._clock().astimezone().date().isoformat()

    # ---- on and off ----------------------------------------------------------------------
    def start(self) -> None:
        """When the app opens: carries on only if the person had switched it on."""
        with self._lock:
            if not self._data["on"] or not self.possible or (self._thread and self._thread.is_alive()):
                return
            self._stop = threading.Event()
            self._thread = threading.Thread(target=self._run, args=(self._stop,), name="traffic-watch", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=5)
        with self._lock:
            if self._data["on"]:
                self._save()

    def switch(self, on: bool) -> None:
        if on and not self.possible:
            raise ValueError("Only a Windows computer can be watched.")
        with self._lock:
            self._data["on"] = on
            if on and not self._data["since"]:
                self._data["since"] = self._clock().isoformat()
            self._save()
        if on:
            self.start()
        else:
            self.stop()

    def forget(self) -> None:
        """Empty the record. Watching goes on if it was on, and learns again from here."""
        with self._lock:
            on = self._data["on"]
            self._data = {"on": on, "since": self._clock().isoformat() if on else "", "watched": {}, "programs": {}}
            self._open = set()
            self._save()

    # ---- watching ------------------------------------------------------------------------
    def _run(self, stop: threading.Event) -> None:
        last = time.monotonic()
        while not stop.wait(LOOK_EVERY):
            now = time.monotonic()
            # After a sleep the gap is hours long; those hours were not watched.
            self.look(min(now - last, LOOK_EVERY * 3))
            last = now

    def look(self, seconds: float = LOOK_EVERY) -> None:
        """One look. A look that fails is not counted as watched."""
        try:
            if self._table is None:
                self._table = self._make()
            links = {link for link in self._table.links() if not _loop(link.far[0])}
            fresh = links - self._open
            pids = {link.pid for link in fresh}
            who = self._table.programs(pids) if pids else {}
            if any(not near_home(link.far[0]) and str(_address(link.far[0])) not in self._names for link in fresh) and time.monotonic() - self._asked_names > NAMES_EVERY:
                self._asked_names = time.monotonic()
                self._names.update(self._table.names())
                self._nameless = not self._names
                while len(self._names) > MAX_NAMES:
                    self._names.pop(next(iter(self._names)))
        except Exception as error:  # a watcher that dies quietly would look like a quiet network
            self._problem = str(error)[:200] or type(error).__name__
            return
        with self._lock:
            if not self._data["on"]:
                return
            self._problem = ""
            today = self._today()
            self._data["watched"][today] = round(self._data["watched"].get(today, 0) + seconds, 1)
            for link in fresh:
                self._note(link, who.get(link.pid), today)
            self._open = links
            if time.monotonic() - self._saved > SAVE_EVERY:
                self._tidy()
                self._save()

    def _note(self, link: Link, program: Program | None, today: str) -> None:
        program = program or Program("", "", "", "")
        stem = re.sub(r"\.exe$", "", program.exe, flags=re.I)
        own = link.pid == os.getpid()
        key = hashlib.sha256(("own" if own else (program.path or program.exe or "?").lower()).encode()).hexdigest()[:12]
        programs = self._data["programs"]
        if key not in programs:
            if len(programs) >= MAX_PROGRAMS:
                self._data["left_out"] = True
                return
            programs[key] = {"name": "This app" if own else (program.title or stem or "A program that had already closed")[:80], "exe": program.exe[:80], "maker": program.maker[:80],
                             "path": program.path, "browser": stem.lower() in BROWSERS, "first": today, "days": {}, "places": {}}
        entry = programs[key]
        entry["last"] = today
        entry["days"][today] = entry["days"].get(today, 0) + 1
        if entry["browser"]:
            return
        address = str(_address(link.far[0]))
        place = HOME if near_home(address) else site(self._names[address]) if address in self._names else unnamed(address)
        places = entry["places"]
        if place not in places:
            if len(places) >= MAX_PLACES:
                entry["more"] = True
                return
            places[place] = {"first": today, "times": 0}
        places[place]["last"] = today
        places[place]["times"] += 1

    def _tidy(self) -> None:
        oldest = (date.fromisoformat(self._today()) - timedelta(days=KEEP_DAYS)).isoformat()
        self._data["watched"] = {day: value for day, value in self._data["watched"].items() if day > oldest}
        for key, entry in list(self._data["programs"].items()):
            if entry["last"] <= oldest:
                del self._data["programs"][key]
                continue
            entry["days"] = {day: value for day, value in entry["days"].items() if day > oldest}
            entry["places"] = {name: value for name, value in entry["places"].items() if value["last"] > oldest}

    # ---- the page ------------------------------------------------------------------------
    def view(self) -> dict[str, Any]:
        with self._lock:
            today = self._today()
            days = [(date.fromisoformat(today) - timedelta(days=back)).isoformat() for back in range(6, -1, -1)]
            watched = self._data["watched"]
            learned = len([day for day, seconds in watched.items() if seconds >= 1800])  # a day counts from half an hour
            learning = learned < LEARN_DAYS
            learned_on = sorted(day for day, seconds in watched.items() if seconds >= 1800)[LEARN_DAYS - 1] if not learning else ""
            rows = []
            for key, entry in self._data["programs"].items():
                places = sorted(({"name": name, **value} for name, value in entry["places"].items()), key=lambda place: (place["last"], place["times"]), reverse=True)
                rows.append({"id": key, "name": entry["name"], "exe": entry["exe"], "maker": entry["maker"], "folder": folder_kind(entry["path"]), "browser": entry["browser"],
                             "first": entry["first"], "last": entry["last"], "today": entry["days"].get(today, 0), "week": sum(entry["days"].get(day, 0) for day in days),
                             "new": not learning and entry["first"] > learned_on and entry["first"] in days, "places": places[:40], "place_count": len(places), "more": bool(entry.get("more"))})
            rows.sort(key=lambda row: (row["new"], row["last"], row["week"]), reverse=True)
            return {"possible": self.possible, "on": bool(self._data["on"]), "since": self._data["since"], "problem": self._problem, "nameless": self._nameless, "learning": learning, "learned": min(learned, LEARN_DAYS), "learn_days": LEARN_DAYS,
                    "watched_today": round(watched.get(today, 0)), "watched_week": round(sum(watched.get(day, 0) for day in days)), "keep_days": KEEP_DAYS, "programs": rows, "left_out": bool(self._data.get("left_out"))}


def _loop(text: str) -> bool:
    """Talking to itself, or to nowhere."""
    found = _address(text)
    return found is None or found.is_loopback or found.is_unspecified
