"""The room for one reel in the owner's own website: only that site shows it, only the owner gets
in, its session opens nothing else, and nothing of the assistant's development goes with it."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from axiom_ai_engine import reel as module
from axiom_ai_engine.door import ROUTES
from axiom_ai_engine.people import People, PeopleError
from axiom_ai_engine.room import ClaudeSeat, RoomError
from test_door import OWNER, Phone, house, quick_hash, room  # noqa: F401
from test_room import wait
from test_server import app, request  # noqa: F401

SITE = "https://www.example.com"
SCRIPT = {"name": "Script", "text": "Twelve ships left the port."}


@pytest.fixture
def frame(house, room):  # noqa: F811
    """The frame on the website, let in from the owner's own page."""
    server, services, _, owner, _ = house
    assert request(server, "POST", "/api/door/site", {"site": SITE})[0] == 200
    got = Phone(services, OWNER)
    code = owner.call("POST", "/api/reel/link")[1]["code"]
    assert got.call("POST", "/api/reel/sign-in", {"code": code})[0] == 200
    got.header = got.last["Set-Cookie"]
    got.cookie = got.header.split(";")[0]
    return got


def send(frame, room, text="Is this supported?", reel="p139", documents=(SCRIPT,), seats=("claude",)):  # noqa: F811
    status, page = frame.call("POST", "/api/reel/send", {"reel": reel, "title": "Ships leave", "documents": list(documents), "text": text, "seats": list(seats)})
    wait(room)
    return status, page


def test_off_until_a_site_is_named_and_only_that_site_shows_it(house, room):  # noqa: F811
    server, _, _, owner, member = house
    assert owner.call("GET", "/reel")[0] == 404 and owner.call("POST", "/api/reel/link")[0] == 404
    for bad in ("http://www.example.com", "https://www.example.com/page", "https://*.example.com", "https://a.com https://b.com", "https://a.com; script-src *", "localhost"):
        assert request(server, "POST", "/api/door/site", {"site": bad})[0] == 400, bad
    request(server, "POST", "/api/door/site", {"site": f"{SITE}/"})
    status, page = owner.call("GET", "/reel")
    assert status == 200 and f'data-site="{SITE}"' in page.decode() and "{{" not in page.decode()
    assert re.findall(r"frame-ancestors ([^;]+)", owner.last["Content-Security-Policy"]) == [SITE]
    owner.call("GET", "/")
    assert "frame-ancestors 'none'" in owner.last["Content-Security-Policy"]  # the rest is never framed
    assert member.call("GET", "/reel")[0] == 404


def test_the_frame_is_let_in_once_by_the_signed_in_owner(house, frame):  # noqa: F811
    _, services, _, owner, member = house
    assert frame.header.startswith("__Host-sam-reel=") and all(part in frame.header for part in ("Secure", "HttpOnly", "SameSite=None", "Partitioned", "Path=/"))
    stranger = Phone(services, OWNER)  # the owner's computer, not signed in
    assert stranger.call("POST", "/api/reel/link")[0] == 401 and stranger.call("GET", "/api/reel?reel=p139")[0] == 401
    assert frame.call("POST", "/api/reel/link")[0] == 401  # the frame can't let another one in
    assert member.call("POST", "/api/reel/link")[0] == 404
    code = owner.call("POST", "/api/reel/link")[1]["code"]
    assert owner.call("POST", "/api/reel/sign-in", {"code": code}, Origin=SITE)[0] == 403
    assert member.call("POST", "/api/reel/sign-in", {"code": code})[0] == 404
    assert stranger.call("POST", "/api/reel/sign-in", {"code": code})[0] == 200
    assert stranger.call("POST", "/api/reel/sign-in", {"code": code})[0] == 403
    assert stranger.call("POST", "/api/reel/sign-in", {})[0] == 403


