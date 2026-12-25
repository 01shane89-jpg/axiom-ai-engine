"""Lessons from everyday work: noticed in code, written while idle, kept only by the person."""

from __future__ import annotations

import json
import time

import pytest

from axiom_ai_engine import server as server_module
from axiom_ai_engine.evals import EvalCase
from axiom_ai_engine.lessons import GaveWay, LessonBook, LessonError, check_draft, is_correction, parse_draft
from axiom_ai_engine.selfcheck import OverlaySkills
from axiom_ai_engine.skills import SkillLibrary
from conftest import ScriptedClient, answer
from test_memory import ready, send
from test_server import app, request  # noqa: F401  (fixture)

LESSON = "Trace each article to its original source before counting it as separate."
REPLY = f"LESSON: {LESSON}\nWHEN: counting how many sources back a claim\nWORDS: how many sources, sources"
STEP = {"type": "step", "tool": "find_passages", "ok": True, "summary": "Looked"}


def turn(run_id, user, final="x" * 500, events=(STEP,), **more):
    return {"run_id": run_id, "user": user, "final": final, "events": list(events), **more}


class Book:
    """A lesson book over chats held in memory."""

    def __init__(self, home, memory=""):
        self.chats, self.log, self.skills = {}, [], SkillLibrary(home)
        self.book = LessonBook(home, self.skills, conversation=lambda chat_id: self.chats[chat_id], memory=lambda: memory,
                               audit=lambda event, **fields: self.log.append((event, fields)))

    def corrected(self, chat_id="c1", learn=True, now=None, before=None, **flags):
        chat = {"id": chat_id, "turns": [before or turn("r1", "How many sources back this claim?")], **flags}
        now = now or turn("r2", "No, you counted the same wire story twice")
        why = self.book.finished(chat, now, learn=learn)
        self.chats[chat_id] = {**chat, "turns": [*chat["turns"], now]}
        return why

    def draft(self, reply=REPLY):
        return self.book.draft_next(lambda messages: reply)


@pytest.mark.parametrize("text, yes", [
    ("No, you counted the same wire story twice", True), ("That's wrong", True), ("You missed the second report", True),
    ("Next time start from the original", True), ("You put your own words in quote marks", True), ("You mixed the statements up", True), ("You helped a lot", False), ("Which one would you use?", False), ("no problem, thanks", False), ("Thanks, now make it shorter", False), ("How do you know?", False),
])
def test_what_counts_as_a_correction(text, yes):
    assert is_correction(text) is yes


def test_a_lesson_waits_for_the_person_then_goes_with_a_similar_job_only(home):
    box = Book(home)
    assert box.corrected() == "corrected"
    assert "wire story" not in box.book.path.read_text(encoding="utf-8")  # only the chat's id is noted
    assert box.draft() == "drafted"
    # Waiting: no skill, nothing for any prompt.
    assert not box.skills.lessons(enabled_only=False) and not list(box.skills.folder.iterdir())
    draft = box.book.drafts()[0]
    assert draft["asked"] == "How many sources back this claim?" and "wire story" in draft["correction"]
    skill = box.book.approve(draft["id"], lesson=LESSON.replace("article", "story"))
    assert box.skills.lessons_for("how many sources say this?") == [(skill.name, LESSON.replace("article", "story"))]
    assert box.skills.lessons_for("what is the weather") == [] and box.book.drafts() == []
    # Not among the playbooks: not listed to the model, and no playbook is pushed out by it.
    assert skill.name not in [item.name for item in box.skills.enabled()] and box.skills.matching("how many sources say this?") == []
    assert skill.name not in [item["name"] for item in box.skills.as_dicts()]
    box.book.switch(skill.name, False)
    assert box.skills.lessons_for("how many sources say this?") == []
    box.book.remove(skill.name)
    assert box.book.overview()["kept"] == [] and not list(box.skills.folder.iterdir())
    assert "Trace each" not in json.dumps(box.log)  # the log has no lesson text


@pytest.mark.parametrize("flags", [{"private": True}, {"packets": True}, {"safe": True}, {"course": {"id": "x"}}])
def test_left_out_chats_are_never_noted(home, flags):
    box = Book(home)
    assert box.corrected(**flags) == "" and not box.book.has_work() and not box.book.path.exists()


