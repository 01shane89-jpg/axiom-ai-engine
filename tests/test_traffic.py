from __future__ import annotations

import json
import socket
import sys
from datetime import datetime, timedelta, timezone

import pytest

from axiom_ai_engine import traffic
from axiom_ai_engine.traffic import HOME, NAMES_SCRIPT, Link, Program, TrafficWatch, folder_kind, near_home, read_names, site, unnamed
from test_server import app, request  # noqa: F401  (fixture)

NOW = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
OVEN = Program("C:\\Program Files\\Oven\\oven.exe", "oven.exe", "Oven timer", "Bakery Ltd")
WEB = Program("C:\\Program Files\\Mozilla Firefox\\firefox.exe", "firefox.exe", "Firefox", "Mozilla")


class Table:
    def __init__(self):
        self.now, self.who, self.book, self.asked = [], {1: OVEN, 2: WEB}, {"93.184.216.34": "api.bakery.co.jp"}, 0

    def links(self):
        if isinstance(self.now, Exception):
            raise self.now
        return self.now

    def programs(self, pids):
        return {pid: self.who[pid] for pid in pids if pid in self.who}

    def names(self):
        self.asked += 1
        return self.book


def link(pid=1, far="93.184.216.34", near=50000):
    return Link(pid, ("192.168.0.2", near), (far, 443))


@pytest.fixture
def watch(tmp_path, monkeypatch):
    monkeypatch.setattr(traffic, "LOOK_EVERY", 3600)  # the tests look by hand
    table, clock = Table(), {"now": NOW}
    made = TrafficWatch(tmp_path, table=lambda: table, clock=lambda: clock["now"])
    made.table, made.time = table, clock
    made.switch(True)
    yield made
    made.stop()


def rows(watch):
    return {row["name"]: row for row in watch.view()["programs"]}


def test_it_is_off_until_switched_on_and_stays_as_left(tmp_path, monkeypatch):
    monkeypatch.setattr(traffic, "LOOK_EVERY", 3600)
    table = Table()
    first = TrafficWatch(tmp_path, table=lambda: table)
    first.start()
    assert first.view()["on"] is False and first._thread is None
    table.now = [link()]
    first.look()
    assert not first.view()["programs"] and not first.path.exists()
    first.switch(True)
    first.look()
    first.stop()
    again = TrafficWatch(tmp_path, table=lambda: table)
    assert again.view()["on"] is True and len(again.view()["programs"]) == 1
    again.switch(False)
    assert TrafficWatch(tmp_path, table=lambda: table).view()["on"] is False


def test_a_connection_is_counted_once_while_it_stays_open(watch):
    watch.table.now = [link()]
    watch.look()
    watch.look()
    watch.table.now = [link(), link(near=50001)]
    watch.look()
    row = rows(watch)["Oven timer"]
    assert row["today"] == 2 and row["maker"] == "Bakery Ltd" and row["folder"] == "Program Files"
    assert [(place["name"], place["times"]) for place in row["places"]] == [("bakery.co.jp", 2)]
    assert watch.view()["watched_today"] > 0


def test_sites_visited_in_a_browser_are_never_kept(watch):
    watch.table.now = [link(pid=2)]
    watch.look()
    watch.stop()
    assert rows(watch)["Firefox"]["places"] == [] and rows(watch)["Firefox"]["today"] == 1
    assert "bakery" not in watch.path.read_text(encoding="utf-8").lower()


def test_home_unnamed_and_itself(watch):
    watch.table.now = [link(far="192.168.77.2"), link(far="8.8.4.4", near=2), link(far="127.0.0.1", near=3), link(far="::1", near=4), link(far="::ffff:93.184.216.34", near=5)]
    watch.look()
    assert {place["name"]: place["times"] for place in rows(watch)["Oven timer"]["places"]} == {HOME: 1, "Addresses at 8.8.x.x": 1, "bakery.co.jp": 1}
    assert watch.view()["nameless"] is False


def test_a_computer_that_gives_no_names_says_so_and_shows_where_the_addresses_start(watch):
    watch.table.book = {}
    watch.table.now = [link(), link(far="93.184.9.9", near=2), link(far="2606:2800:220:1::1", near=3)]
    watch.look()
    assert {place["name"]: place["times"] for place in rows(watch)["Oven timer"]["places"]} == {"Addresses at 93.184.x.x": 2, "Addresses at 2606:2800:…": 1}
    assert watch.view()["nameless"] is True and watch.view()["problem"] == ""
    # Names come back, for example after a VPN is switched off: the page stops saying it.
    watch.table.book, watch._asked_names = {"93.184.216.34": "api.bakery.co.jp"}, float("-inf")
    watch.table.now = [link(near=4), link(far="8.8.4.4", near=5)]
    watch.look()
    assert watch.view()["nameless"] is False and "bakery.co.jp" in [place["name"] for place in rows(watch)["Oven timer"]["places"]]
    assert unnamed("nonsense") == "An address it couldn't read"


