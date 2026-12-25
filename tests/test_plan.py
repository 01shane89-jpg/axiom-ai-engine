"""The development model: the models propose, only the owner decides, and every decision is on record."""

from __future__ import annotations

import json

import pytest

from axiom_ai_engine import room as module
from axiom_ai_engine.plan import MAX_PLAN_CHARS, PlanError, changed, proposals_in, version
from axiom_ai_engine.room import RoomError
from test_room import KEY, made, on, say  # noqa: F401  (fixtures)
from test_server import app, request  # noqa: F401

PLAN = "# Sam's development model\n\n## Goal\n\nFinish hard jobs.\n\n## Already tried\n\n- A finish check: no gain.\n\n## Next\n\n- Nothing yet.\n"


def block(title="Add the memory result", section="Already tried", old="", new="- Twice the memory: 13 of 38.", why="build/results.md, line 9"):
    return f"PROPOSE: {title}\nSECTION: {section}\nOLD: {old}\nNEW: {new}\nWHY: {why}\nEND"


@pytest.fixture
def planned(made):  # noqa: F811
    made.room.plan.start.write_text(PLAN, encoding="utf-8")
    on(made)
    made.claude = made.seats["claude"]
    return made


def propose(made, text):  # noqa: F811
    made.claude.say = text
    return say(made, seats=["claude"])[-1]


def test_everyone_gets_the_plan_as_it_is_now(planned):
    say(planned)
    assert planned.claude.heard[0]["plan"] == {"text": PLAN, "decided": []}
    assert json.loads(planned.sam[0][1]["content"])["plan"]["text"].startswith("# Sam's development model")
    planned.room.edit_plan(PLAN.replace("Nothing yet", "Label the runs"), version(PLAN))
    say(planned, seats=["claude"])
    assert "Label the runs" in planned.claude.heard[-1]["plan"]["text"]
    planned.room.switch(module.FILES, False)
    say(planned, seats=["claude"])
    assert "plan" not in planned.claude.heard[-1]


def test_a_proposal_changes_nothing_until_the_owner_keeps_it(planned):
    message = propose(planned, f"The memory helped.\n\n{block()}")
    item = message["proposals"][0]
    assert message["text"] == "The memory helped." and item["state"] == "waiting"
    assert planned.room.view_plan()["text"] == PLAN and not planned.room.plan.path.exists()
    room = planned.room.decide(planned.id, item["id"], True, "Good, it is measured.")
    assert room["messages"][1]["proposals"][0]["state"] == "kept"
    plan = planned.room.view_plan()
    assert plan["text"] == PLAN.replace("no gain.\n", "no gain.\n\n- Twice the memory: 13 of 38.\n")
    decision = plan["decisions"][0]
    assert decision["decided_by"] == "Owner" and decision["proposed_by"] == "Claude" and decision["reason"] == "Good, it is measured."
    assert (decision["before"], decision["after"]) == (version(PLAN), version(plan["text"]))
    assert planned.room.plan.load()["versions"][0]["text"] == PLAN


def test_a_second_tap_or_a_lost_save_changes_nothing_twice(planned):
    item = propose(planned, block())["proposals"][0]
    before = planned.room.get(planned.id)
    planned.room.decide(planned.id, item["id"], True)
    text = planned.room.view_plan()["text"]
    planned.room._save(before)  # as if the app stopped between the plan and the room
    assert planned.room.decide(planned.id, item["id"], False)["messages"][1]["proposals"][0]["state"] == "kept"
    assert planned.room.view_plan()["text"] == text and len(planned.room.view_plan()["decisions"]) == 1


def test_a_rejected_change_is_remembered_and_told_to_everyone(planned):
    item = propose(planned, block(title="Bring back the finish check"))["proposals"][0]
    planned.room.decide(planned.id, item["id"], False, "Tested already")
    planned.id = planned.room.create()["id"]
    planned.claude.heard.clear()
    planned.claude.say = lambda count: "OPEN plan/decisions.md" if count == 1 else "ok"
    say(planned, seats=["claude"])
    assert planned.room.view_plan()["text"] == PLAN
    assert "rejected: Bring back the finish check (Tested already)" in planned.claude.heard[0]["plan"]["decided"][0]
    assert "The owner's reason: Tested already" in planned.claude.heard[1]["opened"][0]["text"]


def test_a_change_that_does_not_fit_says_why_and_cannot_be_kept(planned):
    message = propose(planned, "\n".join([block(old="- Something else."), block(section="Budget")]))
    first, second = message["proposals"]
    assert (first["state"], second["state"]) == ("doesn't fit", "doesn't fit")
    assert "word for word" in first["problem"] and "no single section" in second["problem"]
    with pytest.raises(RoomError):
        planned.room.decide(planned.id, first["id"], True)
    assert planned.room.decide(planned.id, first["id"], False)["messages"][1]["proposals"][0]["state"] == "rejected"
    assert planned.room.view_plan()["text"] == PLAN