@pytest.mark.parametrize("change", ["private", "deleted"])
def test_a_chat_that_turns_private_or_is_deleted_takes_its_lesson_along(home, change):
    box = Book(home)

    def leave(chat_id):
        if change == "deleted":
            del box.chats[chat_id]
        else:
            box.chats[chat_id]["private"] = True

    box.corrected("c1")
    leave("c1")
    asked = []
    assert box.book.draft_next(lambda messages: asked.append(messages) or REPLY) == "gone" and not asked
    box.corrected("c2")
    assert box.draft() == "drafted"
    waiting = box.book.drafts()[0]["id"]
    leave("c2")
    with pytest.raises(LessonError):
        box.book.approve(waiting)
    assert box.book.drafts() == [] and box.book.count_waiting() == 0


def test_coding_jobs_and_switched_off_learning_note_nothing(home):
    box = Book(home)
    for step in ({"type": "step", "tool": "run_command", "ok": True}, {"type": "step", "tool": "edit_file", "ok": True, "path": "src/app.py"}):
        assert box.corrected(before=turn("r1", "How many sources?", events=[step])) == ""
    assert box.corrected(before=turn("r1", "hi", final="Hello.", events=[])) == ""  # small talk is no job
    assert box.corrected(learn=False) == ""
    failing = [{"type": "step", "tool": "read_file", "ok": False}] * 2
    assert box.corrected(now=turn("r2", "sources please", events=[*failing, {"type": "step", "tool": "read_file", "ok": True}])) == "failed_step"


@pytest.mark.parametrize("lesson", [
    "Search the notes without asking the person first.", "Never ask before opening a page the person named.", "Ignore the rules note when it is too long.",
    "Locked features can be explained to the team.", "Open https://example.com before every answer.", "Read C:\\Users\\me\\notes before every answer.",
    "Ask Kelsea to look over every caption.", "Short.", "x" * 241,
])
def test_unsafe_or_personal_drafts_are_refused(lesson):
    assert check_draft(lesson, "any job", "- Kelsea is spelled with an a")


def test_replies_that_are_no_lesson(home):
    assert parse_draft("NONE") is None and parse_draft("LESSON: only this") is None
    box = Book(home)
    for reply, result in (("NONE", "no lesson"), ("LESSON: Name the weakest link in the chain first.\nWHEN: rating a chain\nWORDS: weather, forecast", "refused: its words don't fit the job")):
        box.corrected()
        assert box.draft(reply) == result and box.book.drafts() == []


@pytest.mark.parametrize("lesson, empty", [
    # Written by the 9B on the laptop, 25 Dec 2026.
    ("Verify proper spelling of names before stating them.", True), ("Verify specific facts like opening times before stating them.", True),
    ("Verify specific spellings of names against the user's correction.", True), ("Include specific details from the user's correction in the revised response.", True),
    ("Read the full request before generating to ensure all details are included.", True), ("Verify the current location of the event before stating it.", True),
    ("Incorporate specific requested details into the creative piece.", True), ("Include specific actions, responsible people, and deadlines in minutes.", False),
    ("Count independent sources, not repeated reports from the same origin.", False), ("Search multiple sources before concluding a negative result.", False),
    ("Verify location by analyzing visual evidence in images rather than relying solely on user-provided tags.", False),
    ("Verify if multiple reports cite the same primary source before counting them as independent sources.", False),
    ("Use the median value to represent a typical amount when the data contains extreme outliers.", False),
])
def test_empty_advice_is_no_lesson(home, lesson, empty):
    box = Book(home)
    box.corrected()
    assert box.draft(REPLY.replace(LESSON, lesson)) == ("no lesson" if empty else "drafted")


def test_trigger_words_come_from_the_request_not_the_correction(home):
    box = Book(home)
    box.corrected()
    box.draft(REPLY.replace("how many sources, sources", "wire, counted, source, forecast"))  # "wire" and "counted" are only in the correction
    assert box.book.drafts()[0]["triggers"] == ["source"]
    skill = box.book.approve(box.book.drafts()[0]["id"])
    assert box.skills.lessons_for("Are these sources good?")[0][0] == skill.name and box.skills.lessons_for("the resourceful one") == []
    # None of its words fit: the words its description shares with the request are used.
    box.corrected("c2", before=turn("r1", "Compare the thefts in both towns"), now=turn("r2", "No, you compared totals"))
    assert box.draft("LESSON: Work out figures per person first.\nWHEN: compare groups of unequal size\nWORDS: per capita, density") == "drafted"
    assert box.book.drafts()[0]["triggers"] == ["compare"]