def test_a_look_that_fails_says_so_and_is_not_counted_as_watched(watch):
    watch.table.now = OSError("no table")
    watch.look()
    view = watch.view()
    assert view["problem"] == "no table" and view["watched_today"] == 0
    watch.table.now = []
    watch.look()
    assert watch.view()["problem"] == ""


def test_nothing_is_new_until_it_has_learned_for_seven_days(watch):
    watch.table.now = [link()]
    for day in range(7):
        watch.time["now"] = NOW + timedelta(days=day)
        watch.look(1800)
        assert not rows(watch)["Oven timer"]["new"]
    assert watch.view()["learning"] is False
    watch.time["now"] = NOW + timedelta(days=8)
    watch.table.who[3] = Program("C:\\Users\\x\\AppData\\Local\\Temp\\a.exe", "a.exe", "", "")
    watch.table.now = [link(), link(pid=3, near=7)]
    watch.look()
    view = watch.view()["programs"]
    assert view[0]["name"] == "a" and view[0]["new"] and view[0]["folder"] == "a temporary folder"
    assert "C:\\Users" not in json.dumps(view)


def test_old_records_go_and_it_can_be_emptied(watch):
    watch.table.now = [link()]
    watch.look()
    watch.time["now"] = NOW + timedelta(days=31)
    watch.table.now, watch._saved = [link(pid=2, near=9)], float("-inf")
    watch.look()
    assert set(rows(watch)) == {"Firefox"}
    watch.forget()
    assert watch.view()["on"] is True and not watch.view()["programs"] and "Firefox" not in watch.path.read_text(encoding="utf-8")


def test_the_lists_have_limits(watch, monkeypatch):
    monkeypatch.setattr(traffic, "MAX_PROGRAMS", 1)
    monkeypatch.setattr(traffic, "MAX_PLACES", 1)
    watch.table.now = [link()]
    watch.look()
    watch.table.now = [link(far="8.8.4.4", near=8)]
    watch.look()
    watch.table.now = [link(pid=2, near=9)]
    watch.look()
    assert watch.view()["left_out"] is True and rows(watch)["Oven timer"]["more"] is True and len(rows(watch)) == 1


def test_words():
    assert site("a.b.example.com") == "example.com" and site("x.example.co.jp") == "example.co.jp" and site("t.co") == "t.co"
    assert near_home("10.0.0.4") and near_home("100.101.1.1") and near_home("fe80::1%4") and not near_home("8.8.8.8")
    assert folder_kind("C:\\Windows\\System32\\svchost.exe") == "the Windows folder" and folder_kind("") == "Windows doesn't say where it is"
    assert read_names("Site.Example 93.184.216.34\nbroken\nsix.example 2606:2800:220:1::1\n") == {"93.184.216.34": "site.example", "2606:2800:220:1::1": "six.example"}


def test_it_has_no_way_to_block_or_change_anything():
    from pathlib import Path

    text = Path(traffic.__file__).read_text(encoding="utf-8")
    assert not any(word in text for word in ("NetFirewallRule", "netsh", "SetTcpEntry", "TerminateProcess", "Fwpm"))
    assert not any(word in NAMES_SCRIPT for word in ("Set-", "Remove-", "Clear-", "New-", "Resolve-"))


def test_the_routes(app):  # noqa: F811
    server, services, *_ = app
    services.traffic._make = Table
    assert request(server, "GET", "/api/wall/traffic", token=False)[0] == 403
    assert json.loads(request(server, "GET", "/api/wall/traffic")[1])["on"] is False
    assert json.loads(request(server, "POST", "/api/wall/traffic", {"on": True})[1])["on"] is True
    assert json.loads(request(server, "DELETE", "/api/wall/traffic")[1])["programs"] == []
    assert json.loads(request(server, "POST", "/api/wall/traffic", {"on": "yes"})[1])["on"] is False


@pytest.mark.skipif(sys.platform != "win32", reason="asks Windows itself")
def test_a_real_windows_computer_shows_a_real_connection(tmp_path, monkeypatch):
    monkeypatch.setattr(traffic, "LOOK_EVERY", 3600)
    watch = TrafficWatch(tmp_path)
    watch.switch(True)
    with socket.create_connection(("github.com", 443), timeout=20) as line:
        far = line.getpeername()[0]
        links = traffic.WindowsTable().links()
        assert any(entry.far == (far, 443) for entry in links), (far, links)
        watch.look()
    view = watch.view()
    watch.stop()
    assert view["problem"] == ""
    mine = next(row for row in view["programs"] if row["name"] == "This app")
    places = [place["name"] for place in mine["places"]]
    assert mine["exe"].lower().startswith("python"), view
    # Some computers keep no list of names (seen behind Tailscale): then it must say so and show the address.
    assert places == ([unnamed(far)] if view["nameless"] else ["github.com"]), view
    other = traffic.WindowsTable()
    about = other.programs({4, __import__("os").getpid()})
    assert about[4].exe.lower() == "system" and other._says("C:\\Windows\\explorer.exe")[1] == "Microsoft Corporation"
    print(json.dumps(view)[:3000])