def test_a_code_runs_out(monkeypatch):
    codes = module.Codes()
    clock = [100.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    code = codes.make("u1")
    clock[0] += module.CODE_SECONDS + 1
    assert not codes.use("u1", code)
    code = codes.make("u1")
    assert not codes.use("u2", code) and not codes.use("u1", code)


def test_the_frames_session_opens_nothing_else(house, room, frame):  # noqa: F811
    _, _, _, owner, _ = house
    room_id = owner.call("POST", "/api/rooms")[1]["id"]
    value = frame.cookie.split("=", 1)[1]
    for cookie in (frame.cookie, f"__Host-sam={value}"):
        frame.cookie = cookie
        for method, pattern, _ in ROUTES:
            path = re.sub(r"\(\?P<room>[^)]*\)", room_id, pattern.pattern.strip("^$"))
            path = re.sub(r"\(\?P<(\w)\w*>[^)]*\)", lambda found: f"{found[1]}000000000000", path)
            kind = {"Content-Type": "application/octet-stream"} if path.endswith("/documents") else {"Content-Type": "audio/wav"} if path.endswith("/hear") else {}
            assert frame.call(method, path, {}, **kind)[0] in (401, 404), path
        assert frame.call("GET", "/api/me")[1]["signed_in"] is False
    # and the ordinary session is not the frame's
    frame.cookie = "__Host-sam-reel=" + owner.cookie.split("=", 1)[1]
    assert frame.call("GET", "/api/reel?reel=p139")[0] == 401


def test_a_reel_is_talked_about_with_its_own_documents_only(house, room, frame):  # noqa: F811
    _, _, _, owner, _ = house
    (room.home / "room-notes").mkdir(exist_ok=True)
    (room.home / "room-notes" / "plan.md").write_text("SECRET PLAN", encoding="utf-8")
    room.plan.start.write_text("# Model\n\n## Goal\n\n- SECRET GOAL\n", encoding="utf-8")
    assert frame.call("GET", "/api/reel?reel=p139&check=1")[1]["messages"] == [] and room.list() == []  # looking makes no room
    room.seats["claude"].say = "OPEN notes/plan.md"
    status, page = send(frame, room)
    assert status == 200 and [seat["id"] for seat in page["seats"]] == ["claude", "chatgpt"]
    heard = room.seats["claude"].heard
    assert len(heard) == 1 and set(heard[0]) == {"shared", "messages", "owner_asks_now"}  # no files, no plan, no second look
    assert heard[0]["shared"] == [{"name": "documents/Script", "text": SCRIPT["text"]}] and "SECRET" not in json.dumps(heard)
    page = frame.call("GET", "/api/reel?reel=p139&after=1")[1]
    assert page["count"] == 2 and [message["text"] for message in page["messages"]] == ["OPEN notes/plan.md"]
    send(frame, room, "And now?", documents=[{"name": "Script", "text": "Nine ships left."}])
    assert heard[1]["shared"] == [{"name": "documents/Script", "text": "Nine ships left."}] and len(heard[1]["messages"]) == 3
    assert frame.call("GET", "/api/reel?reel=p140")[1]["count"] == 0  # another reel starts empty
    assert [item["title"] for item in owner.call("GET", "/api/rooms")[1]["rooms"]] == ["Reel p139: Ships leave"]
    assert not any(name.startswith("rooms/") for name in room._names(room._files()))  # nor does it reach the other rooms


def test_the_rules_are_about_the_reel(room, frame, monkeypatch):  # noqa: F811
    said = []
    ask = room.seats["claude"].ask
    monkeypatch.setattr(room.seats["claude"], "ask", lambda rules, *more: (said.append(rules), ask(rules, *more))[1])
    send(frame, room)
    assert '"reel"' in said[0] and "Sam" not in said[0] and "PROPOSE" not in said[0]


def test_what_the_page_may_send(house, room, frame):  # noqa: F811
    server, _, _, _, _ = house
    for change in ({"reel": "../x"}, {"reel": ""}, {"documents": [{"name": "../Script", "text": "x"}]}, {"documents": [{"name": "Script"}]}, {"documents": [SCRIPT] * 9},
                   {"documents": [{"name": "Script", "text": "sk-" + "ant-" + "a" * 30}]}, {"text": " "}, {"seats": []}, {"seats": ["sam"]}, {"seats": ["chatgpt"]}):
        body = {"reel": "p139", "documents": [SCRIPT], "text": "Hi", "seats": ["claude"], **change}
        assert frame.call("POST", "/api/reel/send", body)[0] == 400, change
    assert frame.call("POST", "/api/reel/send", {"reel": "p139", "documents": [SCRIPT], "text": "Hi", "seats": ["claude"]}, Origin=SITE)[0] == 403
    assert not room.seats["claude"].heard
    assert frame.call("GET", "/api/reel?reel=p139&check=1")[1]["seats"][0]["models"][1]["name"] == "Small"
    assert frame.call("POST", "/api/reel/model", {"reel": "p139", "seat": "claude", "model": "small", "level": "low"})[0] == 200
    send(frame, room)
    assert room.seats["claude"].asked == [("small", "low")]
    request(server, "POST", "/api/guard/on", {"pin": "4821"})
    request(server, "POST", "/api/guard/lock", {})
    assert send(frame, room)[0] == 423 and frame.call("GET", "/api/reel?reel=p139")[0] == 423 and frame.call("POST", "/api/reel/stop")[0] == 200


def test_naming_no_site_shuts_it_and_a_reset_signs_it_out(house, room, frame):  # noqa: F811
    server, services, _, _, _ = house
    request(server, "POST", "/api/door/site", {"site": ""})
    assert frame.call("GET", "/api/reel?reel=p139")[0] == 404
    request(server, "POST", "/api/door/site", {"site": SITE})
    assert frame.call("GET", "/api/reel?reel=p139")[0] == 200
    services.people.reset(services.people.by_login(OWNER)["id"])
    assert frame.call("GET", "/api/reel?reel=p139")[0] == 401


def test_frames_never_push_out_the_owners_phone(home):
    people = People(home)
    person, code = people.add("Olive", OWNER, "owner")
    phone = people.join(person["id"], code, "a long password")
    for _ in range(12):
        frame = people.open_narrow_session(person["id"], module.SESSION)
    kept = people.by_login(OWNER)
    assert people.signed_in(kept, phone) and people.signed_in(kept, frame, module.SESSION) and not people.signed_in(kept, frame)
    assert len(kept["sessions"]) == 11
    with pytest.raises(PeopleError):
        people.set_site("https://example.com:8444/x")


@pytest.mark.parametrize("info, stops", [({"status": "allowed", "isUsingOverage": True}, True), ({"status": "allowed", "isUsingOverage": False}, False), ({}, False)])
def test_claude_is_stopped_before_it_goes_on_to_paid_credits(home, monkeypatch, info, stops):
    """Without a window Claude Code doesn't ask first, so the room has to."""
    events = [{"type": "system", "subtype": "init", "tools": [], "apiKeySource": "none", "model": "claude-opus-5-6"}, {"type": "rate_limit_event", "rate_limit_info": info},
              {"type": "result", "result": "Yes.", "usage": {}}]
    monkeypatch.setattr("axiom_ai_engine.room.run_events", lambda command, prompt, folder, stop, on_event, seconds: [on_event(event) for event in events] and 0)
    folder = Path(home) / "seat" / "empty"
    folder.mkdir(parents=True)
    if stops:
        with pytest.raises(RoomError, match="paid credits"):
            ClaudeSeat().ask("rules", "{}", folder, None)
    else:
        assert ClaudeSeat().ask("rules", "{}", folder, None).text == "Yes."