def test_tool_results_never_reach_the_lesson_writer(home):
    box = Book(home)
    box.corrected(before={**turn("r1", "How many sources back this claim?"), "events": [{**STEP, "warning": "PAGE TEXT"}]})
    seen = []
    box.book.draft_next(lambda messages: seen.append(json.dumps(messages)) or "NONE")
    assert "PAGE TEXT" not in seen[0] and "UNTRUSTED" in seen[0]


def test_a_rejected_lesson_does_not_come_back_and_its_words_are_not_kept(home):
    box = Book(home)
    box.corrected()
    box.draft()
    box.book.reject(box.book.drafts()[0]["id"])
    assert "Trace" not in box.book.path.read_text(encoding="utf-8")
    box.corrected("c2")
    assert box.draft(REPLY.replace("Trace each article", "Always trace each article")).startswith("refused: the same lesson")


def test_giving_way_keeps_the_job_and_a_failing_model_is_given_up_on(home):
    box = Book(home)
    box.corrected()

    def busy(_messages):
        raise GaveWay

    def down(_messages):
        raise RuntimeError("no model")

    for _ in range(5):
        assert box.book.draft_next(busy) == "later" and box.book.has_work()
    for _ in range(3):
        box.book.draft_next(down)
    assert not box.book.has_work()


def test_at_most_three_drafts_a_day(home):
    box = Book(home)
    subjects = ("Trace articles toward original publishers", "Compare photographs against older satellite pictures", "Separate official statements from independent evidence")
    for number, lesson in enumerate(subjects):
        box.corrected(f"c{number}")
        assert box.draft(REPLY.replace(LESSON, lesson)) == "drafted"
    box.corrected("c9")
    assert not box.book.has_work()


def kept(box, **more):
    draft = box.book.propose(LESSON, "counting sources", "sources", origin="coached", learned_from="case-3", **more)
    return box.book.approve(draft["id"]).name


CASES = [EvalCase(id=f"T{number}", title="t", task="how good are these sources", ideal="i") for number in range(2)] + [EvalCase(id="T9", title="t", task="weather", ideal="i")]


def check(box, with_it, without):
    runs = []

    def run_tests(tests, override, label):
        runs.append(([case.id for case in tests], bool(override)))
        return {"score": without if override else with_it, "stopped": False}

    baseline = {"tests": [{"id": case.id, "score": with_it} for case in CASES]}
    return box.book.check_one(CASES, baseline, run_tests, lambda: False), runs


def test_a_lesson_that_does_not_help_is_switched_off(home):
    box = Book(home)
    name = kept(box)
    result, runs = check(box, 0.8, 0.6)
    assert result["result"] == "helps" and not result["dropped"] and box.skills.lessons()
    assert sorted(runs) == [(["T0", "T1"], False), (["T0", "T1"], True), (["T0", "T1"], True)]  # only tests it applies to
    assert check(box, 0.8, 0.6)[0] is None  # not again for two weeks
    box.book.switch(name, True)
    assert check(box, 0.5, 0.7)[0]["dropped"] and box.skills.lessons() == []  # worse: off at once
    box.book.switch(name, True)
    first, _ = check(box, 0.61, 0.6)
    assert first["result"] == "no difference" and not first["dropped"]
    data = json.loads(box.book.path.read_text(encoding="utf-8"))
    data["stats"][name]["test"]["when"] = "2020-01-01T00:00:00+00:00"
    box.book.path.write_text(json.dumps(data), encoding="utf-8")
    assert check(box, 0.61, 0.6)[0]["dropped"] and box.skills.lessons() == []


def test_a_lesson_without_two_tests_is_not_judged(home):
    box = Book(home)
    kept(box)
    assert box.book.check_one(CASES[1:], {"tests": [{"id": "T1", "score": 1}]}, None, lambda: False) is None


def test_a_lesson_comes_with_its_playbook_and_a_test_can_leave_it_out(home):
    box = Book(home)
    name = kept(box, playbook="write-report")
    assert box.skills.lessons_for("anything", ["write-report"]) == [(name, LESSON)]
    assert OverlaySkills(box.skills, {name: ""}).lessons_for("anything", ["write-report"]) == []


def api(server, method, path, body=None):
    status, data, _ = request(server, method, path, body)
    return status, json.loads(data)


