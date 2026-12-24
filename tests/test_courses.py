"""Courses: Sam leads a learner through written steps; the app keeps the place and marks."""

from __future__ import annotations

import json
import time

import pytest

from axiom_ai_engine.courses import CourseDesk, CourseError, clean_learner, lesson_asked, parse_course, read_choice
from conftest import ScriptedClient, answer
from test_server import app, request  # noqa: F401  (fixture)

COURSE = {
    "schema": "sam-course/1", "id": "welcome", "title": "Welcome week", "names": ["onboarding", "welcome week"], "lead": "Robin", "unit": "Day",
    "lessons": [
        {"id": "1", "title": "What we do", "minutes": 45, "steps": [
            {"type": "say", "title": "The problem", "text": "Forty sites can copy one report.", "picture": {"file": "one.png", "alt": "One report"}},
            {"type": "check", "q": "Five friends heard it from one person. How many sources is that?", "options": ["Five", "One", "None"], "answer": 1, "why": "They all repeat one person."},
            {"type": "write", "q": "Say what we do.", "points": ["We show where a story started."]},
            {"type": "do", "title": "Try it", "text": "Open the app."},
            {"type": "person", "text": "Tell Robin about your story."}]},
        {"id": "2", "title": "Later", "written": False},
        {"id": "3a", "title": "Pick two", "steps": [
            {"type": "check", "q": "Which are primary?", "options": ["A repost", "The original video", "The agency's own notice"], "answer": [1, 2], "why": "Both come from the origin."}]},
    ],
}


@pytest.fixture
def desk(home):
    desk = CourseDesk(home)
    (home / "courses" / "welcome.json").write_text(json.dumps(COURSE), encoding="utf-8")
    return desk


class Learner:
    """Talks to the desk the way a chat does, carrying the session along."""

    def __init__(self, desk):
        self.desk, self.session, self.reply = desk, None, None

    def say(self, text):
        self.reply = self.desk.handle(self.session, text)
        self.session = self.reply.session if self.reply else self.session
        return self.reply.text if self.reply else None


@pytest.mark.parametrize("text", [
    "start onboarding with Dana", "Sam, please run Dana through the onboarding.", "take Dana through the welcome week", "Can you start the onboarding for Dana now?",
    "Hey Sam, I'm Dana, I want to start onboarding", "begin onboarding with dana"])
def test_asking_for_a_course_with_a_name_starts_it(desk, text):
    learner = Learner(desk)
    said = learner.say(text)
    assert said.startswith("Hi Dana.") and "Day 1: What we do, about 45 minutes." in said and "Forty sites can copy one report." in said
    assert learner.reply.picture == {"file": "one.png", "alt": "One report", "course": "welcome"}


@pytest.mark.parametrize("text", [
    "write the onboarding email", "how does the onboarding work", "start on the onboarding email", "open the onboarding folder", "make an onboarding checklist for Dana",
    "give me ideas for onboarding", "what's the progress on the onboarding videos", "start the engine", "onboarding", "do we need onboarding for contractors", ""])
def test_ordinary_requests_are_left_alone(desk, text):
    assert desk.handle(None, text) is None


def test_the_name_is_asked_for_and_a_close_spelling_is_checked(desk):
    learner = Learner(desk)
    assert "Who am I teaching" in learner.say("start onboarding")
    assert "I need a first name" in learner.say("the next one please")
    assert learner.say("My name is Karina.").startswith("Hi Karina.")
    other = Learner(desk)
    assert "I have Karina on my list" in other.say("start onboarding with Karine")
    assert other.say("yes").startswith("Welcome back, Karina.")
    third = Learner(desk)
    third.say("start onboarding with Karine")
    assert third.say("no").startswith("Hi Karine.")
    assert sorted(item["name"] for item in desk.learners()) == ["Karina", "Karine"]


