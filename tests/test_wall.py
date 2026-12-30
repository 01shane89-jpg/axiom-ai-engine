from __future__ import annotations

import json
import re
import sys
import threading
from datetime import date, datetime, timedelta, timezone

import pytest

from axiom_ai_engine.wall import CHECKS, LANES, PHONE, SCRIPT, SecurityWall, judge, look, open_doors, week_of
from test_server import app, request  # noqa: F401  (fixture)

TODAY = date(2026, 12, 30)
NOW = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
GOOD = {
    "today": "2026-12-30", "system": "Microsoft Windows 11 Home",
    "defender": {"on": True, "live": True, "tamper": True, "age": 0, "quick": 1, "full": 4294967295},
    "antivirus": {"name": "Windows Defender", "state": 397568}, "ransomware": 1,
    "firewall": [{"name": "Domain", "on": True}, {"name": "Private", "on": True}, {"name": "Public", "on": True}],
    "remote_desktop_off": 1, "old_sharing": 0, "encryption": 1, "secure_boot": 1, "memory_integrity": True, "uac": 1, "uac_prompt": 5,
    "winlogon": True, "auto_sign_in": None, "last_update": "2026-12-10", "restart_waiting": False, "smart_screen": "Warn",
    "ports": [{"port": 445, "app": "System"}, {"port": 8080, "app": "bakery"}, {"port": 8081, "app": "bakery"}, {"port": 8080, "app": "bakery"}],
    "week": {"caught": [], "shut_off": None, "services": {"day": "2026-12-29", "name": "Oven timer"},
             "programs": [{"day": "2026-12-30", "name": "Recipe book"}, {"day": "2026-12-30", "name": "Recipe book"}, {"day": "2026-11-01", "name": "Old thing"}]},
}


class Other:
    id, label = "other-computer", "Bakery laptop"

    def __init__(self, answer=None, on=True):
        self.answer, self._on, self.asked = answer, on, []

    def on(self):
        return self._on

    def call(self, name, args):
        self.asked.append((name, args))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def states(raw):
    return {key: state for key, (state, _) in judge(raw, TODAY).items()}


def wall(home, raw=GOOD, **more):
    clock = {"now": NOW}
    made = SecurityWall(home, looker=lambda: raw, clock=lambda: clock["now"], **more)
    return made, clock


def device(view, at=0):
    return {item["id"]: item for item in view["devices"][at]["items"]}


def test_a_computer_in_good_order_is_up_everywhere():
    assert set(states(GOOD)) == set(CHECKS) - {"backup"}
    assert set(states(GOOD).values()) == {"on"}


def test_no_answer_never_counts_as_up():
    assert set(states({}).values()) == {"unknown"}
    empty = {key: None for key in GOOD}
    assert set(states(empty).values()) == {"unknown"}
    for key in ("defender", "firewall", "encryption", "last_update", "uac", "winlogon"):
        assert "unknown" in states({**GOOD, key: None}).values(), key


@pytest.mark.parametrize("change, check, state", [
    ({"defender": {**GOOD["defender"], "live": False}}, "antivirus", "off"),
    ({"defender": {**GOOD["defender"], "age": 5}}, "virus_list", "partial"),
    ({"defender": {**GOOD["defender"], "age": 65535}}, "virus_list", "off"),
    ({"defender": {**GOOD["defender"], "quick": 4294967295}}, "scan", "off"),
    ({"defender": {**GOOD["defender"], "tamper": False}}, "tamper", "off"),
    ({"defender": {**GOOD["defender"], "tamper": None}}, "tamper", "unknown"),
    ({"ransomware": 0}, "ransomware", "off"),
    ({"ransomware": 2}, "ransomware", "partial"),
    ({"firewall": [{"name": "Public", "on": False}, {"name": "Private", "on": True}]}, "firewall", "off"),
    ({"firewall": {"name": "Public", "on": True}}, "firewall", "on"),
    ({"remote_desktop_off": 0}, "remote_desktop", "off"),
    ({"old_sharing": 1}, "old_sharing", "off"),
    ({"encryption": 2}, "encryption", "off"),
    ({"encryption": 8}, "encryption", "partial"),
    ({"encryption": 0}, "encryption", "unknown"),
    ({"secure_boot": 0}, "secure_boot", "off"),
    ({"memory_integrity": False}, "memory_integrity", "off"),
    ({"uac_prompt": 0}, "uac", "off"),
    ({"auto_sign_in": "1"}, "auto_sign_in", "off"),
    ({"last_update": "2026-11-01"}, "updates", "partial"),
    ({"last_update": "2026-08-01"}, "updates", "off"),
    ({"restart_waiting": True}, "updates", "partial"),
    ({"smart_screen": "Off"}, "smart_screen", "off"),
])
def test_each_gap_shows(change, check, state):
    found = states({**GOOD, **change})
    assert found[check] == state
    assert all(value == "on" for key, value in found.items() if key != check)


