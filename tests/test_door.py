"""The door: who gets in from another device, and what each person can reach."""

from __future__ import annotations

import http.client
import json
import re
import socket
import threading
import time

import pytest

from axiom_ai_engine.door import EVENT_KEYS, OWNER_ONLY, ROUTES, MemberDesk
from axiom_ai_engine.doorstep import DoorServer
from axiom_ai_engine.people import People, PeopleError
from axiom_ai_engine.server import LOCKED_ROUTES
from conftest import ScriptedClient, answer, tool_call
from test_courses import COURSE
from test_server import app, request  # noqa: F401  (fixture)

ADDRESS = "sam.example-net.ts.net"
OWNER, MEMBER = "owner@example.com", "member@example.com"
PASSWORD = "a long password"


@pytest.fixture(autouse=True)
def quick_hash(monkeypatch):
    monkeypatch.setattr("axiom_ai_engine.people.PBKDF2_ROUNDS", 1000)  # the real count is slow on purpose


class Phone:
    """Another device, as `tailscale serve` passes it on."""

    def __init__(self, services, login: str) -> None:
        self.services, self.login, self.cookie = services, login, ""

    def call(self, method, path, body=None, **changes):
        headers = {"Host": ADDRESS, "Tailscale-User-Login": self.login, "Cookie": self.cookie}
        if method != "GET":
            headers.update({"Origin": f"https://{ADDRESS}", "Content-Type": "application/json"})
        headers.update(changes)
        headers = {key: value for key, value in headers.items() if value}
        connection = http.client.HTTPConnection("127.0.0.1", self.services.door.port, timeout=30)
        connection.request(method, path, body=json.dumps(body or {}) if method != "GET" else None, headers=headers)
        response = connection.getresponse()
        data, self.last = response.read(), dict(response.getheaders())
        connection.close()
        return response.status, json.loads(data) if "json" in self.last["Content-Type"] else data

    def join(self, code):
        status, _ = self.call("POST", "/api/join", {"code": code, "password": PASSWORD})
        if status == 200:
            self.cookie = self.last["Set-Cookie"].split(";")[0]
        return status

    def say(self, chat, text):
        status, body = self.call("POST", f"/api/chats/{chat}/messages", {"text": text})
        assert status == 200, body
        return body["run_id"]

    def follow(self, run_id, until="done"):
        events, after, deadline = [], 0, time.monotonic() + 30
        while time.monotonic() < deadline:
            status, batch = self.call("GET", f"/api/runs/{run_id}/events?after={after}")
            assert status == 200, batch
            events, after = events + batch["events"], batch["after"]
            if batch["done"] or any(event["type"] == until for event in events):
                return events
        raise AssertionError("the answer did not finish")


@pytest.fixture
def house(app):  # noqa: F811
    """The app with its model running, the door open, the owner and one member signed in."""
    server, services, holder = app
    services.engine.state, services.engine.mode, services.engine.external_url = "ready", "external", "http://127.0.0.1:9"
    services.door.port = 0
    codes = {login: json.loads(request(server, "POST", "/api/door/people", {"name": name, "login": login, "role": role})[1])["code"]
             for name, login, role in (("Olive", OWNER, "owner"), ("Max", MEMBER, "member"))}
    assert request(server, "POST", "/api/door", {"on": True, "address": ADDRESS})[0] == 200
    owner, member = Phone(services, OWNER), Phone(services, MEMBER)
    assert owner.join(codes[OWNER]) == 200 and member.join(codes[MEMBER]) == 200
    yield server, services, holder, owner, member
    services.door.close()


# ---- who gets in -------------------------------------------------------------------------
def test_shut_until_the_owner_opens_it(app):  # noqa: F811
    server, services, _ = app
    services.door.port = 0
    services.door.apply()
    assert services.door.httpd is None and not services.door.status()["on"]
    assert request(server, "POST", "/api/door", {"on": True, "address": "example.com"})[0] == 400
    assert request(server, "POST", "/api/door", {"on": True, "address": ""})[0] == 400
    request(server, "POST", "/api/door", {"on": True, "address": f"https://{ADDRESS}/"})
    assert services.door.httpd.server_address[0] == "127.0.0.1"  # never on the network itself
    request(server, "POST", "/api/door", {"on": False, "address": ADDRESS})
    assert services.door.httpd is None


def test_a_page_asking_for_every_file_at_once_is_not_turned_away():
    """Tailscale passes all of a page's requests on together, before the door has taken the first."""
    door, waiting = DoorServer(("127.0.0.1", 0), None), []
    try:
        for number in range(40):
            try:
                waiting.append(socket.create_connection(door.server_address, timeout=1))
            except OSError as error:
                raise AssertionError(f"request {number + 1} of 40 was turned away ({type(error).__name__})") from error
    finally:
        for connection in waiting:
            connection.close()
        door.server_close()


def test_a_port_of_its_own(house):
    server, services, _, owner, _ = house
    for bad in (f"{ADDRESS}:8443", f"{ADDRESS}:10000", f"{ADDRESS}:0", f"{ADDRESS}:x"):
        assert request(server, "POST", "/api/door", {"on": True, "address": bad})[0] == 400
    assert request(server, "POST", "/api/door", {"on": True, "address": f"{ADDRESS}:8444"})[0] == 200
    here = {"Host": f"{ADDRESS}:8444", "Origin": f"https://{ADDRESS}:8444"}
    assert owner.call("GET", "/api/chats", Host=here["Host"])[0] == 200
    assert owner.call("POST", "/api/chats", {}, **here)[0] == 200
    # Another page on the same computer, on another port, is another page.
    assert owner.call("POST", "/api/chats", {}, **{**here, "Origin": f"https://{ADDRESS}"})[0] == 403
    assert owner.call("GET", "/api/chats")[0] == 403


def test_only_listed_people_through_tailscale(house):
    _, services, _, owner, _ = house
    assert owner.call("GET", "/")[0] == 200
    for changes in ({"Tailscale-User-Login": ""}, {"Tailscale-User-Login": "stranger@example.com"}, {"Host": "evil.example"},
                    {"Host": f"127.0.0.1:{services.door.port}"}, {"Host": "other.example-net.ts.net"}, {"Tailscale-Funnel-Request": "?1"}):
        for path in ("/", "/api/me", "/api/chats"):
            assert owner.call("GET", path, **changes)[0] == 403, (changes, path)