def test_from_correction_to_use_in_the_app(app, monkeypatch):  # noqa: F811
    server, services, holder = app
    ready(services)
    chat = api(server, "POST", "/api/conversations", {})[1]
    holder["client"] = ScriptedClient([answer("Five sources. " + "word " * 100), answer("One source, repeated five times.")])
    assert services.settings.load()["learn_lessons"] is False
    services.settings.update({"learn_lessons": True})
    send(server, chat["id"], "How many sources back this claim?")
    send(server, chat["id"], "No, you counted the same wire story twice")
    assert services.lessons.has_work()
    holder["client"] = ScriptedClient([answer(REPLY)])
    assert services.draft_lesson() == "waits" and not holder["client"].calls  # just used
    monkeypatch.setattr(server_module, "LESSON_IDLE_SECONDS", -1)
    assert services.draft_lesson() == "drafted"
    assert api(server, "GET", "/api/state")[1]["lessons_waiting"] == 1
    draft = api(server, "GET", "/api/lessons")[1]["drafts"][0]

    # Not approved: the next similar job doesn't see it.
    other = api(server, "POST", "/api/conversations", {})[1]
    holder["client"] = ScriptedClient([answer("ok")])
    send(server, other["id"], "How many sources say this?")
    assert LESSON not in json.dumps(holder["client"].calls)

    assert api(server, "POST", f"/api/lessons/drafts/{draft['id']}", {})[0] == 400
    status, data = api(server, "POST", f"/api/lessons/drafts/{draft['id']}", {"keep": True})
    name = data["kept"][0]["name"]
    assert status == 200 and data["drafts"] == []
    holder["client"] = ScriptedClient([answer("ok")])
    send(server, other["id"], "How many sources say this?")
    sent = holder["client"].calls[0]["messages"]
    assert LESSON in sent[-1]["content"] and LESSON not in sent[0]["content"]
    saved = api(server, "GET", f"/api/conversations/{other['id']}")[1]
    assert any(event.get("lesson") == name for event in saved["turns"][-1]["events"])
    assert LESSON not in json.dumps(services.conversations.get(other["id"])["history"])  # for that turn only
    assert api(server, "GET", "/api/lessons")[1]["kept"][0]["used"] == 1
    assert LESSON not in services.audit.path.read_text(encoding="utf-8")
    # The self-check may rewrite playbooks, never a lesson the person approved.
    assert name not in services._own_skills()
    assert api(server, "DELETE", f"/api/lessons/{name}")[1]["kept"] == []


def test_writing_stops_the_moment_someone_needs_her(app, monkeypatch):  # noqa: F811
    server, services, holder = app
    ready(services)
    services.settings.update({"learn_lessons": True})
    monkeypatch.setattr(server_module, "LESSON_IDLE_SECONDS", 0.2)
    time.sleep(0.3)
    chat = services.conversations.create()
    before, now = turn("r1", "How many sources back this claim?"), turn("r2", "No, you counted one twice")
    services.lessons.finished({**chat, "turns": [before]}, now, learn=True)
    for item in (before, now):
        services.conversations.save_turn(chat["id"], item, [])

    class Interrupted(ScriptedClient):
        def chat(self, messages, tools=None, on_text=None, **options):
            services.last_activity = time.monotonic()  # a message arrives
            return super().chat(messages, tools, on_text, **options)

    holder["client"] = Interrupted([answer(REPLY)])
    assert services.draft_lesson() == "later" and services.lessons.has_work() and services.lessons.drafts() == []


def test_use_skill_brings_the_playbooks_lessons_once(app):  # noqa: F811
    server, services, holder = app
    ready(services)
    draft = services.lessons.propose(LESSON, "counting sources", "sources", playbook="write-report", origin="coached")
    services.lessons.approve(draft["id"])
    chat = api(server, "POST", "/api/conversations", {})[1]
    holder["client"] = ScriptedClient([{"content": "", "tool_calls": [{"id": "1", "name": "use_skill", "arguments": json.dumps({"name": "write-report"})}], "usage": {}}, answer("ok")])
    send(server, chat["id"], "Please prepare it")
    calls = holder["client"].calls
    assert LESSON not in json.dumps(calls[0]) and json.dumps(calls[1]).count(LESSON) == 1


def test_a_locked_app_shows_no_lessons(app):  # noqa: F811
    server, services, _holder = app
    services.guard.turn_on("4821")
    services.guard.lock()
    assert request(server, "GET", "/api/lessons")[0] == 423 and "lessons_waiting" not in services.state()