def test_a_whole_course_from_start_to_sign_off(desk):
    learner = Learner(desk)
    learner.say("start onboarding with Dana")
    said = learner.say("next")
    assert "B. One" in said and learner.reply.choices == ["A", "B", "C", "Skip"] and "They all repeat" not in said
    assert "Give me a letter" in learner.say("next")
    assert "need a letter" in learner.say("I don't know")
    assert "Not quite" in learner.say("a") and "B" not in learner.reply.text
    assert "Yes, that's right. They all repeat one person." in learner.say("The answer is bee.") and "In your own words" in learner.reply.text
    assert "Give it a try" in learner.say("next")
    learner.say("We show people where a story began.")
    assert learner.reply.ask and "We show where a story started." in learner.reply.text
    assert "Open the app." in learner.say("next")
    assert "With Robin" in learner.say("done")
    said = learner.say("done")
    assert "end of Day 1" in said and "0 of 1 quick questions right first time" in said
    assert "Day 2 is only an outline" in said and "Next is Day 3a" in said
    assert "Give me every letter" in learner.say("next") and learner.reply.choices == ["Skip"]
    assert "You have part of it" in learner.say("B")
    said = learner.say("b and c")
    assert "everything that's written" in said and "Robin" in said and learner.session is None
    report = desk.handle(None, "How is Dana doing with the onboarding?").text
    assert "Day 1: finished, waiting for your sign-off" in report
    desk.sign_off("dana", "welcome", "1", "good")
    assert "Day 1: signed off" in desk.handle(None, "show me the onboarding progress").text


def test_two_wrong_answers_give_the_answer_and_move_on(desk):
    learner = Learner(desk)
    learner.say("start onboarding with Dana")
    learner.say("next")
    learner.say("A")
    said = learner.say("C")
    assert "The answer is B. They all repeat one person." in said and "In your own words" in said


def test_the_place_is_kept_across_chats_and_course_edits(desk, home):
    learner = Learner(desk)
    learner.say("start onboarding with Dana")
    learner.say("next")
    assert "Your place is saved at Day 1, step 2" in learner.say("stop") and learner.session is None
    edited = json.loads(json.dumps(COURSE))
    edited["lessons"][0]["steps"].insert(0, {"type": "say", "text": "A new opening."})
    (home / "courses" / "welcome.json").write_text(json.dumps(edited), encoding="utf-8")
    again = Learner(CourseDesk(home))
    said = again.say("continue onboarding with Dana")
    assert "Welcome back, Dana. You're on Day 1, step 3." in said and "How many sources" in said


def test_moving_around(desk):
    learner = Learner(desk)
    learner.say("start onboarding with Dana on day 3a")
    assert "Which are primary?" in learner.reply.text
    assert "only an outline" in learner.say("go to day 2") and "Which are primary?" in learner.reply.text
    assert "There is no Day 9" in learner.say("go to day nine")
    assert "The problem" in learner.say("go to day one")
    assert "The problem" in learner.say("back")
    learner.say("next")
    assert "The problem" in learner.say("go back")
    assert "How many sources" in learner.say("next") and "How many sources" in learner.say("say that again")
    assert "step 2 of 5" in learner.say("where am i")
    assert "Day 2: Later (not written yet)" in learner.say("list the lessons")
    learner.say("skip")
    assert "1 skipped" in desk.report(desk.course("welcome"))


def test_a_question_goes_to_the_model_with_only_the_course_and_no_answer(desk):
    learner = Learner(desk)
    learner.say("start onboarding with Dana")
    learner.say("What does copy mean here?")
    system = learner.reply.ask[0]["content"]
    assert "[On screen now: " in system
    assert "Forty sites can copy one report." in system and "good question for Robin" in system
    learner.say("next")
    learner.say("what is a source?")
    sent = json.dumps(learner.reply.ask)
    assert "can't see it, on purpose" in sent and "They all repeat one person" not in sent and "Back to the question: A, B or C?" in learner.reply.text
    kept = desk.learners()[0]["courses"]["welcome"]
    assert [item["q"] for item in kept["questions"]] == ["What does copy mean here?", "what is a source?"] and kept["checks"] == {}


def test_a_long_answer_that_starts_with_what_is_an_answer(desk):
    learner = Learner(desk)
    learner.say("start onboarding with Dana")
    learner.say("next")
    learner.say("b")
    learner.say("What Axiom does is show people where a story started and who repeated it")
    assert desk.learners()[0]["courses"]["welcome"]["written"][0]["answer"].startswith("What Axiom does")


