"""Waking the other computer: the signal goes to its cable only, to a card learned by itself."""

from __future__ import annotations

import json
import types

import pytest

from axiom_ai_engine import remote as remote_module, wake as wake_module
from axiom_ai_engine.remote import ModelKey, RemoteModel
from axiom_ai_engine.server import Services
from axiom_ai_engine.wake import WakeBook, clean_mac, magic_packet, neighbour_mac, same_network, send_packet
from conftest import ScriptedClient, answer, tool_call

HOST, MINE, MAC = "192.168.50.2", "192.168.50.1", "02:11:22:33:44:55"
URL = f"http://{HOST}:8080"
WINDOWS_ARP = f"\r\nInterface: {MINE} --- 0xb\r\n  Internet Address      Physical Address      Type\r\n  {HOST}          02-11-22-33-44-55     dynamic\r\n"


@pytest.fixture
def asleep(home, monkeypatch):
    """A watcher whose other computer is asleep on the cable, with its card known."""
    watcher = RemoteModel(lambda: {"remote_model_url": URL}, ModelKey(home))
    watcher.wake_book.learn(HOST, MAC)
    watcher.net = {"awake": False}
    monkeypatch.setattr(remote_module, "own_address_for", lambda host: MINE)
    monkeypatch.setattr(remote_module, "connect", lambda host, port, seconds=1.5: ("open", 2) if watcher.net["awake"] else ("timeout", 1500))
    monkeypatch.setattr(watcher, "check", lambda: watcher._set("up", ""))
    return watcher


def test_the_packet_is_a_standard_wake_packet():
    packet = magic_packet(MAC)
    assert len(packet) == 102 and packet[:6] == b"\xff" * 6 and packet[6:12] == bytes.fromhex("021122334455")


@pytest.mark.parametrize("bad", ["", "ff:ff:ff:ff:ff:ff", "00:00:00:00:00:00", "01:00:5e:00:00:16", "02:11:22:33:44", "x"])
def test_only_one_real_card(bad):
    assert clean_mac(bad) == ""


def test_the_card_is_read_from_the_neighbour_table():
    assert neighbour_mac(HOST, lambda *a, **k: types.SimpleNamespace(stdout=WINDOWS_ARP)) == MAC
    other = WINDOWS_ARP.replace(HOST, "192.168.50.20")
    assert neighbour_mac(HOST, lambda *a, **k: types.SimpleNamespace(stdout=other)) == ""
    assert neighbour_mac("not-an-address; calc") == ""


def test_the_packet_never_leaves_the_cable(monkeypatch):
    sent = []

    class Socket:
        def __init__(self, *a): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def setsockopt(self, *a): pass
        def bind(self, where): sent.append(where)
        def sendto(self, data, where): sent.append(where)

    monkeypatch.setattr(wake_module.socket, "socket", Socket)
    send_packet(MINE, HOST, MAC)
    assert sent == [(MINE, 0), ("192.168.50.255", 9)]
    with pytest.raises(OSError):
        send_packet("10.1.1.7", HOST, MAC)  # the cable is out, so the way there is the house Wi-Fi
    assert len(sent) == 2 and not same_network("", HOST)


def test_the_book_is_for_one_computer(home):
    book = WakeBook(home)
    assert book.get(HOST) == ""
    book.learn(HOST, MAC)
    assert WakeBook(home).get(HOST) == MAC and book.get("192.168.50.9") == ""
    book.path.write_text("[broken")
    assert book.get(HOST) == ""


def test_it_wakes_and_says_so(asleep):
    sent = []

    def send(*where):
        sent.append(where)
        asleep.net["awake"] = len(sent) >= 3

    result = asleep.wake(send=send, pause=lambda s: None)
    assert result["awake"] and "is awake" in result["summary"] and sent == [(MINE, HOST, MAC)] * 3


def test_it_says_when_nothing_answers(asleep):
    result = asleep.wake(wait=0, send=lambda *a: None, pause=lambda s: None)
    assert not result["awake"] and "fully off" in result["summary"]
    asleep.wake_book.path.unlink()
    assert "learn it by myself" in asleep.wake(wait=0)["summary"]


def test_no_signal_without_the_cable_or_when_awake(asleep, monkeypatch):
    sent = []
    asleep.net["awake"] = True
    assert "already awake" in asleep.wake(send=lambda *a: sent.append(a))["summary"]
    asleep.net["awake"] = False
    monkeypatch.setattr(remote_module, "own_address_for", lambda host: "10.1.1.7")
    assert "isn't on the other computer's cable" in asleep.wake(send=lambda *a: sent.append(a))["summary"]
    assert not sent


def test_the_check_offers_to_wake_only_when_it_can(asleep):
    assert asleep.diagnose(cable=lambda host: False)["can_wake"] is True
    asleep.net["awake"] = True
    assert asleep.diagnose(cable=lambda host: True)["can_wake"] is False
    asleep.net["awake"] = False
    asleep.wake_book.path.unlink()
    assert asleep.diagnose(cable=lambda host: False)["can_wake"] is False


def test_sam_can_wake_it_only_when_one_is_set_up(home):
    services = Services(home)
    names = lambda team: [tool["function"]["name"] for tool in team.tools("lead")]
    plain = services.settings.load()
    assert "wake_other_computer" not in names(services.make_team(ScriptedClient([]), plain, None))
    wanted = {**plain, "remote_model_url": URL}
    assert "wake_other_computer" in names(services.make_team(ScriptedClient([]), wanted, None))
    assert "wake_other_computer" not in names(services.make_team(ScriptedClient([]), wanted, None, read_only=True))
    services.remote.wake = lambda: {"awake": True, "summary": "It is awake."}
    from axiom_ai_engine.agents import Run, run_turn

    client = ScriptedClient([tool_call("wake_other_computer"), answer("It's awake.")])
    team = services.make_team(client, wanted, None)
    run = Run("c000000000000")
    run_turn(team, run, [], "wake the other laptop", lambda *a: None)
    told = json.loads(next(m for m in client.calls[1]["messages"] if m.get("role") == "tool")["content"])
    assert told["awake"] and any("Woke the other computer" in str(e.get("summary")) for e in run.events)
