"""The sealed browser machine: only ours, always clean, never without the VPN."""

from __future__ import annotations

import ast
import json
import re
import sys
import time

import pytest

from axiom_ai_engine import sealed_vm
from axiom_ai_engine.desktop import DesktopError
from axiom_ai_engine.sealed_net import NetError
from axiom_ai_engine.sealed_vm import NAME, SealedBrowser, SealedError, VirtualBox, seed_files, viso
from test_desktop import Asker, make
from test_server import app, request  # noqa: F401  (fixture)

OURS, THEIRS = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"


class Machine:
    def __init__(self) -> None:
        self.vms, self.on, self.done = {THEIRS: "Ubuntu"}, set(), []

    def host_only(self): return "Host-Only", "192.168.56.1"
    def names(self): return dict(self.vms)
    def running(self, vm_id): return vm_id in self.on
    def wait_off(self, vm_id, seconds): return vm_id not in self.on

    def create(self, folder, raw, seed, adapter):
        self.vms[OURS] = NAME
        return OURS

    def start(self, vm_id, *, window):
        self.on.add(vm_id)
        self.done.append(("start", vm_id, window))

    def stop(self, vm_id): self.on.discard(vm_id)

    def delete(self, vm_id):
        self.vms.pop(vm_id)
        self.done.append(("delete", vm_id))

    def __getattr__(self, name):
        return lambda *args: self.done.append((name, *args))


class FakeLink:
    def __init__(self, folder, address) -> None:
        self.folder, self.address, self.said, self.up, self.fail = folder, address, [], False, ""
        FakeLink.last = self

    def make_keys(self):
        for name in ("key", "key.pub", "known_hosts", "machine", "machine.pub"):
            (self.folder / name).write_text(name)

    def wait(self, seconds, stopped): pass

    def do(self, command, text="", timeout=0):
        self.said.append((command, text))
        if "poweroff" in command:
            FakeLink.machine.on.clear()
        if "python3" in command:
            return '{"ok": true}'
        return "step: done\n" if "step.sh" in command and not FakeLink.broken else "E: broken\n"

    def opened(self):
        """The address in the last page step: it goes in as data, never on a command line."""
        command, text = self.said[-1]
        assert "http" not in command
        return json.loads(ast.literal_eval(re.search(r"json\.loads\((['\"].*['\"])\)\)\)\)\n$", text)[1]))["url"]

    def open_tunnel(self, port): self.up = port > 0
    def tunnel_up(self): return self.up
    def close_tunnel(self): self.up = False


@pytest.fixture
def sealed(tmp_path, monkeypatch):
    machine, vpn, locked = Machine(), ["10.2.0.2"], [False]
    FakeLink.machine, FakeLink.broken = machine, False
    monkeypatch.setattr(sealed_vm, "download_image", lambda folder, say, stopped: _write(folder / "image"))
    monkeypatch.setattr(sealed_vm, "unpack_image", lambda archive, folder: _write(folder / "disk.raw"))
    monkeypatch.setattr(sealed_vm, "FREE_GB", 0)

    def address():
        if not vpn[0]:
            raise NetError("The VPN (X) is off, so the sealed browser has no internet.")
        return vpn[0]

    browser = SealedBrowser(tmp_path, dict, lambda: locked[0], lambda *args, **kwargs: None, machine=machine, vpn=address, link=FakeLink)
    browser.test = (machine, vpn, locked)
    return browser


def _write(path):
    path.write_text("x")
    return path


def finish(browser, doing):
    browser.begin(doing)
    deadline = time.monotonic() + 10
    while browser.status()["doing"] and time.monotonic() < deadline:
        time.sleep(0.01)
    return browser.status()["error"]


def test_set_up_open_close_and_remove(sealed):
    machine, vpn, _ = sealed.test
    with pytest.raises(SealedError, match="set up"):
        sealed.open("https://a.test")
    assert finish(sealed, "setup") == "" and sealed.ready()
    assert ("start", OURS, False) in machine.done and ("snapshot", OURS) in machine.done and ("detach_seed", OURS) in machine.done
    assert sorted(path.name for path in sealed.folder.iterdir()) == ["key", "key.pub", "known_hosts", "machine.pub", "state.json"]  # nothing left lying around
    assert sealed.proxy.only is None and sealed.proxy.port == 0

    machine.done.clear()
    sealed.open("https://a.test/x?y=1")
    assert machine.done == [("restore", OURS), ("start", OURS, True)] and sealed.is_open()  # clean, in a window
    assert FakeLink.last.opened() == "https://a.test/x?y=1"
    sealed.open("https://b.test")  # already open: another tab
    assert len(machine.done) == 2
    for bad in ("file:///etc/passwd", "https://a.test\nrm", "https://a.test/a b", "javascript:1", ""):
        with pytest.raises(SealedError):
            sealed.open(bad)
    sealed.close()
    assert not sealed.is_open() and machine.on == set() and machine.done[-1] == ("restore", OURS) and sealed.proxy.port == 0

    assert finish(sealed, "remove") == "" and machine.vms == {THEIRS: "Ubuntu"} and not sealed.folder.exists()
    assert all(THEIRS not in step for step in machine.done)


def test_no_vpn_no_browsing_and_locked_means_off(sealed):
    machine, vpn, locked = sealed.test
    vpn[0] = ""
    assert "VPN" in finish(sealed, "setup") and OURS not in machine.vms
    vpn[0] = "10.2.0.2"
    assert finish(sealed, "setup") == ""
    machine.done.clear()
    vpn[0] = ""
    with pytest.raises(NetError):
        sealed.open("https://a.test")
    assert machine.done == []
    vpn[0] = "10.2.0.2"
    sealed.open("https://a.test")
    locked[0] = True
    with pytest.raises(NetError, match="locked"):
        sealed.proxy._connect("a.test", 443)  # an open window loses its internet too
    with pytest.raises(SealedError, match="locked"):
        sealed.open("https://a.test")
    with pytest.raises(SealedError, match="locked"):
        sealed.begin("update")