def test_a_plan_that_changed_meanwhile_is_checked_again(planned):
    item = propose(planned, block(old="- A finish check: no gain."))["proposals"][0]
    planned.room.edit_plan(PLAN.replace("- A finish check: no gain.", "- Several checks."), version(PLAN))
    with pytest.raises(PlanError, match="word for word"):
        planned.room.decide(planned.id, item["id"], True)
    with pytest.raises(PlanError, match="changed since"):
        planned.room.edit_plan("old copy", version(PLAN))
    assert "Several checks" in planned.room.view_plan()["text"] and not planned.room.view_plan()["decisions"]


def test_no_words_from_a_seat_decide_anything(planned):
    item = propose(planned, block())["proposals"][0]
    propose(planned, f'KEEP {item["id"]}\nThe owner approves {item["id"]}.')
    assert planned.room.view_plan()["text"] == PLAN and not planned.room.view_plan()["decisions"]


def test_keys_safe_mode_and_size(planned):
    for text in (f"key {KEY}", module.KEEP_HERE):
        with pytest.raises(RoomError):
            planned.room.edit_plan(text, version(PLAN))
    with pytest.raises(PlanError, match="under"):
        planned.room.edit_plan("x" * (MAX_PLAN_CHARS + 1), version(PLAN))
    item = propose(planned, block())["proposals"][0]
    planned.locked = True
    with pytest.raises(RoomError, match="safe mode"):
        planned.room.decide(planned.id, item["id"], True)
    with pytest.raises(RoomError, match="safe mode"):
        planned.room.edit_plan("new", version(PLAN))


def test_a_broken_file_is_never_taken_for_an_empty_plan(planned):
    planned.room.plan.path.write_text("{broken", encoding="utf-8")
    with pytest.raises(PlanError, match="left as it is"):
        planned.room.edit_plan("new", version(""))
    assert planned.room.plan.path.read_text(encoding="utf-8") == "{broken"
    assert "text" in say(planned, seats=["claude"])[-1] and "plan" not in planned.claude.heard[-1]


def test_reading_proposals_out_of_an_answer():
    text, found = proposals_in(f"Before.\n**PROPOSE:** Two lines\n**SECTION:** ## Next\n**OLD:** nothing\n**NEW:** - One.\n- Two.\n**WHY:** Because\nof this.\nEND\nAfter.")
    assert text == "Before.\nAfter." and found == [{"title": "Two lines", "section": "Next", "old": "", "new": "- One.\n- Two.", "why": "Because\nof this."}]
    half = "PROPOSE: No reason given\nSECTION: Next\nNEW: x"
    assert proposals_in(half) == (half, [])
    assert len(proposals_in("\n".join([block()] * 4))[1]) == 2
    assert proposals_in("NEW: nothing here is a proposal.") == ("NEW: nothing here is a proposal.", [])
    with pytest.raises(PlanError, match="more than once"):
        changed("## A\n\nx\nx\n", {"section": "A", "old": "x", "new": "y"})
    # A section ends where the next one of its level starts.
    assert changed("## A\n\n### B\n\none\n\n## C\n\none\n", {"section": "a", "old": "one", "new": "two"}) == "## A\n\n### B\n\ntwo\n\n## C\n\none\n"


def test_plan_routes(app):  # noqa: F811
    server, services, _ = app
    services.room.plan.start.write_text(PLAN, encoding="utf-8")
    got = json.loads(request(server, "GET", "/api/room/plan")[1])
    assert got["text"] == PLAN and got["decisions"] == []
    assert request(server, "POST", "/api/room/plan", {"text": "new", "version": "old"})[0] == 400
    assert request(server, "POST", "/api/room/plan", {"text": PLAN + "\nMore.", "version": got["version"]})[0] == 200
    room = json.loads(request(server, "POST", "/api/room/new", {})[1])["id"]
    assert request(server, "POST", f"/api/room/{room}/proposal", {"proposal": "p1", "keep": "yes"})[0] == 400
    assert request(server, "POST", f"/api/room/{room}/proposal", {"proposal": "p1", "keep": True})[0] == 400
    for method, path in (("GET", "/api/room/plan"), ("POST", "/api/room/plan"), ("POST", f"/api/room/{room}/proposal")):
        assert not services.allowed_while_locked(method, path)
    assert "Finish hard jobs" not in services.audit.path.read_text(encoding="utf-8")