def test_another_virus_program_counts_and_what_it_hides_is_unknown():
    raw = {**GOOD, "defender": {**GOOD["defender"], "live": False, "on": False}, "antivirus": [{"name": "Windows Defender", "state": 393472}, {"name": "Crumb Guard", "state": 266240}]}
    found = judge(raw, TODAY)
    assert found["antivirus"] == ("on", "Crumb Guard is watching.") and found["virus_list"][0] == "on"
    assert found["scan"][0] == found["tamper"][0] == "unknown"
    stale = judge({**raw, "antivirus": {"name": "Crumb Guard", "state": 266256}}, TODAY)
    assert stale["virus_list"][0] == "off"
    asleep = judge({**raw, "antivirus": {"name": "Crumb Guard", "state": 262144}}, TODAY)
    assert asleep["antivirus"][0] == "off"


def test_the_week_counts_days_and_says_when_a_log_is_shut():
    week = week_of(GOOD, TODAY)
    lanes = {lane["id"]: lane for lane in week["lanes"]}
    assert week["days"][0] == "2026-12-24" and week["days"][-1] == "2026-12-30" and set(lanes) == set(LANES)
    assert lanes["caught"]["total"] == 0 and lanes["caught"]["days"] == [0] * 7
    assert lanes["shut_off"]["total"] is None and lanes["shut_off"]["days"] is None  # unread is not zero
    assert lanes["services"]["days"] == [0, 0, 0, 0, 0, 1, 0]
    assert lanes["programs"]["total"] == 2 and lanes["programs"]["what"] == [{"day": "2026-12-30", "name": "Recipe book", "times": 2}]


def test_open_doors_are_grouped_by_program():
    assert open_doors(GOOD) == [{"app": "bakery", "ports": [8080, 8081], "more": 0, "windows": False}, {"app": "System", "ports": [445], "more": 0, "windows": True}]
    assert open_doors({}) is None


def test_checking_keeps_the_answer_until_it_is_too_old(home):
    made, clock = wall(home)
    assert {item["state"] for item in device(made.view()).values()} == {"unknown"}
    made.check(wait=True)
    seen = device(made.view())
    assert seen["firewall"]["state"] == "on" and seen["backup"]["state"] == "unknown"
    clock["now"] = NOW + timedelta(hours=49)
    view = made.view()
    assert {item["state"] for item in device(view).values()} == {"unknown"}
    assert view["devices"][0]["old"] and view["devices"][0]["week"] is None and view["devices"][0]["doors"] is None


def test_a_check_that_fails_is_said_and_never_wipes_the_last_answer(home):
    answers = [GOOD, {"error": "Windows took too long to answer."}]
    made = SecurityWall(home, looker=lambda: answers.pop(0), clock=lambda: NOW)
    made.check(wait=True)
    made.check(wait=True)
    view = made.view()
    assert view["devices"][0]["problem"] == "Windows took too long to answer." and device(view)["firewall"]["state"] == "on"


def test_a_second_press_while_it_looks_does_nothing(home):
    gate, looks = threading.Event(), []
    made = SecurityWall(home, looker=lambda: looks.append(1) or gate.wait(5) and GOOD, clock=lambda: NOW)
    made.check()
    made.check()
    assert made.view()["checking"] is True
    gate.set()
    made.check(wait=True)
    for _ in range(100):
        if not made.view()["checking"]:
            break
        threading.Event().wait(0.02)
    assert len(looks) <= 2 and made.view()["checking"] is False


def test_the_other_computer_is_asked_and_one_that_fails_stops_nobody(home):
    good, bad, off = Other({**GOOD, "encryption": 2}), Other(ValueError("It isn't connected right now.")), Other(GOOD, on=False)
    bad.id, bad.label, off.id = "other-computer-2", "Attic", "other-computer-3"
    made, _ = wall(home, others=(bad, good, off))
    made.check(wait=True)
    view = made.view()
    assert [entry["name"] for entry in view["devices"]] == ["This computer", "Attic", "Bakery laptop"]
    assert device(view, 0)["encryption"]["state"] == "on" and device(view, 2)["encryption"]["state"] == "off"
    assert view["devices"][1]["problem"] == "It isn't connected right now." and {item["state"] for item in device(view, 1).values()} == {"unknown"}
    assert good.asked == [("security_wall", {})] and off.asked == []


def test_locked_asks_no_other_computer(home):
    other = Other(GOOD)
    made, _ = wall(home, others=(other,), locked=lambda: True)
    made.check(wait=True)
    assert other.asked == []


def test_a_phone_is_only_what_the_person_said_and_it_is_asked_again(home):
    made, clock = wall(home)
    phone = made.add_phone("  My   phone ")
    view = made.view()
    assert view["devices"][1]["name"] == "My phone" and set(device(view, 1)) == set(PHONE)
    assert {item["state"] for item in device(view, 1).values()} == {"unknown"}
    made.say(phone, "passcode", True)
    made.say(phone, "find_my", False)
    seen = device(made.view(), 1)
    assert seen["passcode"]["state"] == "on" and seen["passcode"]["said"] and seen["find_my"]["state"] == "off"
    clock["now"] = NOW + timedelta(days=200)
    assert device(made.view(), 1)["passcode"]["state"] == "unknown"
    made.remove_phone(phone)
    assert len(made.view()["devices"]) == 1 and phone not in made.path.read_text()