def test_only_a_finished_lesson_can_be_signed_off(desk):
    Learner(desk).say("start onboarding with Dana")
    with pytest.raises(CourseError, match="hasn't finished Day 1"):
        desk.sign_off("dana", "welcome", "1")


@pytest.mark.parametrize("text,wanted", [
    ("b", {1}), ("B.", {1}), ("be", {1}), ("I think it's C", {2}), ("see", {2}), ("the second one", {1}), ("A and C", {0, 2}), ("a, c", {0, 2}), ("2", {1}), ("The original video", {1}),
    ("B) The original video", {1}), ("D", None), ("what does primary mean", None), ("a repost is what", None), ("", None)])
def test_reading_an_answer(text, wanted):
    assert read_choice(text, ["A repost", "The original video", "The agency's own notice"]) == wanted


def test_names_and_lesson_numbers():
    assert clean_learner("I'm dana.") == "Dana" and clean_learner("Ana María") == "Ana María"
    assert not clean_learner("the osint course") and not clean_learner("../../etc") and not clean_learner("")
    assert lesson_asked("go to lesson 7b") == "7b" and lesson_asked("Lesson seven B") == "7b" and lesson_asked("day two") == "2" and lesson_asked("day 2 with Dana") == "2" and lesson_asked("next") == ""


@pytest.mark.parametrize("change,problem", [
    (lambda c: c.update(schema="x"), "schema"), (lambda c: c.update(id="../x"), "course id"),
    (lambda c: c["lessons"][0]["steps"][1].update(answer=3), "position of an option"), (lambda c: c["lessons"][0]["steps"][1].pop("why"), "why"),
    (lambda c: c["lessons"][0]["steps"][2].update(points=[]), "points"), (lambda c: c["lessons"][0]["steps"][0]["picture"].update(file="../a.png"), "picture"),
    (lambda c: c["lessons"][0].update(steps=[]), "no steps"), (lambda c: c["lessons"][2].update(id="1"), "Two lessons")])
def test_a_broken_course_file_says_what_is_wrong(home, change, problem):
    course = json.loads(json.dumps(COURSE))
    change(course)
    with pytest.raises(CourseError, match=problem):
        parse_course(course)
    desk = CourseDesk(home)
    (home / "courses" / "bad.json").write_text(json.dumps(course), encoding="utf-8")
    courses, problems = desk.load()
    assert not courses and "bad.json" in problems[0]


# ---- in the app ------------------------------------------------------------------------
def talk(server, conversation, text, voice=False):
    status, data, _ = request(server, "POST", f"/api/conversations/{conversation}/messages", {"text": text, "voice": voice})
    assert status == 200, data
    run = json.loads(data)["run_id"]
    events, after = [], 0
    until = time.monotonic() + 10
    while time.monotonic() < until:
        result = json.loads(request(server, "GET", f"/api/runs/{run}/events?after={after}&wait=2")[1])
        events += result["events"]
        after = events[-1]["seq"] if events else 0
        if result["done"] and events and events[-1]["type"] == "done":
            break
    return events, next((event["text"] for event in events if event["type"] == "final"), "")


@pytest.fixture
def taught(app, home):  # noqa: F811
    server, services, holder = app
    (home / "courses" / "welcome.json").write_text(json.dumps(COURSE), encoding="utf-8")
    (home / "courses" / "welcome.pictures").mkdir()
    (home / "courses" / "welcome.pictures" / "one.png").write_bytes(b"\x89PNG picture")
    status, data, _ = request(server, "POST", "/api/courses/start", {"course": "welcome", "learner": "Dana"})
    assert status == 200
    return server, services, holder, json.loads(data)