def test_one_persons_cookie_is_no_use_to_another(house):
    _, _, _, owner, member = house
    member.cookie = owner.cookie
    assert member.call("GET", "/api/chats")[0] == 401
    assert owner.call("GET", "/api/chats", Cookie="")[0] == 401
    assert owner.call("GET", "/api/chats", Cookie="__Host-sam=guess")[0] == 401


def test_other_pages_cannot_drive_it(house):
    *_, owner, _ = house
    assert owner.call("POST", "/api/chats", {}, Origin="https://evil.example")[0] == 403
    assert owner.call("POST", "/api/chats", {}, Origin="")[0] == 403
    assert owner.call("POST", "/api/chats", {}, **{"Content-Type": "text/plain"})[0] == 403


def test_cookie_and_page_headers(house):
    *_, owner, _ = house
    assert owner.call("POST", "/api/sign-in", {"password": PASSWORD})[0] == 200
    cookie = owner.last["Set-Cookie"]
    assert cookie.startswith("__Host-sam=") and all(part in cookie for part in ("Secure", "HttpOnly", "SameSite=Strict", "Path=/"))
    assert "frame-ancestors 'none'" in owner.last["Content-Security-Policy"]


def test_code_works_once_and_expires(home):
    clock = [1000.0]
    people = People(home, clock=lambda: clock[0])
    person, code = people.add("Max", MEMBER.upper(), "member")
    with pytest.raises(PeopleError, match="at least"):
        people.join(person["id"], code, "short")
    token = people.join(person["id"], code.lower().replace("-", " "), PASSWORD)
    assert people.signed_in(people.by_login(MEMBER), token)
    with pytest.raises(PeopleError):
        people.join(person["id"], code, PASSWORD)
    clock[0] += 31 * 86400
    assert not people.signed_in(people.by_login(MEMBER), token)
    fresh = people.reset(person["id"])
    clock[0] += 73 * 3600
    with pytest.raises(PeopleError, match="expired"):
        people.join(person["id"], fresh, PASSWORD)
    stored = people.path.read_text(encoding="utf-8")
    assert not any(secret in stored for secret in (code, code.replace("-", ""), PASSWORD, token))


def test_wrong_passwords_have_to_wait(home):
    clock = [1000.0]
    people = People(home, clock=lambda: clock[0])
    person, code = people.add("Max", MEMBER, "member")
    people.join(person["id"], code, PASSWORD)
    for _ in range(5):
        with pytest.raises(PeopleError, match="Wrong"):
            people.sign_in(person["id"], "not the password")
    with pytest.raises(PeopleError, match="Too many"):
        people.sign_in(person["id"], PASSWORD)
    clock[0] += 61
    assert people.sign_in(person["id"], PASSWORD)


def test_list_rules(home):
    people = People(home)
    people.add("Olive", OWNER, "owner")
    for name, login, role in (("Two", "two@example.com", "owner"), ("Same", OWNER, "member"), ("", MEMBER, "member"), ("Max", "no-email", "member"), ("Max", MEMBER, "admin")):
        with pytest.raises(PeopleError):
            people.add(name, login, role)
    people.path.write_text("{broken", encoding="utf-8")
    assert not people.on() and people.by_login(OWNER) is None  # damaged means shut


def test_removing_and_resetting_signs_out_at_once(house):
    server, services, _, owner, member = house
    ids = {person["login"]: person["id"] for person in services.people.list()}
    assert request(server, "DELETE", f"/api/door/people/{ids[MEMBER]}")[0] == 200
    assert member.call("GET", "/api/chats")[0] == 403
    assert request(server, "POST", f"/api/door/people/{ids[OWNER]}/code", {})[0] == 200
    assert owner.call("GET", "/api/chats")[0] == 401
    assert owner.call("POST", "/api/sign-in", {"password": PASSWORD})[0] == 403


def test_sign_out(house):
    *_, member = house
    assert member.call("POST", "/api/sign-out")[0] == 200
    assert member.call("GET", "/api/chats")[0] == 401


# ---- what a member can reach ----------------------------------------------------------------
def test_member_talks_with_no_tools_and_nothing_of_the_owners(house, workspace, tmp_path):
    server, services, holder, owner, member = house
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "Sam Rules.md").write_text("RULES-SECRET", encoding="utf-8")
    request(server, "POST", "/api/settings", {"memory_vault": str(vault), "network_scan": True, "wireshark": True})
    request(server, "POST", "/api/memory", {"text": "- MEMORY-SECRET"})
    request(server, "POST", "/api/folders", {"path": str(workspace), "mode": "code"})
    # Even a model that tries to use a tool gets nowhere: nothing here runs one.
    reply = tool_call("read_file", folder_id="vault", path="Sam Rules.md")
    holder["client"] = ScriptedClient([{**reply, "content": "Hello Max."}, answer("Again.")])
    chat = member.call("POST", "/api/chats")[1]["id"]
    events = member.follow(member.say(chat, "read the notes in app.py hello world"))
    assert events[-1] == {"type": "final", "text": "Hello Max."}
    member.follow(member.say(chat, "and again"))
    for call in holder["client"].calls:
        assert call["tools"] == []
        assert not any(secret in json.dumps(call["messages"]) for secret in ("SECRET", "hello world\\nsecond", str(workspace), OWNER, "Olive"))
    assert [item["content"] for item in holder["client"].calls[1]["messages"][1:]] == ["read the notes in app.py hello world", "Hello Max.", "and again"]


