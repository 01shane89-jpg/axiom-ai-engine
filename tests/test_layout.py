"""The Claude-app style layout: the chat list knows which chats are writing an answer,
and the page carries the tool rail, chat search and the list panes."""

from __future__ import annotations

import json
import types

from test_server import app, request  # noqa: F401  (fixture)


def test_chats_writing_an_answer_are_marked_working(app):  # noqa: F811
    server, services, *_ = app
    status, data, _ = request(server, "POST", "/api/conversations", {})
    chat = json.loads(data)
    state = json.loads(request(server, "GET", "/api/state")[1])
    assert next(item for item in state["conversations"] if item["id"] == chat["id"])["working"] is False
    services.runs["r-test"] = types.SimpleNamespace(done=False)
    services.active_by_conversation[chat["id"]] = "r-test"
    state = json.loads(request(server, "GET", "/api/state")[1])
    assert next(item for item in state["conversations"] if item["id"] == chat["id"])["working"] is True
    services.runs["r-test"].done = True
    state = json.loads(request(server, "GET", "/api/state")[1])
    assert next(item for item in state["conversations"] if item["id"] == chat["id"])["working"] is False


def test_page_has_the_rail_search_and_panes(app):  # noqa: F811
    server, *_ = app
    page = request(server, "GET", "/")[1].decode()
    for marker in ('class="rail"', 'id="rail-sam"', 'data-view="chats"', 'data-view="folders"', 'data-view="jobs"',
                   'id="chat-search"', 'data-pane="folders"', 'data-pane="jobs"', 'id="open-memory"', 'id="open-settings"'):
        assert marker in page, marker


def test_the_link_check_has_its_own_place_for_the_answer(app):  # noqa: F811
    server, *_ = app
    page = request(server, "GET", "/")[1].decode()
    script = request(server, "GET", "/app.js")[1].decode()
    assert 'id="link-result"' in page and 'id="link-summary"' in page
    # Not the line by the message box: every refresh wipes it and a conversation hides it.
    assert 'checkRemoteNow($("composer-hint")' not in script


def test_the_main_save_keeps_a_typed_code(app):  # noqa: F811
    """It closed Settings and dropped a typed pairing code without a word (24 Dec)."""
    server, *_ = app
    script = request(server, "GET", "/app.js")[1].decode()
    assert 'if (await saveSettings() && await saveTypedCodes()) $("settings-dialog").close();' in script


def test_each_other_computer_has_its_own_code(app):  # noqa: F811
    server, services, *_ = app
    code = "ABCD-EFGH-2345-ABCD-EFGH-2345"
    assert request(server, "POST", "/api/pairing-code", {"code": code, "computer": "other-computer-2"})[0] == 200
    assert request(server, "POST", "/api/pairing-code", {"code": code, "computer": "other-computer-3"})[0] == 400
    others = json.loads(request(server, "GET", "/api/state")[1])["other_computers"]
    assert [(other["id"], other["code_set"]) for other in others] == [("other-computer", False), ("other-computer-2", True)]
    assert request(server, "POST", "/api/pairing-code", {"code": code})[0] == 200  # the first, when nothing is named
    assert all(stored.is_set() for stored in services.pairing_codes)
