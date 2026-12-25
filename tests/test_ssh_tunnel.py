"""The other computer through SSH. A small stand-in program takes ssh's place and passes bytes on."""

from __future__ import annotations

import sys
import time

import pytest
from test_other_computer import OTHER, Pair

from axiom_ai_engine import helper, ssh_tunnel
from axiom_ai_engine.config import DEFAULT_SETTINGS, SettingsError, validate_settings
from axiom_ai_engine.folders import FolderError
from axiom_ai_engine.other_computer import Channel, is_cable_address

FAKE = """
import socket, sys, threading
local, port = int(sys.argv[1]), int(sys.argv[2])
if sys.argv[3] == "stranger":
    print("Warning: something", file=sys.stderr)
    sys.exit("Host key verification failed.")
def pump(a, b):
    try:
        while data := a.recv(65536):
            b.sendall(data)
    except OSError:
        pass
    for end in (a, b):
        try: end.shutdown(socket.SHUT_RDWR)
        except OSError: pass
server = socket.create_server(("127.0.0.1", local))
while True:
    near, _ = server.accept()
    try:
        far = socket.create_connection(("127.0.0.1", port))
    except OSError:
        near.close()
        continue
    for ends in ((near, far), (far, near)):
        threading.Thread(target=pump, args=ends, daemon=True).start()
"""


@pytest.fixture
def through(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(ssh_tunnel, "ssh_command", lambda name, local, port: started.append(name) or [sys.executable, "-c", FAKE, str(local), str(port), name])
    pair = Pair(tmp_path)
    pair.settings["other_computer_address"] = f"ssh:den:{pair.helper.port}"
    pair.started = started
    yield pair
    pair.link.stop()
    pair.helper.close()


def test_one_tunnel_carries_everything_and_comes_back(through):
    assert through.link.check() == "up", through.link.error
    assert through.files.read_file(OTHER, "Users/me/run.py")["text"] == "find me\n"
    assert through.started == ["den"]
    through.link._tunnel._process.kill()
    through.link._tunnel._process.wait(5)
    assert through.link.check() == "up" and through.started == ["den", "den"]
    with pytest.raises(FolderError):
        through.files.read_file(OTHER, "Users/me/.ssh/id_rsa")


def test_switching_off_ends_it(through):
    through.link.check()
    process = through.link._tunnel._process
    through.settings["other_computer"] = False
    assert through.link.check() == "off" and process.poll() is not None


def test_why_it_did_not_work_is_said(through):
    through.settings["other_computer_address"] = "ssh:stranger:8095"
    assert through.link.check() == "down" and "Host key verification failed" in through.link.error
    through.settings["other_computer_address"] = f"ssh:den:{through.helper.port}"
    through.helper.close()
    time.sleep(0.6)
    assert through.link.check() == "down" and "Is its window open" in through.link.error


def test_a_helper_that_stays_silent_is_not_called_something_else(through, monkeypatch):
    # On Windows a closed port can take its time to say no, so nothing comes at all.
    monkeypatch.setattr(Channel, "_line", lambda self, wait, limit: None)
    assert through.link.check() == "down" and "Is its window open" in through.link.error


def test_only_a_plain_name_and_a_port():
    assert is_cable_address("ssh:den:8095") and is_cable_address("ssh:den-away.home:1")
    for bad in ("ssh:den", "ssh:-oProxyCommand=x:8095", "ssh:me@den:8095", "ssh:den x:8095", "ssh:den:0", "ssh:den:70000", "ssh:den:8095\n", "127.0.0.1:8095"):
        assert not is_cable_address(bad), bad
    with pytest.raises(SettingsError):
        validate_settings({**DEFAULT_SETTINGS, "other_computer_address": "ssh:-x:8095"})


def test_ssh_asks_nothing_and_opens_one_port_here(monkeypatch):
    monkeypatch.setattr(ssh_tunnel.shutil, "which", lambda name: "/bin/ssh")
    command = ssh_tunnel.ssh_command("den", 5000, 8095)
    assert command[-4:] == ["-L", "127.0.0.1:5000:127.0.0.1:8095", "--", "den"]
    assert {"BatchMode=yes", "StrictHostKeyChecking=yes", "ExitOnForwardFailure=yes"} <= set(command)
    monkeypatch.setattr(ssh_tunnel.shutil, "which", lambda name: None)
    with pytest.raises(ssh_tunnel.TunnelError):
        ssh_tunnel.ssh_command("den", 5000, 8095)


def test_the_helper_takes_its_own_address_only_for_both(monkeypatch, tmp_path):
    monkeypatch.setenv("AXIOM_AI_ENGINE_HOME", str(tmp_path))
    for listen, only in (("127.0.0.1", "192.168.50.1"), ("192.168.50.2", "127.0.0.1"), ("0.0.0.0", "0.0.0.0")):
        with pytest.raises(SystemExit):
            helper.main(["--listen", listen, "--only", only])
    monkeypatch.setattr(helper.Helper, "serve", lambda self: None)
    assert helper.main(["--listen", "127.0.0.1", "--only", "127.0.0.1", "--port", "0"]) == 0