def test_people_never_see_each_others_chats(house):
    server, services, holder, owner, member = house
    holder["client"] = ScriptedClient([answer("one"), answer("two")])
    mine, theirs = owner.call("POST", "/api/chats")[1]["id"], member.call("POST", "/api/chats")[1]["id"]
    owner_run, member_run = owner.say(mine, "owner words"), None
    owner.follow(owner_run)
    member_run = member.say(theirs, "member words")
    member.follow(member_run)
    for phone, chat, run in ((member, mine, owner_run), (owner, theirs, member_run)):
        assert [item["id"] for item in phone.call("GET", "/api/chats")[1]["chats"]] != [] and chat not in json.dumps(phone.call("GET", "/api/chats")[1])
        assert phone.call("GET", f"/api/chats/{chat}")[0] == 404
        assert phone.call("DELETE", f"/api/chats/{chat}")[0] == 404
        assert phone.call("POST", f"/api/chats/{chat}/messages", {"text": "hi"})[0] == 404
        assert phone.call("GET", f"/api/runs/{run}/events")[0] == 404
        assert phone.call("POST", f"/api/runs/{run}/stop")[0] == 404
    # Nor in the owner's window or the owner's memory of it.
    assert theirs not in request(server, "GET", "/api/state")[1].decode()
    assert "member words" not in (services.home / "audit.jsonl").read_text(encoding="utf-8")


def test_nothing_from_the_app_window_is_reachable(house):
    server, services, _, owner, member = house
    from axiom_ai_engine import server as server_module
    import inspect

    paths = set(re.findall(r'@route\("(GET|POST|DELETE)", "([^"]+)"\)', inspect.getsource(server_module)))
    assert len(paths) > 80  # the check is really looking at them
    for phone in (owner, member):
        for method, path in sorted(paths):
            path = re.sub(r"\(\?P<\w+>([a-z])?[^)]*\)", lambda match: f"{match[1] or 'x'}000000000000", path).replace("\\\\", "")
            status, _ = phone.call(method, path, {}, **{"X-Axiom-Token": server.token})
            assert status == 404, (method, path)
    assert len(ROUTES) == 23  # a new route here is a new thing people can reach: think, then change this


def test_member_cannot_answer_an_approval(house, workspace):
    server, services, holder, owner, member = house
    folder = json.loads(request(server, "POST", "/api/folders", {"path": str(workspace), "mode": "code"})[1])
    holder["client"] = ScriptedClient([tool_call("run_command", folder_id=folder["id"], command="echo hi"), answer("Done.")])
    run_id = owner.say(owner.call("POST", "/api/chats")[1]["id"], "run it")
    asked = [event for event in owner.follow(run_id, until="approval_needed") if event["type"] == "approval_needed"][0]
    path = f"/api/runs/{run_id}/approvals/{asked['approval_id']}"
    assert member.call("POST", path, {"decision": "allow"})[0] == 403
    assert owner.call("POST", path, {"decision": "allow_session"})[0] == 400  # one step at a time from away
    assert not services.runs[run_id].approvals[asked["approval_id"]].answered.is_set()
    assert owner.call("POST", path, {"decision": "deny"})[0] == 200
    owner.follow(run_id)


def test_member_desk_holds_no_way_to_the_owners_things(house):
    _, services, _, _, member = house
    desk = services.door.desk(services.people.by_login(MEMBER))
    assert isinstance(desk, MemberDesk)
    assert set(vars(desk)) == {"person", "store", "runs", "latest", "_ask", "_record", "_lock", "_courses", "_assistant", "_speech", "_held", "_turns"}
    assert desk._courses is not services.courses and desk._courses.person["id"] == desk.person["id"]
    assert desk._courses.progress.is_relative_to(services.home / "people" / desk.person["id"])
    assert desk._courses.members() == [] and not desk._courses._desks  # no way to anyone else's
    assert desk.store.root.is_relative_to(services.home / "people")


# ---- what the owner can reach ------------------------------------------------------------------
def test_owner_away_uses_tools_but_not_the_screen_or_network_tools(house, workspace):
    server, services, holder, owner, _ = house
    folder = json.loads(request(server, "POST", "/api/folders", {"path": str(workspace), "mode": "read"})[1])
    request(server, "POST", "/api/settings", {"network_scan": True, "wireshark": True})

    class Desktop:
        available, problem, own_site = True, "", ""
        def __getattr__(self, name):
            raise AssertionError(f"touched the screen: {name}")

    services.desktop = Desktop()
    holder["client"] = ScriptedClient([tool_call("read_file", folder_id=folder["id"], path="notes.txt"), answer("It says hello.")])
    run_id = owner.say(owner.call("POST", "/api/chats")[1]["id"], "what is in notes.txt")
    events = owner.follow(run_id)
    assert events[-1]["text"] == "It says hello." and any(event["type"] == "step" for event in events)
    tools = set(holder["client"].calls[0]["tools"])
    assert "read_file" in tools and not tools & {"use_computer", "nmap_scan", "network_safety_check", "wireshark_capture", "wireshark_read"}


def test_owner_does_not_get_chats_that_stay_on_the_computer(house):
    _, services, _, owner, _ = house
    for flag in ("private", "packets", "safe"):
        chat = services.conversations.create("SECRET", safe=flag == "safe")
        if flag != "safe":
            services.conversations.save_turn(chat["id"], {"user": "x", "final": "y"}, [], **{flag: True})
        assert "SECRET" not in json.dumps(owner.call("GET", "/api/chats")[1])
        assert owner.call("GET", f"/api/chats/{chat['id']}")[0] == 404
        assert owner.call("POST", f"/api/chats/{chat['id']}/messages", {"text": "hi"})[0] == 404


def test_what_was_asked_at_the_computer_is_answered_there(house):
    from axiom_ai_engine.agents import Run

    _, services, _, owner, _ = house
    chat = services.conversations.create()
    run = Run(chat["id"])
    services.runs[run.id] = run
    assert owner.call("POST", f"/api/runs/{run.id}/approvals/a0123456789", {"decision": "allow"})[0] == 409
    run.private = True  # it opened the assistant's own signed-in website
    assert owner.call("GET", f"/api/runs/{run.id}/events")[0] == 404


def test_events_carry_only_what_the_page_shows(house, workspace):
    server, services, holder, owner, _ = house
    folder = json.loads(request(server, "POST", "/api/folders", {"path": str(workspace), "mode": "read"})[1])
    holder["client"] = ScriptedClient([tool_call("read_file", folder_id=folder["id"], path="notes.txt"), answer("ok")])
    events = owner.follow(owner.say(owner.call("POST", "/api/chats")[1]["id"], "look"))
    assert all(set(event) == {"type", *EVENT_KEYS[event["type"]]} for event in events)


