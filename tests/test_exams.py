"""Exams, hands-on tests, reviews and certificates at the end of a course."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

import pytest

from axiom_ai_engine.courses import CourseError, parse_course
from axiom_ai_engine.exams import ExamDesk
from axiom_ai_engine.practice_lab import FINDS, code_for
from test_courses import Learner
from test_server import app, request  # noqa: F401  (fixture)

QUESTIONS = [{"type": "check", "topic": f"Topic {number % 3}", "q": f"What is {number} plus one?", "options": [f"It is {number + extra}" for extra in range(1, 5)], "answer": 0, "why": f"Why {number}."} for number in range(9)]
COURSE = {
    "schema": "sam-course/1", "id": "security-1", "title": "security level one", "names": ["security one"], "lead": "Robin",
    "certificate": {"name": "Axiom Security Tester", "level": "Level 1", "prefix": "AST1", "shows": ["passed an exam & a test"]},
    "lessons": [
        {"id": "1", "title": "Permission", "steps": [{"type": "say", "text": "Ask first."}]},
        {"id": "2", "title": "Exam", "exam": {"draw": 6, "pass": 80, "minutes": 30, "wait_hours": 24}, "steps": QUESTIONS},
        {"id": "3", "title": "Hands-on test", "practical": {"level": 1, "needed": 3, "hours": 48, "pass": 75, "live": True},
         "steps": [{"type": "write", "q": "What did you find?", "points": ["Names the weakness", "Says where it is"]}, {"type": "write", "q": "How is it fixed?", "points": ["Gives a fix", "Says how to check it"]}]}],
}
SECOND = {**COURSE, "id": "security-2", "title": "security level two", "names": ["security two"], "needs": "security-1", "certificate": {**COURSE["certificate"], "prefix": "AST2"}}


def put(home, *courses):
    for course in courses:
        (home / "courses" / f"{course['id']}.json").write_text(json.dumps(course), encoding="utf-8")


@pytest.fixture
def desk(home):
    desk = ExamDesk(home)
    put(home, COURSE, SECOND)
    return desk


def answer(learner, right=True):
    """Answers the question on screen."""
    number = int(re.search(r"What is (\d) plus one", learner.reply.text)[1])
    letter = re.search(rf"([A-D])\. It is {number + 1}\b", learner.reply.text)[1]
    return learner.say(letter if right else ("A" if letter != "A" else "B"))


def to_exam(desk, name="Dana"):
    learner = Learner(desk)
    learner.say(f"start security one with {name}")
    learner.say("next")
    learner.say("next")
    return learner


def to_report(desk):
    learner = to_exam(desk)
    learner.say("begin")
    for _ in range(6):
        answer(learner)
    learner.say("next")
    learner.say("begin")
    number = re.search(r"Test number (\w{8})", learner.reply.text)[1]
    for find in list(FINDS[1])[:3]:
        learner.say(f"I found {code_for(number, find)}")
    learner.say("write up")
    learner.say("The receipt number isn't checked.")
    learner.say("Check who owns the receipt first.")
    learner.say("send it in")
    return learner


ALL = ["0.0", "0.1", "1.0", "1.1"]


def shift(desk, hours, course="security-1", lesson="2"):
    """Makes the last try look as if it began that much earlier."""
    learner = desk.learners()[0]
    attempt = learner["courses"][course]["tests"][lesson][-1]
    for key in ("due", "again"):
        if key in attempt:
            attempt[key] = (datetime.fromisoformat(attempt[key]) - timedelta(hours=hours)).isoformat()
    desk._save(learner)


def test_an_exam_is_drawn_marked_and_passed(desk):
    learner = to_exam(desk)
    assert "6 questions, 30 minutes, and you need 80%" in learner.reply.text and learner.reply.choices == ["Begin", "Stop for today"]
    said = learner.say("begin")
    assert "**Question 1 of 6**" in said and "Why" not in said
    asked = [re.search(r"What is \d", said)[0]]
    for _ in range(5):
        said = answer(learner)
        assert "Why" not in said and "right" not in said.lower()
        asked.append(re.search(r"What is \d", said)[0])
    assert len(set(asked)) == 6
    said = answer(learner)
    assert "6 of 6, which is 100%" in said and "Next is Lesson 3" in said
    kept = desk.learners()[0]["courses"]["security-1"]["tests"]["2"][0]
    assert len({int(key, 16) for key in kept["asked"]}) == 6 and kept["passed"] is True


def test_every_topic_is_drawn_from_and_a_retake_starts_with_new_questions(desk):
    learner = to_exam(desk)
    learner.say("begin")
    for _ in range(6):
        answer(learner, right=False)
    assert "0 of 6" in learner.reply.text and "isn't a pass yet" in learner.reply.text and "Topic 0; Topic 1; Topic 2" in learner.reply.text and "in 24 hours" in learner.reply.text
    assert "try again in 24 hours" in learner.say("begin") or "try again in" in learner.reply.text
    assert "Ask first." in learner.say("go to lesson 1")
    learner.say("next")
    shift(desk, 25)
    learner.say("next")
    assert "**Question 1 of 6**" in learner.say("begin")
    tries = desk.learners()[0]["courses"]["security-1"]["tests"]["2"]
    assert set(item for item in tries[1]["asked"]) >= {step["key"] for step in desk.course("security-1")["lessons"][1]["steps"]} - set(tries[0]["asked"])


def test_nothing_helps_or_escapes_while_an_exam_is_open(desk):
    learner = to_exam(desk)
    learner.say("begin")
    for text in ("what does that mean?", "tell me the answer", "go to lesson 1", "back", "lessons", "how am i doing"):
        said = learner.say(text)
        assert learner.reply.ask is None and "**Question 1 of 6**" in said and "Ask first" not in said
    assert "can't help" in learner.say("what is a port?")
    assert "clock keeps running" in learner.say("stop")
    again = Learner(desk)
    assert "**Question 1 of 6**" in again.say("continue security one with Dana")
    assert "**Question 2 of 6**" in again.say("skip")


def test_time_runs_out(desk):
    learner = to_exam(desk)
    learner.say("begin")
    answer(learner)
    shift(desk, 1)
    assert "time is up. You got 1 of 6" in learner.say("A")
    assert desk.learners()[0]["courses"]["security-1"]["tests"]["2"][0]["passed"] is False


def test_an_exam_waits_for_the_lessons_and_the_certificate_before_it(desk):
    learner = Learner(desk)
    learner.say("start security one with Dana")
    assert "Finish Lesson 1 first." in learner.say("go to lesson 2")
    assert "Finish Lesson 1 first." in learner.say("begin")
    other = Learner(desk)
    other.say("start security two with Dana")
    other.say("next")
    assert "need the certificate for security level one first" in other.say("next") and "Question" not in other.say("begin")


def test_codes_from_another_test_do_not_count(desk):
    learner = to_exam(desk)
    learner.say("begin")
    for _ in range(6):
        answer(learner)
    learner.say("next")
    said = learner.say("begin")
    number = re.search(r"--level 1 --test (\w{8})", said)[1]
    assert "doesn't belong to this test" in learner.say(code_for("ABCDEFGH", "receipts"))
    assert "doesn't belong" in learner.say(code_for(number, "token"))  # a level 3 find
    assert "that's one" in learner.say(code_for(number, "receipts").lower())
    assert "already gave me" in learner.say(code_for(number, "receipts"))
    assert "can't help" in learner.say("write up my report for me please") and "can't help" in learner.say("how do I find the next one?")
    assert learner.reply.ask is None
    learner.say("next")
    assert "writing" not in desk.learners()[0]["courses"]["security-1"]["tests"]["3"][0]


def test_a_report_is_changed_sent_and_shown_to_the_reviewer(desk):
    learner = to_report(desk)
    assert "Your report is in" in learner.reply.text
    row = desk.summary()["learners"][0]
    test = row["lessons"][-1]["test"]
    assert test["state"] == "report waiting to be read" and len(test["review"]["found"]) == 3
    assert test["review"]["parts"][1]["answer"] == "Check who owns the receipt first." and "Gives a fix" in test["review"]["parts"][1]["points"]
    assert "Gives a fix" not in learner.say("next") and "Your report is in" in learner.reply.text


def test_only_someone_else_can_pass_a_report(desk):
    to_report(desk)
    for name in ("Dana", "dana reyes", "", "42"):
        with pytest.raises(CourseError):
            desk.review("dana", "security-1", "3", name, ALL, True)
    with pytest.raises(CourseError):
        desk.sign_off("dana", "security-1", "3")
    assert desk.review("dana", "security-1", "3", "Robin", ALL, True)["passed"]
    with pytest.raises(CourseError, match="no report"):
        desk.review("dana", "security-1", "3", "Robin", ALL, True)


@pytest.mark.parametrize("met,live", [(["0.0", "0.1"], True), (ALL, False), (["0.0", "0.0", "9.9", "0.1"], True)])
def test_a_weak_report_goes_back_and_can_be_put_right(desk, met, live):
    learner = to_report(desk)
    assert not desk.review("dana", "security-1", "3", "Robin", met, live, "Say how to check the fix.")["passed"]
    assert "Robin sent your report back: Say how to check the fix." in learner.say("next")
    assert "change 2" in learner.reply.text
    assert "You wrote: Check who owns" in learner.say("change 2")
    assert "ask for another customer's receipt again" in learner.say("Check the owner, then ask for another customer's receipt again.")
    learner.say("send it in")
    assert desk.review("dana", "security-1", "3", "Robin", ALL, True)["passed"]


def finish(desk):
    learner = to_report(desk)
    desk.review("dana", "security-1", "3", "Robin", ALL, True)
    return learner


def test_a_certificate_needs_everything_and_another_signer(desk):
    to_report(desk)
    with pytest.raises(CourseError, match="hasn't done everything"):
        desk.certify("dana", "security-1", "Dana Reyes", "Robin Lee")
    desk.review("dana", "security-1", "3", "Robin", ALL, True)
    for holder, signer in (("Dana", "Robin"), ("Kim Reyes", "Robin"), ("Dana Reyes", "Dana Reyes"), ("Dana Reyes", "")):
        with pytest.raises(CourseError):
            desk.certify("dana", "security-1", holder, signer)
    assert desk.summary()["learners"][0]["ready"]
    facts = desk.certify("dana", "security-1", "Dana Reyes", "Robin Lee")
    assert re.fullmatch(r"AST1-20\d\d-[2-9A-Z]{6}", facts["number"]) and facts["results"][0].startswith("Exam: 6 of 6 right") and "Robin" in facts["results"][1]
    row = desk.summary()["learners"][0]
    assert row["certificate"] == facts["number"] and not row["ready"]
    with pytest.raises(CourseError, match="already has it"):
        desk.certify("dana", "security-1", "Dana Reyes", "Robin Lee")
    page = desk.certificate_file(facts["number"]).read_text(encoding="utf-8")
    assert "Dana Reyes" in page and "passed an exam &amp; a test" in page and "not accredited" in page and "<script" not in page


def test_a_changed_certificate_is_not_trusted_and_the_next_level_opens_only_with_a_real_one(desk, home):
    finish(desk)
    facts = desk.certify("dana", "security-1", "Dana Reyes", "Robin Lee")
    path = home / "courses" / "certificates" / f"{facts['number']}.json"
    other = Learner(desk)
    other.say("start security two with Dana")
    other.say("next")
    assert "Say begin" in other.say("next")
    path.write_text(path.read_text(encoding="utf-8").replace("Dana Reyes", "Dana Royce"), encoding="utf-8")
    with pytest.raises(CourseError, match="changed since"):
        desk.certificate(facts["number"])
    with pytest.raises(CourseError):
        desk.certificate_file(facts["number"])
    assert "need the certificate" in other.say("begin")
    for number in ("../people", "AST1-2026-ZZZZZZ", ""):
        with pytest.raises(CourseError, match="no certificate"):
            desk.certificate(number)


def test_someone_on_their_own_device_is_tested_and_reviewed_too(desk, home):
    desk.members = lambda: [{"id": "p1", "name": "Dana", "role": "member"}]
    desk.share("security-1", True)
    own = desk.for_person({"id": "p1", "name": "Dana"})
    to_report(own)
    row = desk.summary()["learners"][0]
    assert row["signs_in"] and row["lessons"][-1]["test"]["review"]
    desk.review("p1", "security-1", "3", "Robin", ALL, True)
    facts = desk.certify("p1", "security-1", "Dana Reyes", "Robin Lee")
    assert own._holds(own.learners()[0], "security-1") and facts["learner"] == "p1"


@pytest.mark.parametrize("change,problem", [
    (lambda course: course["lessons"][1]["exam"].update(draw=10), "draw must be"),
    (lambda course: course["lessons"][1]["exam"].update(minutes=True), "minutes must be"),
    (lambda course: course["lessons"][1]["steps"].append({"type": "say", "text": "x"}), "every step of an exam"),
    (lambda course: course["lessons"][2]["practical"].update(level=4), "level must be"),
    (lambda course: course["lessons"][2]["practical"].update(needed=5), "needed must be"),
    (lambda course: course["lessons"][2].update(exam={"draw": 1, "minutes": 5}), "an exam or a practical"),
    (lambda course: course["certificate"].update(prefix="a b"), "prefix"),
    (lambda course: course["certificate"].update(shows=[]), "what its holder did"),
    (lambda course: course.update(needs="security-1"), "another course"),
    (lambda course: course.update(lessons=course["lessons"][:1]), "needs an exam or a practical")])
def test_a_mistake_in_a_test_is_explained(change, problem):
    course = json.loads(json.dumps(COURSE))
    change(course)
    with pytest.raises(CourseError, match=problem):
        parse_course(course)


def test_the_page_can_review_and_certify(app, monkeypatch):  # noqa: F811
    server, services = app[0], app[1]
    home, desk = services.courses.home, services.courses
    put(home, COURSE)
    to_report(desk)
    opened = []
    monkeypatch.setattr("axiom_ai_engine.server.webbrowser.open", lambda url: opened.append(url) or True)
    who = {"learner": "dana", "course": "security-1"}
    assert request(server, "POST", "/api/courses/review", {**who, "lesson": "3", "reviewer": "Dana", "met": ALL, "live": True})[0] == 400
    assert request(server, "POST", "/api/courses/review", {**who, "lesson": "3", "reviewer": "Robin", "met": ALL, "live": True}, token=False)[0] == 403
    status, data, _ = request(server, "POST", "/api/courses/review", {**who, "lesson": "3", "reviewer": "Robin", "met": ALL, "live": True})
    assert status == 200 and json.loads(data)["passed"]
    status, data, _ = request(server, "POST", "/api/courses/certificate", {**who, "name": "Dana Reyes", "signer": "Robin Lee"})
    number = json.loads(data)["number"]
    assert status == 200 and json.loads(request(server, "GET", f"/api/courses/certificates/{number}")[1])["holder"] == "Dana Reyes"
    assert request(server, "POST", f"/api/courses/certificates/{number}/open", {})[0] == 200 and opened[0].endswith(f"{number}.html")
    assert request(server, "GET", "/api/courses/certificates/AST1-2026-ZZZZZZ")[0] == 404