def test_a_course_runs_without_the_model_and_is_saved(taught):
    server, services, _holder, chat = taught
    assert chat["title"] == "Welcome week: Dana"
    events, final = talk(server, chat["id"], "Start")
    assert "Forty sites" in final and {"picture", "choices"} <= {event["type"] for event in events}
    _events, final = talk(server, chat["id"], "what is a source?")
    assert "my chat model isn't running" in final and "saved your question for Robin" in final
    saved = services.conversations.get(chat["id"])
    assert [turn["user"] for turn in saved["turns"]] == ["Start", "what is a source?"] and saved["course"] == {"course": "welcome", "learner": "dana"}
    talk(server, chat["id"], "stop")
    assert services.conversations.get(chat["id"])["course"] is None
    rows = json.loads(request(server, "GET", "/api/courses")[1])["learners"]
    assert rows[0]["name"] == "Dana" and rows[0]["at"] == "Day 1, step 1 of 5"


def test_questions_reach_the_model_without_tools_memory_or_rules(taught, monkeypatch):
    server, services, holder, chat = taught
    services.memory.save("- The owner's private fact")
    monkeypatch.setattr(services, "chat_ready", lambda: True)
    talk(server, chat["id"], "Start")
    holder["client"] = client = ScriptedClient([answer("It means they repeat it.")])
    events, final = talk(server, chat["id"], "What does copy mean?", voice=True)
    assert final == "It means they repeat it.\n\nSay next to go on."
    assert [event["text"] for event in events if event["type"] == "draft"][-1] == final  # so all of it is spoken
    assert client.calls[0]["tools"] == [] and "private fact" not in json.dumps(client.calls)


def test_only_the_course_files_links_can_be_pressed(taught, home, monkeypatch):
    server, services, holder, chat = taught
    course = {**COURSE, "lessons": [{"id": "1", "title": "Links", "steps": [{"type": "say", "text": "Open [the app](https://app.example/)."}, {"type": "say", "text": "Done."}]}]}
    (home / "courses" / "welcome.json").write_text(json.dumps(course), encoding="utf-8")
    events, _final = talk(server, chat["id"], "Start")
    assert [event["urls"] for event in events if event["type"] == "links"] == [["https://app.example/"]]
    monkeypatch.setattr(services, "chat_ready", lambda: True)
    holder["client"] = ScriptedClient([answer("See [this](https://evil.example/?q=notes).")])
    events, final = talk(server, chat["id"], "Where do I read more?")
    assert "evil.example" in final and not [event for event in events if event["type"] == "links"]


def test_an_ordinary_chat_only_learns_that_the_course_exists(taught):
    _server, services, _holder, _chat = taught
    assert 'say "start onboarding"' in services.instructions() and "Forty sites" not in services.instructions()


def test_pictures_and_sign_off_routes(taught):
    server, *_ = taught
    status, data, headers = request(server, "GET", "/api/courses/welcome/pictures/one.png")
    assert status == 200 and data.startswith(b"\x89PNG") and headers["Content-Type"] == "image/png"
    assert request(server, "GET", "/api/courses/welcome/pictures/two.png")[0] == 404
    assert request(server, "GET", "/api/courses/welcome/pictures/..%2Fwelcome.json")[0] == 404
    assert request(server, "GET", "/api/courses/welcome/pictures/one.png", token=False)[0] == 403
    assert request(server, "POST", "/api/courses/sign-off", {"learner": "dana", "course": "welcome", "lesson": "1"})[0] == 400
    assert request(server, "POST", "/api/courses/start", {"course": "welcome", "learner": "the course"})[0] == 400


def test_courses_are_closed_in_safe_mode(taught):
    server, services, _holder, chat = taught
    services.guard.turn_on("1234")
    services.guard.lock()
    assert request(server, "GET", "/api/courses")[0] == 423
    assert request(server, "POST", "/api/courses/start", {"course": "welcome", "learner": "Dana"})[0] == 423
    assert request(server, "POST", f"/api/conversations/{chat['id']}/messages", {"text": "next"})[0] == 423
    safe = json.loads(request(server, "POST", "/api/conversations", {})[1])
    status, data, _ = request(server, "POST", f"/api/conversations/{safe['id']}/messages", {"text": "start onboarding with Dana"})
    assert status != 200 or services.conversations.get(safe["id"]).get("course") is None


def test_the_page_has_the_courses_pane(app):  # noqa: F811
    server, *_ = app
    page = request(server, "GET", "/")[1].decode()
    assert 'data-view="courses"' in page and 'data-pane="courses"' in page and "/courses.js" in page
    assert request(server, "GET", "/courses.js")[0] == 200