# ---- the room with outside models, the owner's only ---------------------------------------------
@pytest.fixture
def room(house):
    """The room as the app has it, with stand-ins for Claude and ChatGPT."""
    from test_room import FakeSeat

    _, services, holder, _, _ = house
    services.room.seats = {"claude": FakeSeat("claude", "claude says"), "chatgpt": FakeSeat("chatgpt", "gpt says")}
    services.room.switch("claude", True)
    holder["client"] = ScriptedClient([answer("Sam says.")])
    return services.room


def until_quiet(phone, room_id, after=0):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        status, page = phone.call("GET", f"/api/rooms/{room_id}?after={after}")
        assert status == 200, page
        if not page["working"]:
            return page
        time.sleep(0.05)
    raise AssertionError("still answering")


def test_the_owner_uses_the_room_from_the_phone(house, room):
    _, _, _, owner, _ = house
    status, page = owner.call("GET", "/api/rooms")
    assert status == 200 and [(seat["id"], seat["on"]) for seat in page["seats"]] == [("sam", True), ("claude", True), ("chatgpt", False)]
    room_id = owner.call("POST", "/api/rooms")[1]["id"]
    path = f"/api/rooms/{room_id}"
    assert owner.call("POST", "/api/rooms/model", {"seat": "claude", "model": "small", "level": "low"})[0] == 200
    status, page = owner.call("POST", f"{path}/messages?after=0", {"text": "Ideas?", "seats": ["sam", "claude"], "rounds": 1})
    assert status == 200 and [message["text"] for message in page["messages"]][:1] == ["Ideas?"]
    page = until_quiet(owner, room_id, after=1)  # only what the phone doesn't have yet
    assert page["count"] == 3 and [(message["from"], message["text"]) for message in page["messages"]] == [("Sam", "Sam says."), ("Claude", "claude says")]
    assert page["messages"][1]["model"] == "Small, Light" and room.seats["claude"].asked == [("small", "low")]
    assert owner.call("POST", "/api/rooms/stop")[0] == 200


def test_a_quiet_page_always_has_the_last_answer(house, room, monkeypatch):
    """The answer lands just after the phone's page read the room. The page may not say that
    all is quiet then, or the phone stops asking and never shows it."""
    _, _, _, owner, _ = house
    may_answer, get = threading.Event(), room.get
    seat = room.seats["claude"]
    ask = seat.ask
    seat.ask = lambda *args: may_answer.wait(10) and ask(*args)
    room_id = owner.call("POST", "/api/rooms")[1]["id"]
    assert owner.call("POST", f"/api/rooms/{room_id}/messages", {"text": "Ideas?", "seats": ["claude"], "rounds": 1})[1]["working"]

    def read_then_answered(asked):
        found = get(asked)
        if threading.current_thread() is not room_thread() and not may_answer.is_set():
            may_answer.set()
            deadline = time.monotonic() + 10
            while room.busy() and time.monotonic() < deadline:
                time.sleep(0.01)
        return found

    def room_thread():
        return next((thread for thread in threading.enumerate() if getattr(thread, "_target", None) == room._rounds), None)

    monkeypatch.setattr(room, "get", read_then_answered)
    page = owner.call("GET", f"/api/rooms/{room_id}?after=0")[1]
    assert may_answer.is_set() and not room.busy()
    assert page["working"] or len(page["messages"]) == 2
    assert [message["text"] for message in until_quiet(owner, room_id)["messages"]] == ["Ideas?", "claude says"]


def test_a_document_from_the_phone_shows_by_name_and_size(house, room):
    _, services, _, owner, _ = house
    path = f"/api/rooms/{owner.call('POST', '/api/rooms')[1]['id']}"

    def add(name, data, kind="application/octet-stream", who=owner):
        connection = http.client.HTTPConnection("127.0.0.1", services.door.port, timeout=30)
        connection.request("POST", f"{path}/documents?name={name}", body=data, headers={"Host": ADDRESS, "Tailscale-User-Login": who.login, "Cookie": who.cookie, "Origin": f"https://{ADDRESS}", "Content-Type": kind})
        response = connection.getresponse()
        return response.status, json.loads(response.read())

    status, page = add("plan.md", b"SECRET PLAN")
    assert status == 200 and page["shared"] == [{"name": "documents/plan.md", "chars": 11, "sam_reads": 100}]
    assert "SECRET PLAN" not in json.dumps(owner.call("GET", path)[1])  # the phone gets its name, not all of it again
    assert add("plan.md", b"x", kind="application/json")[0] == 403
    assert add("passwords.txt", b"x")[0] == 400
    assert add("key.txt", ("sk-" + "ant-" + "a" * 30).encode())[0] == 400
    assert add("other.md", b"x", who=house[4])[0] == 404
    assert owner.call("POST", f"{path}/unshare", {"name": "documents/plan.md"})[1]["shared"] == []


def test_a_member_a_stranger_and_another_page_get_no_room(house, room):
    _, services, _, owner, member = house
    room_id = owner.call("POST", "/api/rooms")[1]["id"]
    nobody = Phone(services, OWNER)  # the owner's phone, not signed in
    routes = [(method, pattern.pattern.strip("^$").replace("(?P<room>m[0-9a-f]{12})", room_id)) for method, pattern, name in ROUTES if name in OWNER_ONLY]
    assert len(routes) == 10 and any(room_id in path for _, path in routes)
    for method, path in routes:
        kind = {"Content-Type": "application/octet-stream"} if path.endswith("/documents") else {}
        assert member.call(method, path, {}, **kind) == (404, {"error": "Not found."}), path
        assert nobody.call(method, path, {}, **kind)[0] == 401, path
        if method != "GET":
            assert owner.call(method, path, {}, **kind, Origin="https://elsewhere.example")[0] == 403, path
    assert not room.get(room_id)["messages"] and len(room.list()) == 1


