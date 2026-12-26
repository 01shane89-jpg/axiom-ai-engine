"""The starter: only the owner, signed in, over the private network, can open the closed app."""

from __future__ import annotations

import http.client
import json
import socket
import threading
import time

import pytest

from axiom_ai_engine import starter as module
from axiom_ai_engine.doorstep import COOKIE, LET_GO, let_go
from axiom_ai_engine.people import People
from axiom_ai_engine.starter import FILES, Starter
from test_door import ADDRESS, MEMBER, OWNER, PASSWORD, house, quick_hash  # noqa: F401  (fixtures)
from test_server import app  # noqa: F401  (fixture)


def free_port() -> int:
    with socket.socket() as found:
        found.bind(("127.0.0.1", 0))
        return found.getsockname()[1]


def until(check, seconds=10.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return False


class Hall:
    def __init__(self, home) -> None:
        self.people, self.port, self.opened, self.go = People(home), free_port(), [], True
        self.people.set_up(on=True, address=ADDRESS)
        self.cookies = {}
        for name, login, role in (("Olive", OWNER, "owner"), ("Max", MEMBER, "member")):
            person, code = self.people.add(name, login, role)
            self.cookies[login] = f"{COOKIE}={self.people.join(person['id'], code, PASSWORD)}"
        self.starter = Starter(home, port=self.port, launch=lambda: self.opened.append(1), keep_going=lambda: self.go, look_again=0.05, opening=0.5)
        self.thread = threading.Thread(target=self.starter.run, daemon=True)

    def listening(self) -> bool:
        try:
            socket.create_connection(("127.0.0.1", self.port), timeout=0.5).close()
            return True
        except OSError:
            return False

    def call(self, method, path, login=OWNER, **changes):
        headers = {"Host": ADDRESS, "Tailscale-User-Login": login, "Cookie": self.cookies.get(login, "")}
        if method != "GET":
            headers.update({"Origin": f"https://{ADDRESS}", "Content-Type": "application/json"})
        headers.update({key.replace("_", "-"): value for key, value in changes.items()})
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.request(method, path, body="{}" if method != "GET" else None, headers={key: value for key, value in headers.items() if value})
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, json.loads(data) if "json" in response.getheader("Content-Type") else data


@pytest.fixture
def hall(tmp_path):
    it = Hall(tmp_path)
    it.thread.start()
    assert until(it.listening)
    yield it
    it.go = False
    it.thread.join(10)
    assert not it.thread.is_alive()


def test_the_owner_opens_it_once(hall):
    assert hall.call("GET", "/api/starter") == (200, {"assistant": "Sam", "owner": True, "signed_in": True})
    assert hall.opened == []  # looking isn't asking: browsers load pages ahead of time
    assert hall.call("POST", "/api/open")[0] == 202
    assert until(lambda: hall.opened == [1])
    log = hall.starter.home / "starter.log"
    assert until(lambda: "not_opened" in log.read_text("utf-8"))  # nothing took the port in this test, and it says so
    assert OWNER not in log.read_text("utf-8") and "Olive" not in log.read_text("utf-8")
    assert until(hall.listening) and hall.opened == [1]


@pytest.mark.parametrize("changes, status", [
    ({"login": MEMBER}, 403),
    ({"login": "stranger@example.com"}, 403),
    ({"login": ""}, 403),
    ({"Cookie": ""}, 401),
    ({"Cookie": f"{COOKIE}=made-up"}, 401),
    ({"Origin": "https://evil.example"}, 403),
    ({"Origin": ""}, 403),
    ({"Content_Type": "text/plain"}, 403),
    ({"Host": "evil.example"}, 403),
    ({"Tailscale_Funnel_Request": "?1"}, 403),
])
def test_nobody_else_can(hall, changes, status):
    assert hall.call("POST", "/api/open", **changes)[0] == status
    time.sleep(0.2)
    assert hall.opened == [] and hall.listening()


def test_a_members_session_with_the_owners_name_is_refused(hall):
    assert hall.call("POST", "/api/open", Cookie=hall.cookies[MEMBER])[0] == 401
    assert hall.call("GET", "/api/starter", login=MEMBER)[1]["owner"] is False


def test_it_has_no_other_route(hall):
    for method, path in (("GET", "/api/me"), ("GET", "/api/chats"), ("POST", "/api/chats"), ("DELETE", "/api/chats/c0123456789ab"), ("GET", "/../settings.json"), ("POST", "/api/sign-in")):
        status, body = hall.call(method, path)
        assert status == 503 and body["closed"] is True and set(body) == {"error", "closed"}
    for path in FILES:
        assert hall.call("GET", path)[0] == 200
        assert hall.call("GET", path, login="stranger@example.com")[0] == 403


def test_open_sam_on_the_website_shows_the_page_that_opens_it(hall):
    """It used to show a bare error, with nothing to press."""
    assert hall.call("GET", "/reel") == (200, hall.call("GET", "/")[1])
    assert b"starter.js" in hall.call("GET", "/reel")[1] and hall.opened == []  # asking for the page opens nothing


def test_a_phone_cannot_send_it_away(hall):
    assert hall.call("POST", LET_GO, X_Sam="let-go")[0] == 403
    assert hall.call("POST", LET_GO, X_Sam="let-go", Host=f"127.0.0.1:{hall.port}")[0] == 403  # Tailscale names a person
    assert hall.call("POST", LET_GO, Host=f"127.0.0.1:{hall.port}", login="")[0] == 403  # a web page can't add the header
    assert hall.listening()


def test_the_switch_off_shuts_it(hall):
    hall.people.set_up(on=False, address=ADDRESS)
    assert until(lambda: not hall.listening())
    hall.people.set_up(on=True, address=ADDRESS)
    assert until(hall.listening)


def test_taking_it_away_stops_it(hall):
    hall.go = False
    assert until(lambda: not hall.thread.is_alive()) and not hall.listening()


def test_a_failed_start_is_noted_and_it_stands_again(hall):
    def broken():
        raise OSError("no")
    hall.starter.launch = broken
    assert hall.call("POST", "/api/open")[0] == 202
    assert until(lambda: (hall.starter.home / "starter.log").is_file() and '"failed"' in (hall.starter.home / "starter.log").read_text("utf-8"))
    assert until(hall.listening)


def test_the_app_takes_the_port_and_gives_it_back(house):  # noqa: F811
    _, services, _, owner, _ = house
    port = services.door.port
    opened = []
    starter = Starter(services.home, port=port, launch=lambda: opened.append(1), look_again=0.05, opening=5)
    going = [True]
    starter.keep_going = lambda: going[0]
    thread = threading.Thread(target=starter.run, daemon=True)
    thread.start()
    try:
        assert owner.call("GET", "/api/me")[1]["signed_in"] is True  # the app keeps the port while it is open
        services.door.close()
        assert until(lambda: _starter_there(owner))
        assert owner.call("GET", "/api/chats")[1]["closed"] is True
        services.door.apply()  # the app opens again by hand
        assert services.door.problem == "" and services.door.httpd is not None
        assert owner.call("GET", "/api/me")[1]["signed_in"] is True
        assert opened == []
    finally:
        going[0] = False
        thread.join(10)


def _starter_there(owner) -> bool:
    try:
        return owner.call("GET", "/api/starter")[0] == 200
    except OSError:
        return False


def test_another_program_on_the_port_is_left_alone(app):  # noqa: F811
    _, services, _ = app
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        services.door.port = other.getsockname()[1]
        services.people.set_up(on=True, address=ADDRESS)
        assert let_go(services.door.port) is False
        services.door.apply()
        assert services.door.httpd is None and "already in use" in services.door.problem


def test_the_app_tries_again_when_the_port_was_taken_as_it_opened(app, monkeypatch):  # noqa: F811
    """The starter can hold the port and not answer yet. The phone pages used to stay shut then."""
    monkeypatch.setattr("axiom_ai_engine.door.TRY_AGAIN_SECONDS", 0.05)
    _, services, _ = app
    door = services.door
    other = socket.socket()
    try:
        other.bind(("127.0.0.1", 0))
        other.listen()
        door.port = other.getsockname()[1]
        services.people.set_up(on=True, address=ADDRESS)
        door.apply()
        assert door.httpd is None and door.problem
        other.close()
        assert until(lambda: door.httpd is not None) and door.problem == ""
        door.close()
        door._apply()  # a try that was already waiting when the app closed
        assert door.httpd is None
    finally:
        other.close()
        door.close()


def test_the_app_stops_trying_after_a_while(app, monkeypatch):  # noqa: F811
    monkeypatch.setattr("axiom_ai_engine.door.TRY_AGAIN_SECONDS", 0.05)
    monkeypatch.setattr("axiom_ai_engine.door.STOP_TRYING_SECONDS", 0.2)
    _, services, _ = app
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        services.door.port = other.getsockname()[1]
        services.people.set_up(on=True, address=ADDRESS)
        services.door.apply()
        assert until(lambda: services.door._trying is None) and services.door.httpd is None and "already in use" in services.door.problem


def test_the_command_is_fixed(monkeypatch):
    seen = []
    monkeypatch.setattr(module.subprocess, "Popen", lambda command, **more: seen.append(command))
    module.open_app()
    assert seen == [[module.windowless_python(), "-m", "axiom_ai_engine"]]


@pytest.mark.skipif(module.sys.platform != "win32", reason="the Windows sign-in list")
def test_on_and_off_at_sign_in(monkeypatch):
    monkeypatch.setattr(module, "RUN_NAME", "Sam starter test")
    try:
        module.set_at_sign_in(True)
        assert module.at_sign_in()
    finally:
        module.set_at_sign_in(False)
    assert not module.at_sign_in()
    module.set_at_sign_in(False)  # twice is fine
