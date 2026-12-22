"""The sealed browser's way out: VPN only, public web addresses only."""

from __future__ import annotations

import http.server
import socket
import subprocess
import sys
import threading

import pytest

from axiom_ai_engine.sealed_net import NetError, SealedProxy, Vpn, adapter_addresses, public_address, route_address


@pytest.fixture
def site():
    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.server.seen = (self.path, dict(self.headers))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"hello")

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def ask(proxy, text):
    with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as link:
        link.sendall(text.encode())
        data = b""
        while block := link.recv(4096):
            data += block
        return data.decode()


def make(site, vpn=lambda: "127.0.0.1", resolve=lambda host, port: "127.0.0.1"):
    proxy = SealedProxy(vpn, resolve, ports=(site.server_port,))
    proxy.start()
    return proxy


def test_pages_go_through_and_proxy_headers_dont(site):
    proxy = make(site)
    answer = ask(proxy, f"GET http://a.example:{site.server_port}/x?y=1 HTTP/1.1\r\nHost: a.example\r\nProxy-Connection: keep-alive\r\n\r\n")
    assert answer.startswith("HTTP/1.0 200") and answer.endswith("hello")
    path, headers = site.seen
    assert path == "/x?y=1" and headers["Connection"] == "close" and "Proxy-Connection" not in headers
    link = f"CONNECT a.example:{site.server_port} HTTP/1.1\r\n\r\nGET /z HTTP/1.0\r\n\r\n"
    assert ask(proxy, link).startswith("HTTP/1.1 200 Connected") and site.seen[0] == "/z"
    proxy.stop()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", proxy.port or 1), timeout=1)


def test_refusals_never_reach_the_site(site):
    def off():
        raise NetError("The VPN (X) is off")

    site.seen = None
    good = f"CONNECT a.example:{site.server_port} HTTP/1.1\r\n\r\n"
    proxy = make(site, vpn=off)
    assert "403" in ask(proxy, good) and "VPN" in ask(proxy, good)
    proxy.stop()
    proxy = make(site, resolve=public_address)
    for host in ("127.0.0.1", "localhost", "192.168.0.1", "10.0.0.1", "169.254.1.1", "100.64.0.1", "0.0.0.0", "2130706433", "[::1]"):
        assert "403" in ask(proxy, f"CONNECT {host}:{site.server_port} HTTP/1.1\r\n\r\n"), host
    assert "ports" in ask(proxy, "CONNECT a.example:22 HTTP/1.1\r\n\r\n")
    for bad in ("GET /x HTTP/1.1\r\n\r\n", "GET ftp://a.example/ HTTP/1.1\r\n\r\n", "CONNECT nonsense HTTP/1.1\r\n\r\n", "x\r\n\r\n"):
        assert "403" in ask(proxy, bad), bad
    proxy.stop()
    proxy = make(site)
    proxy.only = {"deb.example"}
    assert "403" in ask(proxy, good)
    assert "200" in ask(proxy, good.replace("a.example", "deb.example") + "GET / HTTP/1.0\r\n\r\n")
    proxy.stop()


def test_vpn_is_checked_each_time(monkeypatch):
    monkeypatch.setattr("axiom_ai_engine.sealed_net.time.monotonic", lambda: 100.0)  # Windows' clock ticks slowly: two looks can share a tick
    route, up = ["10.2.0.2"], [["10.2.0.2"]]
    vpn = Vpn(lambda: "TestVPN", lambda: route[0], lambda name: up[0])
    assert vpn.address() == "10.2.0.2"
    route[0] = "192.168.1.20"  # the VPN dropped and the normal connection took over
    with pytest.raises(NetError, match="is off"):
        vpn.address()
    route[0] = "10.2.0.2"
    assert vpn.address() == "10.2.0.2"
    up[0] = []
    vpn._keep = 0
    with pytest.raises(NetError):
        vpn.address()
    with pytest.raises(NetError, match="chosen"):
        Vpn(lambda: "").address()


@pytest.mark.skipif(sys.platform != "win32", reason="asks Windows")
def test_windows_names_the_adapter_in_use():
    address = route_address()
    name = subprocess.run(["powershell.exe", "-NoProfile", "-Command", f"(Get-NetIPAddress -IPAddress {address}).InterfaceAlias"], capture_output=True, text=True, timeout=60).stdout.strip()
    assert name and address in adapter_addresses(name)
    assert adapter_addresses("No Such Adapter") == []
    assert Vpn(lambda: name).address() == address