def test_the_owner_keeps_a_proposal_from_the_phone(house, room):
    _, services, _, owner, member = house
    room.plan.start.write_text("# Model\n\n## Tried\n\n- Nothing.\n", encoding="utf-8")
    room.seats["claude"].say = "Yes.\nPROPOSE: Note the check\nSECTION: Tried\nOLD: - Nothing.\nNEW: - A finish check.\nWHY: build/runs.md, line 2\nEND"
    path = f"/api/rooms/{owner.call('POST', '/api/rooms')[1]['id']}"
    owner.call("POST", f"{path}/messages", {"text": "Ideas?", "seats": ["claude"], "rounds": 1})
    page = until_quiet(owner, path.rsplit("/", 1)[1])
    item = page["messages"][1]["proposals"][0]
    assert page["messages"][1]["text"] == "Yes." and item["state"] == "waiting"
    assert owner.call("POST", f"{path}/proposals", {"proposal": item["id"], "keep": "yes"})[0] == 400
    assert member.call("POST", f"{path}/proposals", {"proposal": item["id"], "keep": True})[0] == 404
    assert "Nothing." in owner.call("GET", "/api/rooms/plan")[1]["text"]
    status, page = owner.call("POST", f"{path}/proposals?after=1", {"proposal": item["id"], "keep": True})
    assert status == 200 and [message["proposals"][0]["state"] for message in page["messages"]] == ["kept"]
    assert "- A finish check." in owner.call("GET", "/api/rooms/plan")[1]["text"]
    services.guard.turn_on("48215739")
    services.guard.lock()
    assert owner.call("GET", "/api/rooms/plan")[0] == 423


def test_an_outside_seat_is_switched_on_at_the_computer_only(house, room):
    _, _, _, owner, _ = house
    room_id = owner.call("POST", "/api/rooms")[1]["id"]
    assert owner.call("POST", f"/api/rooms/{room_id}/messages", {"text": "hi", "seats": ["chatgpt"], "rounds": 1})[0] == 400
    assert owner.call("POST", "/api/rooms/seat", {"seat": "chatgpt", "on": True})[0] == 404
    assert not room.seats["chatgpt"].heard


def test_safe_mode_closes_the_room_on_the_phone_too(house, room):
    server, _, _, owner, _ = house
    room_id = owner.call("POST", "/api/rooms")[1]["id"]
    request(server, "POST", "/api/guard/on", {"pin": "4821"})
    request(server, "POST", "/api/guard/lock", {})
    assert owner.call("GET", "/api/rooms")[0] == 423 and owner.call("GET", f"/api/rooms/{room_id}")[0] == 423
    assert owner.call("POST", f"/api/rooms/{room_id}/messages", {"text": "hi", "seats": ["claude"], "rounds": 1})[0] == 423
    assert not room.seats["claude"].heard


# ---- kids' safe mode -----------------------------------------------------------------------------
def test_safe_mode_stays_locked_on_the_computer(house):
    server, services, holder, owner, member = house
    request(server, "POST", "/api/guard/on", {"pin": "4821"})
    request(server, "POST", "/api/guard/lock", {})
    holder["client"] = ScriptedClient([answer("From the phone."), answer("For Max.")])
    chat = owner.call("POST", "/api/chats")[1]["id"]
    assert owner.follow(owner.say(chat, "hi"))[-1]["text"] == "From the phone."
    other = member.call("POST", "/api/chats")[1]["id"]
    assert member.follow(member.say(other, "hi"))[-1]["text"] == "For Max."
    assert services.guard.locked()  # using the phone doesn't unlock the window
    assert request(server, "GET", f"/api/conversations/{chat}")[0] == 423
    for method, path in (("GET", "/api/door"), ("POST", "/api/door"), ("POST", "/api/door/people"), ("DELETE", "/api/door/people/u0123456789")):
        assert request(server, method, path, {} if method != "GET" else None)[0] == 423
    assert not any("door" in pattern.pattern for _, pattern, _ in LOCKED_ROUTES)


def test_phone_use_does_not_keep_the_window_unlocked(house):
    server, services, _, owner, _ = house
    request(server, "POST", "/api/guard/on", {"pin": "4821"})
    before = services.guard._last_seen
    owner.call("GET", "/api/chats")
    assert services.guard._last_seen == before


# ---- a member's answers ----------------------------------------------------------------------------
def test_member_can_stop_and_only_one_answer_at_a_time(house):
    _, services, holder, _, member = house
    started, go = threading.Event(), threading.Event()

    class Slow:
        def chat(self, messages, on_text=None, **_):
            on_text("First part")
            started.set()
            go.wait(20)
            on_text(" second part")
            return {"content": "First part second part"}

    holder["client"] = Slow()
    chat = member.call("POST", "/api/chats")[1]["id"]
    run_id = member.say(chat, "long story")
    assert started.wait(10) and services.answering() and services.idle_for_self_check() == "a chat is answering"
    assert member.call("GET", f"/api/chats/{chat}")[1]["asking"] == "long story"
    assert member.call("POST", f"/api/chats/{chat}/messages", {"text": "more"})[0] == 409
    assert member.call("DELETE", f"/api/chats/{chat}")[0] == 409
    assert member.call("POST", f"/api/runs/{run_id}/stop")[0] == 200
    go.set()
    assert member.follow(run_id)[-1]["text"] == "First part\n\n(Stopped.)"
    assert not services.answering()


def test_member_turn_ends_cleanly_when_the_model_breaks(house):
    _, _, holder, _, member = house

    class Broken:
        def chat(self, *args, **_):
            raise RuntimeError("C:\\private\\path")

    holder["client"] = Broken()
    chat = member.call("POST", "/api/chats")[1]["id"]
    last = member.follow(member.say(chat, "hi"))[-1]
    assert last["type"] == "error" and "private" not in last["text"]
    holder["client"] = ScriptedClient([answer("Back.")])
    member.follow(member.say(chat, "hi again"))
    assert len(holder["client"].calls[0]["messages"]) == 2  # the failed turn isn't told to the model


def test_long_member_chats_are_trimmed_to_fit(tmp_path):
    desk = MemberDesk(tmp_path, {"id": "u1", "name": "Max"}, ask=lambda: None, record=lambda *a, **k: None)
    history = [{"role": role, "content": f"{index} " + "x" * 3000} for index in range(20) for role in ("user", "assistant")]
    messages = desk._messages({"assistant_name": "Sam", "context_size": 16384, "max_output_tokens": 2048}, history, "now")
    assert messages[0]["role"] == "system" and messages[1]["role"] == "user" and messages[-1]["content"] == "now"
    assert sum(len(item["content"]) for item in messages) < (16384 - 2048) * 3
    assert messages[-2]["content"].startswith("19 ")


