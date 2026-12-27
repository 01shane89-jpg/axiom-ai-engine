from __future__ import annotations

import http.client
import json
import time

import pytest

from axiom_ai_engine.server import AppServer, Services
from conftest import ScriptedClient, answer, tool_call


@pytest.fixture
def app(home):
    holder = {}
    services = Services(home, client_factory=lambda url, model, settings: holder["client"])
    server = AppServer(services)
    server.start()
    yield server, services, holder
    server.stop()


def request(server, method, path, body=None, token=True, host=None):
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    headers = {"Host": host or f"127.0.0.1:{server.port}"}
    if token:
        headers["X-Axiom-Token"] = server.token
    payload = None
    if body is not None:
        payload = json.dumps(body)
        headers["Content-Type"] = "application/json"
    connection.request(method, path, body=payload, headers=headers)
    response = connection.getresponse()
    data = response.read()
    connection.close()
    return response.status, data, dict(response.getheaders())


def test_page_has_token_and_security_headers(app):
    server, *_ = app
    status, data, headers = request(server, "GET", "/", token=False)
    assert status == 200 and server.token.encode() in data
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]


def test_api_needs_token_and_right_host(app):
    server, *_ = app
    assert request(server, "GET", "/api/state", token=False)[0] == 403
    assert request(server, "GET", "/api/state", host="evil.example")[0] == 403
    assert request(server, "GET", "/", token=False, host=f"attacker.test:{server.port}")[0] == 403
    assert request(server, "GET", "/api/state")[0] == 200


def test_chat_needs_running_engine(app):
    server, *_ = app
    _, data, _ = request(server, "POST", "/api/conversations", {})
    conversation = json.loads(data)
    status, data, _ = request(server, "POST", f"/api/conversations/{conversation['id']}/messages", {"text": "hi"})
    assert status == 409


def test_full_turn_through_the_api(app, workspace):
    server, services, holder = app
    status, data, _ = request(server, "POST", "/api/folders", {"path": str(workspace), "mode": "code"})
    folder = json.loads(data)
    holder["client"] = ScriptedClient([
        tool_call("edit_file", folder_id=folder["id"], path="src/app.py", old_text="a - b", new_text="a + b"),
        answer("Fixed."),
    ])
    services.engine.state = "ready"
    services.engine.mode = "external"
    services.engine.external_url = "http://127.0.0.1:9"
    conversation = json.loads(request(server, "POST", "/api/conversations", {})[1])
    run_id = json.loads(request(server, "POST", f"/api/conversations/{conversation['id']}/messages", {"text": "fix add"})[1])["run_id"]
    # Wait by the clock, not by a count of requests: with after=0 the server answers at
    # once while there are events, so a slow test machine ran out of tries mid-turn.
    done, deadline = False, time.monotonic() + 30
    while not done and time.monotonic() < deadline:
        done = json.loads(request(server, "GET", f"/api/runs/{run_id}/events?after=0&wait=1")[1])["done"]
        if not done:
            time.sleep(0.05)
    assert done
    time.sleep(0.2)
    changes = json.loads(request(server, "GET", f"/api/runs/{run_id}/changes")[1])["changes"]
    assert len(changes) == 1
    assert request(server, "POST", f"/api/changes/{changes[0]['change_id']}/undo", {})[0] == 200
    assert "a - b" in (workspace / "src" / "app.py").read_text(encoding="utf-8")
    saved = json.loads(request(server, "GET", f"/api/conversations/{conversation['id']}")[1])
    assert saved["title"] == "fix add" and saved["turns"][0]["final"] == "Fixed." and "history" not in saved


def test_bad_bodies_are_refused(app):
    server, *_ = app
    assert request(server, "POST", "/api/settings", {"context_size": 5})[0] == 400
    assert request(server, "POST", "/api/settings", {"engine_mode": "external", "external_url": "http://10.0.0.5:1234"})[0] == 400
    assert request(server, "POST", "/api/folders", {"path": "relative", "mode": "read"})[0] == 400
    assert request(server, "GET", "/api/conversations/c../../etc")[0] == 404


def test_theme_is_saved_and_served_without_a_flash(app):
    server, services, _ = app
    status, data, _ = request(server, "GET", "/", token=False)
    assert b'data-theme="light"' in data
    status, body, _ = request(server, "POST", "/api/settings", {"theme": "dark"})
    assert status == 200 and json.loads(body)["theme"] == "dark"
    _, data, _ = request(server, "GET", "/", token=False)
    assert b'data-theme="dark"' in data
    status, body, _ = request(server, "POST", "/api/settings", {"theme": "neon"})
    assert json.loads(body)["theme"] == "light"
    for path, kind in [("/logo.png", "image/png"), ("/logo-small.png", "image/png"), ("/plex-sans.woff2", "font/woff2"), ("/plex-mono.woff2", "font/woff2")]:
        status, data, headers = request(server, "GET", path, token=False)
        assert status == 200 and headers["Content-Type"] == kind and len(data) > 1000


def test_a_setting_that_is_gone_stops_nothing(app):
    server, home, _ = app
    assert request(server, "POST", "/api/settings", {"assist_show_her": True, "assist_side": "left"})[0] == 200
    settings = json.loads(request(server, "GET", "/api/state")[1])["settings"]
    assert "assist_show_her" not in settings and settings["assist_side"] == "left"
