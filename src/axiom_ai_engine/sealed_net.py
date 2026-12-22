"""The only way out of the sealed browser machine (see sealed_vm.py): a small web proxy.

The machine has no internet route of its own. It reaches this proxy through the encrypted
link the app opens to it, so nothing here listens beyond this computer.

- Only while the VPN is up: the internet route must leave through the VPN's adapter, and each
  connection is tied to the VPN's own address. If the VPN drops, connections fail; they never
  go out over the normal connection.
- Only public web addresses, ports 80 and 443. The name is looked up once and that address is
  checked and used, so a name can't be switched to a device on the home network in between.
"""

from __future__ import annotations

import ipaddress
import re
import select
import socket
import subprocess
import sys
import threading
import time
from typing import Callable
from urllib.parse import urlsplit

MAX_HEAD = 32 * 1024
MAX_CONNECTIONS = 200
IDLE_SECONDS = 120
CONNECT_SECONDS = 15
HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,251}[A-Za-z0-9])?")


class NetError(RuntimeError):
    pass


def route_address() -> str:
    """This computer's own address on the internet route. Nothing is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("1.1.1.1", 443))
            return probe.getsockname()[0]
        except OSError:
            raise NetError("There is no internet connection.") from None


def adapter_addresses(adapter: str) -> list[str]:
    """IPv4 addresses netsh lists for a network adapter, its gateway included (Windows). The
    caller looks for this computer's own address in use, which a gateway never is."""
    if sys.platform != "win32":
        return []
    # netsh answers in a fraction of a second; PowerShell's network commands took up to 7 seconds.
    try:
        done = subprocess.run(["netsh.exe", "interface", "ipv4", "show", "addresses", f"name={adapter}"], stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=20, creationflags=0x08000000)
    except (OSError, subprocess.TimeoutExpired):
        return []  # not known to be up counts as off
    return re.findall(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d./])", done.stdout) if done.returncode == 0 else []


class Vpn:
    """Says which address to leave from, or refuses."""

    def __init__(self, adapter: Callable[[], str], route: Callable[[], str] = route_address, addresses: Callable[[str], list[str]] = adapter_addresses, keep: float = 30) -> None:
        self._adapter, self._route, self._addresses, self._keep = adapter, route, addresses, keep
        self._lock = threading.Lock()
        self._known: tuple[str, str, float] = ("", "", 0.0)

    def address(self) -> str:
        adapter = self._adapter().strip()
        if not adapter:
            raise NetError("No VPN is chosen in Settings.")
        leaving = self._route()
        with self._lock:
            name, address, checked = self._known
            # The route is looked at every time; which adapter it belongs to only now and then.
            if (name, address) != (adapter, leaving) or time.monotonic() - checked >= self._keep:
                if leaving not in self._addresses(adapter):
                    self._known = ("", "", 0.0)
                    raise NetError(f"The VPN ({adapter}) is off, so the sealed browser has no internet.")
                self._known = (adapter, leaving, time.monotonic())
        return leaving


def public_address(host: str, port: int) -> str:
    try:
        found = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise NetError("That address wasn't found.") from None
    for item in found:
        address = ipaddress.ip_address(item[4][0])
        if address.is_global and not address.is_multicast:
            return str(address)
    raise NetError("That address is on a private network.")


