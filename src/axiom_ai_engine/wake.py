"""Wake the person's other computer when it is asleep.

The network card of a sleeping computer still listens for one thing: a "magic packet" holding
its own hardware address. That address is learned by itself while the other computer is awake
(from this computer's neighbour table) and kept in the data folder. Nothing is typed in.

The packet goes to one place only: the small network the other computer is on, and only when
this computer is on that same network. It holds no key and no words. It can wake a sleeping
computer; it can't sign in, unlock it, or start one that is fully off.
"""

from __future__ import annotations

import ipaddress
import json
import os
import platform
import re
import socket
import subprocess
from pathlib import Path
from typing import Any, Callable

WAKE_FILE = "other_computer_wake.json"
WAKE_PORT = 9
WAIT_SECONDS = 45
_MAC = re.compile(r"(?<![0-9a-f:-])((?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2})(?![0-9a-f:-])", re.IGNORECASE)


def same_network(mine: str, host: str) -> bool:
    """Both on one home network (the first three numbers match), so a wake packet can arrive."""
    try:
        return ipaddress.IPv4Address(host) in ipaddress.IPv4Network(f"{mine}/24", strict=False)
    except ValueError:
        return False


def clean_mac(text: str) -> str:
    """aa:bb:cc:dd:ee:ff for one real card; empty for a broadcast, group or empty address."""
    text = str(text or "").strip().lower().replace("-", ":")
    if not _MAC.fullmatch(text) or text == "00:00:00:00:00:00" or int(text[:2], 16) & 1:
        return ""
    return text


def neighbour_mac(host: str, run: Callable[..., Any] = subprocess.run) -> str:
    """The hardware address this computer already knows for host. Read only."""
    try:
        ipaddress.IPv4Address(host)
    except ValueError:
        return ""
    command = ["arp", "-a", host] if platform.system() == "Windows" else ["ip", "neigh", "show", host]
    flags = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}
    try:
        out = run(command, capture_output=True, text=True, timeout=3, **flags).stdout or ""
    except (OSError, subprocess.SubprocessError):
        return ""
    for line in out.splitlines():
        if host in line.split():
            found = _MAC.search(line)
            if found:
                return clean_mac(found.group(1))
    return ""


def magic_packet(mac: str) -> bytes:
    return b"\xff" * 6 + bytes.fromhex(clean_mac(mac).replace(":", "")) * 16


def send_packet(mine: str, host: str, mac: str) -> None:
    """One packet, out of the card that is on the other computer's network, to that network only."""
    if not clean_mac(mac) or not same_network(mine, host):
        raise OSError("not on the same network")
    everyone = str(ipaddress.IPv4Network(f"{host}/24", strict=False).broadcast_address)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as out:
        out.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        out.bind((mine, 0))
        out.sendto(magic_packet(mac), (everyone, WAKE_PORT))


class WakeBook:
    """Remembers the hardware address of the one other computer in Settings."""

    def __init__(self, home: Path) -> None:
        self.path = home / WAKE_FILE

    def get(self, host: str) -> str:
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ""
        if not isinstance(saved, dict) or not host or saved.get("host") != host:
            return ""
        return clean_mac(str(saved.get("mac") or ""))

    def learn(self, host: str, mac: str) -> None:
        mac = clean_mac(mac)
        if mac and mac != self.get(host):
            self.path.write_text(json.dumps({"host": host, "mac": mac}), encoding="utf-8")