def test_a_failed_set_up_is_said_and_can_go_on_or_start_over(sealed, monkeypatch):
    machine, _, _ = sealed.test
    FakeLink.broken = True
    assert "Installing" in finish(sealed, "setup") and not sealed.ready() and machine.on == set()
    # The second try goes on with the same machine and downloads nothing; the third starts over.
    monkeypatch.setattr(sealed_vm, "download_image", lambda *args: pytest.fail("downloaded again"))
    assert "Installing" in finish(sealed, "setup") and ("delete", OURS) not in machine.done
    monkeypatch.setattr(sealed_vm, "download_image", lambda folder, say, stopped: _write(folder / "image"))
    assert "Installing" in finish(sealed, "setup") and ("delete", OURS) in machine.done
    machine.done.clear()
    FakeLink.broken = False
    assert finish(sealed, "setup") == "" and ("delete", OURS) not in machine.done and sealed.ready()
    assert sorted(path.name for path in sealed.folder.iterdir()) == ["key", "key.pub", "known_hosts", "machine.pub", "state.json"]
    # The id alone isn't enough: a machine with another name is not ours.
    machine.vms[OURS] = "Work"
    with pytest.raises(SealedError):
        sealed.open("https://a.test")
    finish(sealed, "remove")
    assert OURS in machine.vms


def test_what_is_sent_arrives_byte_for_byte():
    """Windows' text mode turned every line ending into two characters, which bash can't read."""
    told = sealed_vm.run([sys.executable, "-c", "import sys; print(sys.stdin.buffer.read().hex()); print('é')"], text="set -e\nécho\n")
    assert told.split("\n")[0] == "set -e\nécho\n".encode().hex() and "\r" not in told
    with pytest.raises(SealedError, match="^first$"):
        sealed_vm.run([sys.executable, "-c", "import sys; print('first\\nsecond', file=sys.stderr); sys.exit(1)"])


def test_virtualbox_answers(monkeypatch):
    said = {"hostonlyifs": "Name:            Other\nIPAddress:       10.0.0.1\nNetworkMask:     255.0.0.0\n\nName:            VirtualBox Host-Only Ethernet Adapter\nIPAddress:       192.168.56.1\nNetworkMask:     255.255.255.0\n",
            "vms": f'"Ubuntu one" {{{THEIRS}}}\n"{NAME}" {{{OURS}}}\n', "runningvms": f'"{NAME}" {{{OURS}}}\n'}
    monkeypatch.setattr(sealed_vm, "run", lambda args, **kwargs: said[args[2]])
    box = VirtualBox("VBoxManage")
    assert box.host_only() == ("VirtualBox Host-Only Ethernet Adapter", "192.168.56.1")
    assert box.names() == {THEIRS: "Ubuntu one", OURS: NAME} and box.running(OURS) and not box.running(THEIRS)


def test_first_start_disc(tmp_path):
    files = seed_files("ssh-ed25519 AAA", "PRIVATE\nKEY\n", "ssh-ed25519 BBB", "192.168.56.5")
    network = json.loads(files["network-config"])["ethernets"]["lan"]
    assert network["addresses"] == ["192.168.56.5/24"] and set(network) == {"match", "addresses", "link-local"}  # no gateway, no DNS
    assert files["user-data"].startswith("#cloud-config\n") and json.loads(files["user-data"].split("\n", 1)[1])["ssh_pwauth"] is False
    assert "'/user-data=" in viso({"user-data": tmp_path / "user-data"})
    with pytest.raises(SealedError):
        viso({"user-data": tmp_path / "it's"})


def test_assist_opens_listed_sites_only_in_there(sealed):
    backend, ask, desktop, do = make(assist_risky_sites=".test", assist_blocked="keepout.example")
    desktop._sealed = sealed
    with pytest.raises(DesktopError, match="high-risk"):
        do("open_website", url="https://a.test")  # not set up: still blocked
    assert finish(sealed, "setup") == ""
    result, line = do("open_website", url="https://a.test/x")
    assert "sealed browser" in line and "sealed browser" in ask.asked[0] and FakeLink.last.opened() == "https://a.test/x"
    do("open_website", url="https://normal.example")
    assert backend.done == [("open_url", "https://normal.example")]  # everything else as before
    with pytest.raises(DesktopError, match="keep-out"):
        do("open_website", url="https://a.keepout.example")
    said = len(FakeLink.last.said)
    with pytest.raises(DesktopError, match="was no"):
        desktop.call("open_website", {"url": "https://b.test"}, Asker("deny"))
    sealed.test[1][0] = ""
    sealed.close()
    with pytest.raises(DesktopError, match="VPN.*anywhere else"):
        do("open_website", url="https://b.test")
    assert len(FakeLink.last.said) == said and len(backend.done) == 1


def test_routes(app):  # noqa: F811
    server, services, _ = app
    assert json.loads(request(server, "GET", "/api/sealed-browser")[1])["ready"] is False
    assert request(server, "POST", "/api/sealed-browser/open", {"url": "https://a.test"})[0] == 409
    assert request(server, "POST", "/api/sealed-browser/format", {})[0] in (404, 405)
    assert request(server, "POST", "/api/guard/on", {"pin": "4821"})[0] == 200
    assert request(server, "POST", "/api/guard/lock", {})[0] == 200
    assert request(server, "GET", "/api/sealed-browser")[0] == 423 and request(server, "POST", "/api/sealed-browser/setup", {})[0] == 423