class SealedProxy:
    def __init__(self, vpn: Callable[[], str], resolve: Callable[[str, int], str] = public_address, ports: tuple[int, ...] = (80, 443)) -> None:
        self._vpn, self._resolve, self._ports = vpn, resolve, ports
        self.only: set[str] | None = None  # while the machine is being set up: just these hosts
        self._server: socket.socket | None = None
        self._open: set[socket.socket] = set()
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)

    @property
    def port(self) -> int:
        return self._server.getsockname()[1] if self._server else 0

    def start(self) -> int:
        if self._server is None:
            self._server = socket.create_server(("127.0.0.1", 0), backlog=64)
            threading.Thread(target=self._accept, args=(self._server,), daemon=True, name="sealed-proxy").start()
        return self.port

    def stop(self) -> None:
        server, self._server = self._server, None
        if server:
            server.close()
        with self._lock:
            for item in list(self._open):
                _shut(item)

    def _accept(self, server: socket.socket) -> None:
        while self._server is server:
            try:
                client, _ = server.accept()
            except OSError:
                return
            if not self._slots.acquire(blocking=False):
                client.close()
                continue
            threading.Thread(target=self._serve, args=(client,), daemon=True, name="sealed-proxy-link").start()

    def _serve(self, client: socket.socket) -> None:
        upstream = None
        with self._lock:
            self._open.add(client)
        try:
            client.settimeout(CONNECT_SECONDS)
            head, rest = _read_head(client)
            try:
                host, port, first = _plan(head)
                upstream = self._connect(host, port)
            except (NetError, ValueError) as error:
                body = f"{error}\n".encode()
                client.sendall(b"HTTP/1.1 403 Refused\r\nContent-Type: text/plain; charset=utf-8\r\nConnection: close\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
                return
            with self._lock:
                self._open.add(upstream)
            if self._server is None:
                return  # stopped while connecting
            if first:
                upstream.sendall(first + rest)
            else:
                client.sendall(b"HTTP/1.1 200 Connected\r\n\r\n")
                if rest:
                    upstream.sendall(rest)
            _relay(client, upstream)
        except OSError:
            pass
        finally:
            for item in filter(None, (client, upstream)):
                with self._lock:
                    self._open.discard(item)
                item.close()
            self._slots.release()

    def _connect(self, host: str, port: int) -> socket.socket:
        if port not in self._ports:
            raise NetError("Only normal web ports are allowed.")
        if self.only is not None and host.lower() not in self.only:
            raise NetError("Not needed for setting up.")
        leaving = self._vpn()
        address = self._resolve(host, port)
        try:
            return socket.create_connection((address, port), timeout=CONNECT_SECONDS, source_address=(leaving, 0))
        except OSError:
            raise NetError("That site didn't answer.") from None


def _shut(item: socket.socket) -> None:
    try:
        item.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _read_head(client: socket.socket) -> tuple[bytes, bytes]:
    data = b""
    while b"\r\n\r\n" not in data:
        block = client.recv(4096)
        if not block or len(data) > MAX_HEAD:
            raise OSError("no request")
        data += block
    head, rest = data.split(b"\r\n\r\n", 1)
    return head, rest


def _plan(head: bytes) -> tuple[str, int, bytes]:
    """(host, port, first bytes for the site). Nothing to send first for an encrypted link."""
    lines = head.decode("latin-1").split("\r\n")
    method, target, version = (lines[0].split(" ") + ["", ""])[:3]
    if method == "CONNECT":
        host, _, port = target.rpartition(":")
        first = b""
    else:
        parts = urlsplit(target)
        if parts.scheme != "http" or not parts.hostname or not version.startswith("HTTP/1."):
            raise ValueError("Only web pages are allowed.")
        host, port = parts.hostname, str(parts.port or 80)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        kept = [line for line in lines[1:] if not re.match(r"(?:proxy-[a-z-]+|connection|keep-alive)\s*:", line, re.I)]
        first = "\r\n".join([f"{method} {path} {version}", *kept, "Connection: close", "", ""]).encode("latin-1")
    if not HOST.fullmatch(host) or not port.isdigit():
        raise ValueError("That isn't a web address.")
    return host, int(port), first


def _relay(one: socket.socket, two: socket.socket) -> None:
    for item in (one, two):
        item.settimeout(IDLE_SECONDS)
    while True:
        ready, _, _ = select.select([one, two], [], [], IDLE_SECONDS)
        if not ready:
            return
        for item in ready:
            block = item.recv(65536)
            if not block:
                return
            (two if item is one else one).sendall(block)