def test_says_so_when_the_model_is_off(house):
    _, services, _, owner, member = house
    services.engine.state = "stopped"
    for phone in (owner, member):
        assert phone.call("GET", "/api/me")[1]["ready"] is False
        chat = phone.call("POST", "/api/chats")[1]["id"]
        assert phone.call("POST", f"/api/chats/{chat}/messages", {"text": "hi"})[0] == 409


# ---- talking out loud ---------------------------------------------------------------------------
@pytest.fixture
def speech(house, monkeypatch):
    """The house with speech set up: what it hears, in which language, and what it is asked to say."""
    server, services, *_ = house
    services.settings.update({"voice_stt_path": "whisper-server.exe", "voice_stt_model": "ggml.bin", "voice_tts": "kokoro"})
    log = {"hints": [], "said": [], "heard": {"text": "what is new", "seconds": 1.0, "language": "en", "language_p": 0.98}}
    monkeypatch.setattr(services.stt, "transcribe", lambda audio, settings, **more: log["hints"].append(more.get("prompt")) or dict(log["heard"]))
    monkeypatch.setattr(services.tts, "synthesize", lambda text, settings, language=None: log["said"].append((text, language)) or b"RIFF-sound")
    return (*house, log)


def sound(phone, chat, data=b"RIFF-words", **changes):
    headers = {"Host": ADDRESS, "Tailscale-User-Login": phone.login, "Cookie": phone.cookie, "Origin": f"https://{ADDRESS}", "Content-Type": "audio/wav", **changes}
    connection = http.client.HTTPConnection("127.0.0.1", phone.services.door.port, timeout=30)
    connection.request("POST", f"/api/chats/{chat}/hear", body=data, headers=headers)
    response = connection.getresponse()
    status, body = response.status, json.loads(response.read())
    connection.close()
    return status, body


def test_owner_and_member_talk_out_loud(speech):
    server, services, holder, owner, member, log = speech
    services.speaking_language = "ja"  # the window's own conversation
    log["heard"].update(text="apa kabar", language="id")
    for phone in (owner, member):
        holder["client"] = ScriptedClient([answer("Baik.")])
        assert phone.call("GET", "/api/me")[1]["talk"] == {"hear": True, "speak": True}
        chat = phone.call("POST", "/api/chats")[1]["id"]
        assert sound(phone, chat) == (200, {"text": "apa kabar"})
        run_id = phone.call("POST", f"/api/chats/{chat}/messages", {"text": "apa kabar", "spoken": True})[1]["run_id"]
        assert phone.follow(run_id)[-1]["text"] == "Baik."
        assert "reply in Indonesian" in holder["client"].calls[0]["messages"][-1]["content"]
        status, audio = phone.call("POST", f"/api/chats/{chat}/speak", {"text": "**Baik.**"})
        assert (status, audio, phone.last["Content-Type"]) == (200, b"RIFF-sound", "audio/wav")
        assert log["said"][-1] == ("Baik.", "id")
        assert phone.call("GET", f"/api/chats/{chat}")[1]["turns"][0]["user"] == "apa kabar"
        # Typed next: nothing about speaking.
        holder["client"] = ScriptedClient([answer("ok")])
        phone.follow(phone.say(chat, "typed"))
        assert "Said out loud" not in json.dumps(holder["client"].calls[0]["messages"][-1])
    assert services.speaking_language == "ja"
    logged = (services.home / "audit.jsonl").read_text(encoding="utf-8")
    assert "voice_heard" in logged and "apa kabar" not in logged


def test_a_members_words_are_heard_without_the_owners_names(speech):
    server, _, _, owner, member, log = speech
    request(server, "POST", "/api/memory", {"text": "- NAME-SECRET"})
    sound(member, member.call("POST", "/api/chats")[1]["id"])
    assert log["hints"] == [""]
    sound(owner, owner.call("POST", "/api/chats")[1]["id"])
    assert "NAME-SECRET" in log["hints"][-1]


def test_nobody_talks_in_someone_elses_chat(speech):
    _, services, _, owner, member, log = speech
    mine, theirs = owner.call("POST", "/api/chats")[1]["id"], member.call("POST", "/api/chats")[1]["id"]
    private = services.conversations.create("x")["id"]
    services.conversations.save_turn(private, {"user": "x", "final": "y"}, [], private=True)
    for phone, chat in ((member, mine), (owner, theirs), (owner, private)):
        assert sound(phone, chat)[0] == 404
        assert phone.call("POST", f"/api/chats/{chat}/speak", {"text": "hi"})[0] == 404
    assert sound(owner, mine, Cookie="")[0] == 401
    assert sound(owner, mine, Origin="https://evil.example")[0] == 403
    assert sound(owner, mine, **{"Content-Type": "application/json"})[0] == 403
    assert owner.call("POST", "/api/chats", {}, **{"Content-Type": "audio/wav"})[0] == 403  # sound only where it belongs
    assert log["hints"] == [] and log["said"] == []


def test_the_owners_own_voice_never_speaks_for_a_member(speech):
    _, services, _, owner, member, log = speech
    services.settings.update({"voice_tts": "voicea"})
    assert owner.call("GET", "/api/me")[1]["talk"]["speak"] is True
    assert member.call("GET", "/api/me")[1]["talk"] == {"hear": True, "speak": False}
    chat = member.call("POST", "/api/chats")[1]["id"]
    assert member.call("POST", f"/api/chats/{chat}/speak", {"text": "I agree to pay."})[0] == 503
    assert log["said"] == []