def test_nobody_can_tell_the_wall_what_it_measures_itself(home):
    made, _ = wall(home)
    for target, check in (("this", "firewall"), ("phone-00000000", "passcode"), ("other-computer", "backup"), ("this", "nonsense")):
        with pytest.raises(ValueError):
            made.say(target, check, True)
    made.say("this", "backup", True)
    assert device(made.view())["backup"]["state"] == "on"


def test_phones_have_a_name_and_a_limit(home):
    made, _ = wall(home)
    with pytest.raises(ValueError):
        made.add_phone("  ")
    for number in range(4):
        made.add_phone(f"Phone {number}")
    for name in ("Phone 5",):
        with pytest.raises(ValueError):
            made.add_phone(name)
    made.remove_phone(made.view()["devices"][1]["id"])
    with pytest.raises(ValueError):
        made.add_phone("phone 3")


def test_only_listed_windows_pages_open(home):
    opened = []
    made, _ = wall(home, opener=opened.append)
    made.open_page("firewall")
    assert opened == ["windowsdefender://network"]
    for check in ("backup", "calc.exe", "https://example.com", ""):
        with pytest.raises(ValueError):
            made.open_page(check)
    assert len(opened) == 1
    assert all(not entry[5] or entry[5].startswith(("windowsdefender://", "ms-settings:")) for entry in CHECKS.values())


def test_a_broken_file_starts_empty(home):
    made, _ = wall(home)
    for text in ("{", "[]", '{"results": [], "said": 3, "phones": {}}', '{"results": {"this": {"at": "x", "raw": {}}}}'):
        made.path.write_text(text, encoding="utf-8")
        assert {item["state"] for item in device(made.view()).values()} == {"unknown"}


def test_the_script_only_reads():
    assert not re.search(r"\b(Set|New|Remove|Add|Enable|Disable|Start|Stop|Invoke|Restart|Clear|Update|Install|Register)-(?!Object\b)\w+", SCRIPT)
    for word in ("CommandLine", "UserName", "RemoteAddress", "ExecutablePath", "InstallLocation", "MainWindowTitle"):
        assert word not in SCRIPT


@pytest.mark.skipif(sys.platform != "win32", reason="asks Windows itself")
def test_a_real_windows_computer_answers():
    raw = look()
    assert "error" not in raw, raw
    known = {key for key, (state, _) in judge(raw, date.today()).items() if state != "unknown"}
    # What every Windows computer can answer without administrator rights.
    assert {"firewall", "remote_desktop", "old_sharing", "uac", "auto_sign_in"} <= known, (sorted(known), raw)
    assert open_doors(raw) and week_of(raw, date.today())["lanes"][2]["total"] is not None, raw
    print(json.dumps(raw)[:6000])


def test_an_empty_list_from_powershell_is_nothing_found():
    raw = {**GOOD, "antivirus": {}, "firewall": {}, "ports": {}, "defender": {}, "memory_integrity": {}, "week": {"programs": {}}}
    assert states(raw)["firewall"] == states(raw)["antivirus"] == states(raw)["memory_integrity"] == "unknown"
    assert open_doors(raw) == []
    lanes = {lane["id"]: lane["total"] for lane in week_of(raw, TODAY)["lanes"]}
    assert lanes["programs"] == 0 and lanes["services"] is None


def test_the_page_and_its_routes(app):  # noqa: F811
    server, services, *_ = app
    services.wall._looker = lambda: GOOD
    page = request(server, "GET", "/")[1].decode()
    assert 'id="open-wall"' in page and 'src="/wall.js"' in page and 'href="/wall.css"' in page
    assert request(server, "GET", "/api/wall", token=False)[0] == 403
    services.wall.check(wait=True)
    view = json.loads(request(server, "GET", "/api/wall")[1])
    assert view["devices"][0]["mine"] is True and view["checking"] is False
    status, data, _ = request(server, "POST", "/api/wall/phones", {"name": "My phone"})
    added = json.loads(data)["added"]
    assert status == 200 and request(server, "POST", "/api/wall/say", {"device": added, "check": "passcode", "done": True})[0] == 200
    assert request(server, "POST", "/api/wall/say", {"device": "this", "check": "firewall", "done": True})[0] == 400
    assert request(server, "POST", "/api/wall/open", {"check": "backup"})[0] == 400
    assert request(server, "DELETE", f"/api/wall/phones/{added}")[0] == 200
    assert request(server, "POST", "/api/wall/check", {})[0] == 200


def test_locked_shuts_the_wall(app, monkeypatch):  # noqa: F811
    server, services, *_ = app
    monkeypatch.setattr(services.guard, "locked", lambda: True)
    for method, path in (("GET", "/api/wall"), ("POST", "/api/wall/check"), ("POST", "/api/wall/say"), ("POST", "/api/wall/open"), ("POST", "/api/wall/phones")):
        assert request(server, method, path, {} if method == "POST" else None)[0] == 423, path
