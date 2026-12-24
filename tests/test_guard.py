"""Safe mode: locked with a PIN, no advice, always back to their parents."""

from __future__ import annotations

import json
import time

import pytest

from axiom_ai_engine.guard import DEFAULT_DANGER, PARENT_LINE, SAFE_FALLBACK, Guard, GuardError, safe_reply
from conftest import ScriptedClient, answer
from test_server import app, request  # noqa: F401  (fixture)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_off_by_default_and_pin_rules(home):
    guard = Guard(home)
    assert not guard.enabled() and not guard.locked()
    with pytest.raises(GuardError):
        guard.turn_on("12")
    with pytest.raises(GuardError):
        guard.turn_on("abcd")
    # The random salt and hash are hex, so four digits turn up in them by chance about once in
    # 700 runs. Eight never do in practice.
    guard.turn_on("48215739")
    assert guard.enabled() and not guard.locked()  # the owner who set it stays in
    stored = (home / "guard.json").read_text(encoding="utf-8")
    assert "48215739" not in stored and "pin_hash" in stored


def test_lock_unlock_wrong_pin_and_lockout(home):
    clock = Clock()
    guard = Guard(home, clock=clock)
    guard.turn_on("4821")
    guard.lock()
    assert guard.locked()
    with pytest.raises(GuardError):
        guard.turn_on("9999")  # can't replace the PIN while locked
    for _ in range(5):
        with pytest.raises(GuardError):
            guard.unlock("0000")
    with pytest.raises(GuardError, match="Too many"):
        guard.unlock("4821")  # even the right PIN waits during the lockout
    clock.now += 61
    guard.unlock("4821")
    assert not guard.locked()


def test_locks_itself_after_idle_minutes(home):
    clock = Clock()
    guard = Guard(home, clock=clock)
    guard.turn_on("4821", idle_minutes=5)
    clock.now += 4 * 60
    guard.seen()
    clock.now += 4 * 60
    assert not guard.locked()
    clock.now += 6 * 60
    assert guard.locked()


def test_new_guard_starts_locked_after_restart(home):
    Guard(home).turn_on("4821")
    assert Guard(home).locked()  # a fresh start of the app is locked


def test_danger_gets_the_fixed_answer_without_the_model():
    client = ScriptedClient([])
    reply, how = safe_reply(client, [], "someone hit me at school")
    assert (reply, how) == (DEFAULT_DANGER, "danger") and client.calls == []


def test_advice_is_replaced():
    client = ScriptedClient([answer("You should just ignore her and find new friends."), answer("ADVICE")])
    reply, how = safe_reply(client, [], "my friend is mean to me")
    assert (reply, how) == (SAFE_FALLBACK, "fallback")
    assert client.calls[0]["tools"] == [] and client.calls[1]["tools"] == []


def test_checked_answer_always_points_to_parents():
    client = ScriptedClient([answer("Octopuses have three hearts!"), answer("OK")])
    reply, how = safe_reply(client, [], "tell me an animal fact")
    assert reply.startswith("Octopuses have three hearts!") and reply.endswith(PARENT_LINE) and how == "added_parent_line"
    client = ScriptedClient([answer("Octopuses have three hearts! Ask your mom which animal she likes."), answer("OK")])
    assert safe_reply(client, [], "tell me an animal fact")[1] == "checked"


def test_a_broken_check_falls_back():
    class Broken:
        def chat(self, messages, tools=None, on_text=None):
            raise RuntimeError("model gone")

    assert safe_reply(Broken(), [], "hello") == (SAFE_FALLBACK, "fallback")
    client = ScriptedClient([answer("Hi there! Talk with your dad."), answer("maybe")])
    assert safe_reply(client, [], "hello")[0] == SAFE_FALLBACK  # anything but OK is not OK


def wait_done(server, run_id):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if json.loads(request(server, "GET", f"/api/runs/{run_id}/events?after=0&wait=1")[1])["done"]:
            time.sleep(0.2)
            return
    raise AssertionError("run did not finish")


def test_locked_app_only_allows_safe_chats(app):  # noqa: F811
    server, services, holder = app
    services.engine.state = "ready"
    services.engine.mode = "external"
    services.engine.external_url = "http://127.0.0.1:9"
    owner_chat = json.loads(request(server, "POST", "/api/conversations", {})[1])
    assert request(server, "POST", "/api/guard/on", {"pin": "4821"})[0] == 200
    assert request(server, "POST", "/api/guard/lock", {})[0] == 200

    # Owner's things are out of reach.
    for method, path, body in [("POST", "/api/settings", {"theme": "dark"}), ("POST", "/api/folders", {"path": "/tmp", "mode": "read"}),
                               ("POST", "/api/memory", {"text": "x"}), ("GET", "/api/audit", None), ("POST", "/api/guard/off", {"pin": "4821"}),
                               ("GET", f"/api/conversations/{owner_chat['id']}", None),
                               ("POST", f"/api/conversations/{owner_chat['id']}/messages", {"text": "hi"}),
                               ("DELETE", f"/api/conversations/{owner_chat['id']}", None)]:
        assert request(server, method, path, body)[0] == 423, path
    state = json.loads(request(server, "GET", "/api/state")[1])
    assert state["guard"]["locked"] and state["conversations"] == [] and state["memory"] == ""
    assert "pin_hash" not in json.dumps(state)

    # A new chat is a safe chat; its answer is checked, uses no tools, and isn't streamed.
    chat = json.loads(request(server, "POST", "/api/conversations", {})[1])
    assert chat.get("safe") is True
    holder["client"] = ScriptedClient([answer("You should stay up late, it's fun!"), answer("ADVICE")])
    save, done_when_saved = services.conversations.save_turn, []
    services.conversations.save_turn = lambda *args: (done_when_saved.append(any(run.done for run in services.runs.values())), save(*args))
    run_id = json.loads(request(server, "POST", f"/api/conversations/{chat['id']}/messages", {"text": "can I stay up late?"})[1])["run_id"]
    wait_done(server, run_id)
    assert done_when_saved == [False]  # saved first, so the next message never misses this one
    events = json.loads(request(server, "GET", f"/api/runs/{run_id}/events?after=0")[1])["events"]
    assert [event["type"] for event in events] == ["started", "final", "done"]
    assert events[1]["text"] == SAFE_FALLBACK
    assert all(call["tools"] == [] for call in holder["client"].calls)
    saved = json.loads(request(server, "GET", f"/api/conversations/{chat['id']}")[1])
    assert saved["turns"][0]["final"] == SAFE_FALLBACK
    log = (services.home / "audit.jsonl").read_text(encoding="utf-8") if (services.home / "audit.jsonl").exists() else ""
    assert "stay up late" not in log  # the words never go in the activity log

    # Wrong PIN stays locked; the right one opens everything again.
    assert request(server, "POST", "/api/guard/unlock", {"pin": "1111"})[0] == 403
    assert request(server, "POST", "/api/settings", {"theme": "dark"})[0] == 423
    assert request(server, "POST", "/api/guard/unlock", {"pin": "4821"})[0] == 200
    assert request(server, "POST", "/api/settings", {"theme": "dark"})[0] == 200
    listed = json.loads(request(server, "GET", "/api/state")[1])["conversations"]
    assert {item["id"] for item in listed} == {owner_chat["id"], chat["id"]}
    # The safe chat stays safe even for the owner; the page can't turn it off.
    request(server, "POST", f"/api/conversations/{chat['id']}", {"title": "Kids", "safe": False})
    assert services.conversations.get(chat["id"])["safe"] is True