def test_speech_limits_and_problems(speech, monkeypatch):
    from axiom_ai_engine.voice import VoiceError

    _, services, _, owner, _, log = speech
    chat = owner.call("POST", "/api/chats")[1]["id"]
    assert sound(owner, chat, **{"Content-Length": str(50 * 1024 * 1024)})[0] == 413
    for bad in ("", "x" * 1001):
        assert owner.call("POST", f"/api/chats/{chat}/speak", {"text": bad})[0] == 400
    assert owner.call("POST", f"/api/chats/{chat}/speak", {"text": "***"})[0] == 204 and log["said"] == []

    def broken(*args, **more):
        raise VoiceError("C:\\private\\whisper-server.exe")

    monkeypatch.setattr(services.stt, "transcribe", broken)
    status, body = sound(owner, chat)
    assert status == 503 and "private" not in body["error"]
    services.settings.update({"voice_tts": "system", "voice_stt_model": ""})
    assert owner.call("GET", "/api/me")[1]["talk"] == {"hear": False, "speak": False}


def test_one_recording_at_a_time_for_each_person(speech, monkeypatch):
    _, services, _, owner, member, log = speech
    started, go = threading.Event(), threading.Event()

    def slow(audio, settings, **more):
        started.set()
        go.wait(20)
        return dict(log["heard"])

    monkeypatch.setattr(services.stt, "transcribe", slow)
    chat, results = owner.call("POST", "/api/chats")[1]["id"], []
    first = threading.Thread(target=lambda: results.append(sound(owner, chat)))
    first.start()
    assert started.wait(10)
    assert sound(owner, chat)[0] == 409
    second = threading.Thread(target=lambda: results.append(sound(member, member.call("POST", "/api/chats")[1]["id"])))
    second.start()  # someone else isn't held up by it
    go.set()
    first.join(20), second.join(20)
    assert [status for status, _ in results] == [200, 200]


def test_talking_from_the_phone_with_the_window_locked(speech):
    server, services, holder, owner, _, _ = speech
    request(server, "POST", "/api/guard/on", {"pin": "4821"})
    request(server, "POST", "/api/guard/lock", {})
    chat = owner.call("POST", "/api/chats")[1]["id"]
    assert owner.call("POST", "/api/talk")[0] == 200 and sound(owner, chat)[0] == 200
    assert services.guard.locked()


# ---- how the assistant looks --------------------------------------------------------------------
MP4, PNG = b"\x00\x00\x00\x18ftypmp42 film ", b"\x89PNG\r\n\x1a\n picture"


@pytest.fixture
def looks(house):
    folder = house[1].avatar.folder
    (folder / "clips").mkdir(parents=True)
    for name in ("idle", "shift", "sit", "sit-shift", "explain", "work"):
        (folder / "clips" / f"{name}.mp4").write_bytes(MP4 + name.encode())
    (folder / "picture.png").write_bytes(PNG)
    (folder / "fullbody.png").write_bytes(PNG + b" all")
    return house


def test_owner_sees_the_look_chosen_on_the_computer(looks):
    server, services, _, owner, member = looks
    assert owner.call("GET", "/api/me")[1]["look"] == {"clips": ["idle", "shift", "explain"], "still": "fullbody", "closeup": None}
    status, film = owner.call("GET", "/api/look/idle")
    assert (status, film, owner.last["Content-Type"]) == (200, MP4 + b"idle", "video/mp4")
    assert owner.call("GET", "/api/look/fullbody")[1] == PNG + b" all" and owner.last["Content-Type"] == "image/png"
    services.settings.update({"avatar_body_pose": "sit"})
    assert owner.call("GET", "/api/me")[1]["look"]["clips"] == ["sit", "sit-shift"]


def test_owner_sees_the_closeup_when_there_is_one(looks):
    server, services, _, owner, member = looks
    assert owner.call("GET", "/api/look/closeup-still")[0] == 404
    folder = services.closeup.folder
    folder.mkdir()
    for name, data in (("still.jpg", b"STILL"), ("idle.bin", b"IDLE"), ("closeup.json", b'{"box": [1, 2, 3, 4], "size": [5, 6], "look": "x"}')):
        (folder / name).write_bytes(data)
    assert owner.call("GET", "/api/me")[1]["look"]["closeup"] == {"box": [1, 2, 3, 4], "size": [5, 6], "talk": False}
    assert owner.call("GET", "/api/look/closeup-still")[:2] == (200, b"STILL") and owner.last["Content-Type"] == "image/jpeg"
    assert owner.call("GET", "/api/look/closeup-idle")[1] == b"IDLE"
    assert owner.call("GET", "/api/look/closeup-talk")[0] == 404
    for phone, status in ((member, 404), (Phone(services, OWNER), 401)):
        assert phone.call("GET", "/api/look/closeup-still")[0] == status
    assert member.call("GET", "/api/me")[1]["look"]["closeup"] is None
    (folder / "closeup.json").write_text("not json", encoding="utf-8")
    assert owner.call("GET", "/api/me")[1]["look"]["closeup"] is None and owner.call("GET", "/api/look/closeup-still")[0] == 404


def test_a_kept_clip_still_needs_the_person_signed_in(looks):
    server, services, _, owner, member = looks
    owner.call("GET", "/api/look/idle")
    kept = {"If-None-Match": owner.last["ETag"]}
    assert owner.last["Cache-Control"] == "private, no-cache"
    assert owner.call("GET", "/api/look/idle", **kept)[:2] == (304, b"")
    (services.avatar.folder / "clips" / "idle.mp4").write_bytes(MP4 + b"new")
    assert owner.call("GET", "/api/look/idle", **kept) == (200, MP4 + b"new")
    owner.cookie = ""
    assert owner.call("GET", "/api/look/idle", **kept)[0] == 401
    assert "look" not in owner.call("GET", "/api/me")[1]


def test_members_and_other_names_get_no_pictures(looks, monkeypatch):
    server, services, _, owner, member = looks
    assert member.call("GET", "/api/me")[1]["look"] == {"clips": [], "still": "", "closeup": None}
    for name in ("idle", "picture", "fullbody", "closeup-still", "closeup-idle", "closeup-talk"):
        assert member.call("GET", f"/api/look/{name}")[0] == 404
    for name in ("work", "talk", "mouths", "mouths.json", "..%2fsettings", "../settings.json"):
        assert owner.call("GET", f"/api/look/{name}")[0] == 404, name
    # Not a film, or too big for a phone.
    (services.avatar.folder / "clips" / "explain.mp4").write_bytes(b"not a film at all")
    assert owner.call("GET", "/api/look/explain")[0] == 404
    monkeypatch.setattr("axiom_ai_engine.avatar.MAX_AWAY_CLIP_BYTES", 5)
    assert owner.call("GET", "/api/me")[1]["look"]["clips"] == [] and owner.call("GET", "/api/look/idle")[0] == 404