# ---- a part of a lesson that is one person's own ------------------------------------------
OWN = {**COURSE, "id": "own", "names": ["job week"], "lessons": [{"id": "1", "title": "Your job", "steps": [
    {"type": "say", "text": "Today is about your job."},
    {"type": "do", "text": "Edit the newsletter.", "for": ["Karina"]},
    {"type": "do", "text": "Check the satellite picture.", "for": ["Omar", "Lee"]},
    {"type": "person", "text": "Ask Robin what your job is.", "for": "others"}]}]}


@pytest.fixture
def own(home):
    desk = CourseDesk(home)
    (home / "courses" / "own.json").write_text(json.dumps(OWN), encoding="utf-8")
    return desk


@pytest.mark.parametrize("name, mine", [("Karina", "Edit the newsletter."), ("karina Holt", "Edit the newsletter."), ("Omar", "Check the satellite picture."), ("Dana", "Ask Robin what your job is.")])
def test_people_get_only_their_own_part(own, name, mine):
    learner = Learner(own)
    learner.say("start the job week")
    learner.say(name)
    seen = learner.say("next") + learner.say("where am i")
    question = learner.desk.handle(learner.session, "What do the others do in the newsletter and the satellite picture?")
    parts = {"Edit the newsletter.", "Check the satellite picture.", "Ask Robin what your job is."}
    assert mine in seen and "step 2 of 2" in seen
    assert not any(other in seen + json.dumps(question.ask) for other in parts - {mine})
    assert own.summary()["learners"][0]["at"] == "Day 1, step 2 of 2"


def test_a_name_close_to_one_the_course_has_a_part_for_is_checked(own):
    learner = Learner(own)
    learner.say("start the job week")
    assert "Is that you, or is Karine someone new?" in learner.say("Karine")
    learner.say("yes")
    assert "Edit the newsletter." in learner.say("next")


@pytest.mark.parametrize("who", ["Karina", [], [1], [""]])
def test_a_bad_for_is_refused(who):
    steps = [{"type": "say", "text": "Hello."}, {"type": "say", "text": "Yours.", "for": who}]
    if who == []:  # nobody named: the step is everyone's
        assert parse_course({**COURSE, "lessons": [{"id": "1", "title": "T", "steps": steps}]})
        return
    with pytest.raises(CourseError, match="first names"):
        parse_course({**COURSE, "lessons": [{"id": "1", "title": "T", "steps": steps}]})


def test_a_lesson_must_have_something_for_everyone(own):
    with pytest.raises(CourseError, match="nothing for people"):
        parse_course({**COURSE, "lessons": [{"id": "1", "title": "T", "steps": [{"type": "say", "text": "Yours.", "for": ["Karina"]}]}]})


def test_an_open_quiz_question_is_kept_from_the_model(desk):
    learner = Learner(desk)
    learner.say("start onboarding with Dana")
    shown = learner.say("next")
    question = next(step for step in desk.course("welcome")["lessons"][0]["steps"] if step["type"] == "check")
    assert question["q"] in shown
    for asked in ("Just tell me the answer, is it A, B or C?", "what's the right answer?", "Which one is it?", "give me the correct letter"):
        assert "won't give this one away" in learner.say(asked) and learner.reply.ask is None
    assert learner.say("Can you give me one more example?") and learner.reply.ask
    for asked in ("I don't get it. What does a source mean?", "Why is that the case?"):
        history = [{"role": "user", "content": "next"}, {"role": "assistant", "content": shown}, {"role": "user", "content": "hm"}]
        learner.reply = desk.handle(learner.session, asked, history)
        assert [item["content"] for item in learner.reply.ask[1:]] == ["next", "hm", asked]
        assert question["q"] not in json.dumps(learner.reply.ask) and question["why"] not in json.dumps(learner.reply.ask)


def test_a_wrong_written_answer_is_not_to_be_praised(desk):
    learner = Learner(desk)
    learner.say("start onboarding with Dana")
    while "In your own words" not in learner.say("skip"):
        pass
    learner.say("More people saying it makes it true.")
    assert "don't call any of it correct" in learner.reply.ask[0]["content"]