def test_spoken_piece_comes_with_its_gesture(speech):
    server, services, holder, owner, member, log = speech
    chat = owner.call("POST", "/api/chats")[1]["id"]
    for text, move in (("Shall I send it now?", "question@0.00"), ("It is three.", "")):
        assert owner.call("POST", f"/api/chats/{chat}/speak", {"text": text})[0] == 200
        assert owner.last["X-Move"] == move


# ---- courses for people who sign in ------------------------------------------------------------
@pytest.fixture
def school(house):
    server, services, holder, owner, member = house
    course = {**COURSE, "lessons": [{"id": "1", "title": "Your job", "steps": [
        {"type": "say", "text": "Today is about your job. Open [the app](https://app.example/).", "picture": {"file": "one.png", "alt": "One"}},
        {"type": "do", "text": "Edit the newsletter.", "for": ["Max"], "picture": {"file": "max.png", "alt": "Max"}},
        {"type": "do", "text": "Check the satellite picture.", "for": ["Omar"], "picture": {"file": "omar.png", "alt": "Omar"}},
        {"type": "do", "text": "Ask Robin.", "for": "others"}]}]}
    folder = services.home / "courses"
    (folder / "welcome.json").write_text(json.dumps(course), encoding="utf-8")
    (folder / "private.json").write_text(json.dumps({**COURSE, "id": "private", "title": "Owner only", "names": ["secret course"]}), encoding="utf-8")
    (folder / "welcome.pictures").mkdir()
    for name in ("one", "max", "omar"):
        (folder / "welcome.pictures" / f"{name}.png").write_bytes(b"\x89PNG " + name.encode())
    return server, services, holder, owner, member


def share(server, course="welcome", on=True):
    assert request(server, "POST", "/api/courses/share", {"course": course, "on": on})[0] == 200


def test_member_takes_a_shared_course_as_themselves(school):
    server, services, holder, _, member = school
    share(server)
    holder["client"] = client = ScriptedClient([answer("It is the letter we send out. See [more](https://evil.example/).")])
    chat = member.call("POST", "/api/chats")[1]["id"]
    events = member.follow(member.say(chat, "start onboarding"))
    final = events[-1]["text"]
    assert final.startswith("Hi Max.") and "Today is about your job" in final
    assert events[0] == {"type": "links", "urls": ["https://app.example/"]}
    assert events[1] == {"type": "picture", "course": "welcome", "file": "one.png", "alt": "One"} and events[2]["type"] == "choices"
    assert "Edit the newsletter" in member.follow(member.say(chat, "next"))[-1]["text"]
    events = member.follow(member.say(chat, "What is the newsletter?"))
    assert events[-1]["text"].startswith("It is the letter") and not any(event["type"] == "links" for event in events)
    assert client.calls[0]["tools"] == [] and "satellite" not in json.dumps(client.calls)
    # Their record is in their own folder, and the owner sees it and signs it off.
    person = services.people.by_login(MEMBER)["id"]
    assert (services.home / "people" / person / "courses" / f"{person}.json").is_file() and not services.courses.learners()
    member.follow(member.say(chat, "done"))
    row = json.loads(request(server, "GET", "/api/courses")[1])["learners"][0]
    assert (row["name"], row["learner"], row["signs_in"]) == ("Max", person, True) and row["questions"][0]["q"] == "What is the newsletter?"
    assert "Day 1: finished" in services.courses.handle(None, "how is Max doing with onboarding").text
    assert request(server, "POST", "/api/courses/sign-off", {"learner": person, "course": "welcome", "lesson": "1"})[0] == 200
    assert json.loads(request(server, "GET", "/api/courses")[1])["learners"][0]["lessons"][0]["signed_off"]
    # Reading the chat again shows the same things.
    assert [event["type"] for event in member.call("GET", f"/api/chats/{chat}")[1]["turns"][0]["shown"]] == ["links", "picture", "choices"]


def test_member_reaches_only_shared_courses_and_their_own_pictures(school):
    server, services, holder, _, member = school
    holder["client"] = client = ScriptedClient([answer("I can't."), answer("I can't."), answer("Hello."), answer("Off now.")])
    chat = member.call("POST", "/api/chats")[1]["id"]
    picture = "/api/courses/welcome/pictures/{}.png".format
    assert member.follow(member.say(chat, "start onboarding"))[-1]["text"] == "I can't."  # nothing is shared yet
    assert member.call("GET", picture("one"))[0] == 400
    share(server)
    assert member.follow(member.say(chat, "start the secret course"))[-1]["text"] == "I can't."
    assert "Owner only" not in json.dumps(client.calls)
    assert member.call("GET", picture("one")) == (200, b"\x89PNG one") and member.call("GET", picture("max"))[0] == 200
    assert member.call("GET", picture("omar"))[0] == 400
    assert member.call("POST", "/api/courses/share", {"course": "private", "on": True})[0] == 404
    # Someone else's progress isn't theirs to ask for.
    services.courses.begin("welcome", "Dana")
    services.courses.handle(services.courses.begin("welcome", "Dana"), "Start")
    assert "Dana" not in member.follow(member.say(chat, "how is Dana doing with onboarding"))[-1]["text"]
    # Taking the course back ends it, also in the middle.
    member.follow(member.say(chat, "start onboarding"))
    share(server, on=False)
    assert "ended the lesson" in member.follow(member.say(chat, "next"))[-1]["text"]


def test_member_course_goes_on_without_the_model(school):
    server, services, _, _, member = school
    share(server)
    services.engine.state = "stopped"
    chat = member.call("POST", "/api/chats")[1]["id"]
    assert "Today is about your job" in member.follow(member.say(chat, "start onboarding"))[-1]["text"]
    assert "saved your question for Robin" in member.follow(member.say(chat, "what is this about?"))[-1]["text"]
