"""The tests at the end of a course, and the certificate for passing them (format: courses.py).

An exam draws its questions at random, takes one answer to each and has a time limit. A hands-on
test gives the learner a number for practice_lab.py, takes the codes they find there, then their
written report. The model takes no part in either: it isn't asked anything while a test is open.

Who decides: the app marks an exam and checks the codes. A person reads the report, and it can't
be the learner. Only the app's page can pass a report or make a certificate, never the model.

A certificate is a small sealed record in <data home>/courses/certificates/, with a page to print
beside it. The seal shows that the record hasn't been changed since; the key for it stays in the
data home, so only this copy of the app can check one.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .courses import BACK, LETTERS, NEXT, REPEAT, SKIP, STOP, CourseDesk, CourseError, Reply, _and, _now, clean_learner, read_choice, said
from .fileio import atomic_write_bytes, atomic_write_json
from .practice_lab import ALPHABET, FINDS, code_for

BEGIN = {"begin", "begin the exam", "begin exam", "start the exam", "begin the test", "begin test", "start the test"}
WRITE_UP = {"write up", "write it up", "report", "write the report", "start the report", "next"}
SEND = {"send it in", "send it", "send", "hand it in", "submit", "submit it"}
GIVE_UP = {"give up", "i give up"}
CODE = re.compile(r"\b[2-9A-Z]{4}-[2-9A-Z]{4}\b")
CERTIFICATE_RE = re.compile(r"^[A-Z0-9]{2,8}-\d{4}-[2-9A-Z]{6}$")
LOGO = Path(__file__).with_name("ui") / "logo-small.png"
NO_HELP = "I can't help while a test is open."


def _when(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp)


def _later(hours: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat(timespec="seconds")


def _span(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    amount, unit = (minutes, "minute") if minutes < 100 else (round(minutes / 60), "hour")
    return f"{amount} {unit}{'' if amount == 1 else 's'}"


def _left(stamp: str) -> float:
    return (_when(stamp) - datetime.now(timezone.utc)).total_seconds()


def _same_person(one: str, other: str) -> bool:
    """A first name is enough to refuse: "Dana" can't review "Dana Reyes"."""
    return one.casefold().split()[0] == other.casefold().split()[0]


class ExamDesk(CourseDesk):
    # ---- where a test stands ----------------------------------------------------------
    @staticmethod
    def _tries(record: dict[str, Any], lesson: dict[str, Any]) -> list[dict[str, Any]]:
        return record.setdefault("tests", {}).setdefault(lesson["id"], [])

    def _open_try(self, record: dict[str, Any], lesson: dict[str, Any]) -> dict[str, Any] | None:
        tries = self._tries(record, lesson)
        return tries[-1] if tries and "passed" not in tries[-1] else None

    def _passed(self, record: dict[str, Any], lesson: dict[str, Any]) -> dict[str, Any] | None:
        return next((item for item in self._tries(record, lesson) if item.get("passed")), None)

    def _missing(self, course: dict[str, Any], learner: dict[str, Any], record: dict[str, Any], lesson: dict[str, Any]) -> str:
        """What still has to happen before this test can begin, or ""."""
        if course["needs"] and not self._holds(learner, course["needs"]):
            first = next((item["title"] for item in self.load()[0] if item["id"] == course["needs"]), "the course before this one")
            return f"You need the certificate for {first} first."
        before = course["lessons"][: course["lessons"].index(lesson)]
        undone = [self._label(course, item["id"]) for item in before if item["written"] and not (record["lessons"].get(item["id"]) or {}).get("finished")]
        if undone:
            return f"Finish {_and(undone)} first."
        tries = self._tries(record, lesson)
        if tries and tries[-1].get("passed") is False and _left(tries[-1]["again"]) > 0:
            return f"You can try again in {_span(_left(tries[-1]['again']))}. Until then, go back over the lessons."
        return ""

    def _show_test(self, course: dict[str, Any], learner: dict[str, Any], record: dict[str, Any], lesson: dict[str, Any], before: str) -> Reply:
        here = {"course": course["id"], "learner": learner["key"]}
        attempt = self._open_try(record, lesson)
        if attempt:
            closed = self._out_of_time(course, learner, record, lesson, attempt)
            if closed:
                return closed
            return self._ask_question(course, learner, record, lesson, attempt, before) if lesson["test"]["kind"] == "exam" else self._bench(course, learner, lesson, attempt, before)
        if self._passed(record, lesson):
            return self._finish(course, learner, record, lesson, [before, "You have already passed this one."])
        test = lesson["test"]
        if test["kind"] == "exam":
            rules = (f"{test['draw']} questions, {test['minutes']} minutes, and you need {test['pass']}% to pass. You get one answer to each question, and I don't say whether it was right. "
                     "The clock keeps running if you stop. Your own notes are fine. Help from other people or from any AI is not, and I can't help either.")
        else:
            rules = (f"You get your own test number for the practice shop. Find at least {test['needed']} of its {len(FINDS[test['level']])} weaknesses and give me the code each one shows, then write a short report here. "
                     f"You have {_span(test['hours'] * 3600)} from when you begin. A person reads the report and decides. Only test the practice shop on your own computer. I can't help while the test is open.")
        missing = self._missing(course, learner, record, lesson)
        parts = [before, rules, missing or "Say begin when you're ready."]
        return Reply("\n\n".join(part for part in parts if part), ["Stop for today"] if missing else ["Begin", "Stop for today"], None, here)

    def _test_turn(self, course: dict[str, Any], learner: dict[str, Any], record: dict[str, Any], lesson: dict[str, Any], text: str) -> Reply | None:
        """One message while a test is on screen. None leaves it to the ordinary lesson words."""
        plain = said(text)
        attempt = self._open_try(record, lesson)
        if attempt is None:
            if plain in BEGIN:
                if self._passed(record, lesson) or self._missing(course, learner, record, lesson):
                    return self._show_test(course, learner, record, lesson, "")
                self._begin(record, lesson)
                self._save(learner)
                return self._show_test(course, learner, record, lesson, "")
            if plain in NEXT | REPEAT | SKIP | BACK:
                return self._show_test(course, learner, record, lesson, "")
            return None
        closed = self._out_of_time(course, learner, record, lesson, attempt)
        if closed:
            return closed
        if plain in STOP:
            self._save(learner)
            due = f"The clock keeps running: {_span(_left(attempt['due']))} left." if not attempt.get("sent") else "Your report is waiting to be read."
            return Reply(f"Stopping here. {due} Say \"continue {course['names'][0]}\" to come back.", [], None, None)
        if lesson["test"]["kind"] == "exam":
            return self._answer(course, learner, record, lesson, attempt, text)
        return self._work(course, learner, record, lesson, attempt, text)

    def _begin(self, record: dict[str, Any], lesson: dict[str, Any]) -> None:
        test, tries = lesson["test"], self._tries(record, lesson)
        if test["kind"] == "practical":
            tries.append({"started": _now(), "due": _later(test["hours"]), "number": "".join(secrets.choice(ALPHABET) for _ in range(8)), "found": [], "report": {}})
            return
        # One question from each topic in turn, those this learner hasn't had yet first.
        chance = secrets.SystemRandom()
        had = {key for item in tries for key in item["asked"]}
        topics: dict[str, list[dict[str, Any]]] = {}
        for step in chance.sample(lesson["steps"], len(lesson["steps"])):
            topics.setdefault(step.get("topic", ""), []).append(step)
        for steps in topics.values():
            steps.sort(key=lambda step: step["key"] in had)
        drawn: list[dict[str, Any]] = []
        while len(drawn) < test["draw"]:
            for steps in topics.values():
                if steps and len(drawn) < test["draw"]:
                    drawn.append(steps.pop(0))
        chance.shuffle(drawn)
        tries.append({"started": _now(), "due": _later(test["minutes"] / 60), "asked": [step["key"] for step in drawn], "answers": {},
                      "orders": {step["key"]: chance.sample(range(len(step["options"])), len(step["options"])) for step in drawn}})

    def _out_of_time(self, course: dict[str, Any], learner: dict[str, Any], record: dict[str, Any], lesson: dict[str, Any], attempt: dict[str, Any]) -> Reply | None:
        if attempt.get("sent") or _left(attempt["due"]) > 0:
            return None
        if lesson["test"]["kind"] == "exam":
            return self._mark_exam(course, learner, record, lesson, attempt, "The time is up.")
        return self._fail(course, learner, record, lesson, attempt, "The time for this test is up.")

    def _fail(self, course: dict[str, Any], learner: dict[str, Any], record: dict[str, Any], lesson: dict[str, Any], attempt: dict[str, Any], why: str) -> Reply:
        hours = lesson["test"]["wait_hours"]
        attempt.update(passed=False, finished=_now(), again=_later(hours))
        self._save(learner)
        return Reply(f"{why} You can try again {f'in {_span(hours * 3600)}' if hours else 'whenever you like'}. Until then you can go back to any lesson, for example \"go to {self._label(course, course['lessons'][0]['id']).lower()}\".", ["Lessons", "Stop for today"], None, {"course": course["id"], "learner": learner["key"]})

    # ---- the exam ---------------------------------------------------------------------
    @staticmethod
    def _questions(lesson: dict[str, Any], attempt: dict[str, Any]) -> list[dict[str, Any]]:
        """The drawn questions, in order. One taken out of the course file since doesn't count."""
        steps = {step["key"]: step for step in lesson["steps"]}
        return [steps[key] for key in attempt["asked"] if key in steps and len(attempt["orders"][key]) == len(steps[key]["options"])]

    def _ask_question(self, course: dict[str, Any], learner: dict[str, Any], record: dict[str, Any], lesson: dict[str, Any], attempt: dict[str, Any], before: str = "") -> Reply:
        questions = self._questions(lesson, attempt)
        place = next((index for index, step in enumerate(questions) if step["key"] not in attempt["answers"]), None)
        if place is None:
            return self._mark_exam(course, learner, record, lesson, attempt)
        step = questions[place]
        parts = [before, f"**Question {place + 1} of {len(questions)}** ({_span(_left(attempt['due']))} left)", step["q"],
                 "\n".join(f"{LETTERS[index]}. {step['options'][original]}" for index, original in enumerate(attempt["orders"][step["key"]]))]
        if step["several"]:
            parts.append("More than one is right. Give me every letter, for example A and C.")
        self._save(learner)
        return Reply("\n\n".join(part for part in parts if part), [*([] if step["several"] else LETTERS[: len(step["options"])]), "Leave blank"], None, {"course": course["id"], "learner": learner["key"]})

    def _answer(self, course: dict[str, Any], learner: dict[str, Any], record: dict[str, Any], lesson: dict[str, Any], attempt: dict[str, Any], text: str) -> Reply:
        step = next((step for step in self._questions(lesson, attempt) if step["key"] not in attempt["answers"]), None)
        if step is None:
            return self._mark_exam(course, learner, record, lesson, attempt)
        order = attempt["orders"][step["key"]]
        if said(text) in {"leave blank", "leave it blank", "blank"} | SKIP:
            attempt["answers"][step["key"]] = []
            return self._ask_question(course, learner, record, lesson, attempt)
        picked = read_choice(text, [step["options"][original] for original in order])
        if picked is None:
            return self._ask_question(course, learner, record, lesson, attempt, "" if said(text) in REPEAT else f"{NO_HELP} Give me a letter, or leave it blank.")
        attempt["answers"][step["key"]] = sorted(order[index] for index in picked)
        return self._ask_question(course, learner, record, lesson, attempt)

    def _mark_exam(self, course: dict[str, Any], learner: dict[str, Any], record: dict[str, Any], lesson: dict[str, Any], attempt: dict[str, Any], before: str = "") -> Reply:
        questions = self._questions(lesson, attempt)
        wrong = [step for step in questions if attempt["answers"].get(step["key"]) != step["answers"]]
        right, total = len(questions) - len(wrong), len(questions)
        attempt.update(right=right, total=total)
        score = f"You got {right} of {total}, which is {right * 100 // max(1, total)}%."
        topics = sorted({step["topic"] for step in wrong if step.get("topic")})
        again = f" Go over: {'; '.join(topics)}." if topics else ""
        if total and right * 100 >= lesson["test"]["pass"] * total:
            attempt.update(passed=True, finished=_now())
            return self._finish(course, learner, record, lesson, [" ".join(part for part in (before, score, "You passed the exam.") if part) + again])
        return self._fail(course, learner, record, lesson, attempt, " ".join(part for part in (before, score, f"You need {lesson['test']['pass']}%, so that isn't a pass yet.") if part) + again)

    # ---- the hands-on test ------------------------------------------------------------
    def _bench(self, course: dict[str, Any], learner: dict[str, Any], lesson: dict[str, Any], attempt: dict[str, Any], before: str = "") -> Reply:
        """Where the hands-on test stands and what to do next."""
        test, here = lesson["test"], {"course": course["id"], "learner": learner["key"]}
        self._save(learner)
        if attempt.get("sent"):
            return Reply("\n\n".join(part for part in (before, f"Your report is in. Someone other than you reads it, and {course['lead'] or 'your lead'} has it now. Come back when it has been read.") if part), ["Stop for today"], None, here)
        note = attempt.get("returned") or {}
        back = f"{note['reviewer']} sent your report back: {note['note'] or 'some points are missing'}" if note else ""
        if attempt.get("writing") is not None and attempt["writing"] < len(lesson["steps"]):
            step = lesson["steps"][attempt["writing"]]
            old = attempt["report"].get(step["key"])
            return Reply("\n\n".join(part for part in (before, f"**Report, part {attempt['writing'] + 1} of {len(lesson['steps'])}**", step["q"], f"You wrote: {old}" if old else "", "Write your answer in one message.") if part), ["Stop for today"], None, here)
        if attempt.get("writing") is not None:
            parts = "\n\n".join(f"**{index}. {step['q']}**\n{attempt['report'].get(step['key'], '')}" for index, step in enumerate(lesson["steps"], 1))
            return Reply("\n\n".join(part for part in (before, back, "This is your report.", parts, "Say send it in, or for example change 2 to write a part again.") if part), ["Send it in", "Stop for today"], None, here)
        finds = FINDS[test["level"]]
        found = "\n".join(f"- {'Found: ' if find in attempt['found'] else 'Not yet: '}{what}" for find, what in finds.items())
        enough = len(attempt["found"]) >= test["needed"]
        parts = [before, f"**Test number {attempt['number']}** ({_span(_left(attempt['due']))} left)",
                 f"Start the shop like this:\n\n```\npython practice_lab.py --level {test['level']} --test {attempt['number']}\n```", found,
                 back,
                 "You have enough to write your report. Say write up when you've finished looking." if enough else f"Give me each code as you find it. You need {test['needed']}. Take notes and pictures as you go: you write them up afterwards."]
        return Reply("\n\n".join(part for part in parts if part), ["Write up", "Stop for today"] if enough else ["Give up", "Stop for today"], None, here)

    @staticmethod
    def _next_part(lesson: dict[str, Any], attempt: dict[str, Any]) -> int:
        """The first part of the report not written yet, or one past the last when all are."""
        return next((index for index, step in enumerate(lesson["steps"]) if step["key"] not in attempt["report"]), len(lesson["steps"]))

    def _work(self, course: dict[str, Any], learner: dict[str, Any], record: dict[str, Any], lesson: dict[str, Any], attempt: dict[str, Any], text: str) -> Reply:
        test, plain = lesson["test"], said(text)
        bench = lambda before="": self._bench(course, learner, lesson, attempt, before)
        if attempt.get("sent"):
            return bench()
        codes = CODE.findall(text.upper())
        writing = attempt.get("writing")
        if codes and (writing is None or len(plain.split()) <= 4):
            answers = {code_for(attempt["number"], find): find for find in FINDS[test["level"]]}
            right = [answers[code] for code in codes if code in answers]
            new = [find for find in dict.fromkeys(right) if find not in attempt["found"]]
            attempt["found"] += new
            return bench("Yes, that's one." if len(new) == 1 else f"Yes, that's {len(new)}." if new else "You already gave me that one." if right else "That code doesn't belong to this test. Check that the shop shows your test number at the bottom of its pages.")
        if plain in GIVE_UP and writing is None:
            return self._fail(course, learner, record, lesson, attempt, "OK, this try is closed.")
        if writing is None:
            if plain in WRITE_UP and len(attempt["found"]) >= test["needed"]:
                attempt["writing"] = self._next_part(lesson, attempt)
                return bench()
            return bench("" if plain in NEXT | REPEAT | BACK | WRITE_UP | BEGIN else f"{NO_HELP} Give me a code, or say stop.")
        if writing < len(lesson["steps"]):
            if plain in REPEAT:
                return bench()
            if plain in BACK:
                attempt["writing"] = max(0, writing - 1)
                return bench()
            if len(plain.split()) < 3:
                return bench("That's too short to be an answer.")
            attempt["report"][lesson["steps"][writing]["key"]] = text.strip()[:6000]
            # After changing one part, go back to the whole report.
            attempt["writing"] = self._next_part(lesson, attempt)
            return bench()
        if plain in SEND:
            attempt["sent"] = _now()
            return bench()
        change = re.fullmatch(r"(?:change|redo|rewrite|edit)(?: part)? (\d{1,2})", plain)
        if change and 1 <= int(change[1]) <= len(lesson["steps"]):
            attempt["writing"] = int(change[1]) - 1
            return bench()
        return bench()

    def review(self, learner_id: str, course_id: str, lesson_id: str, reviewer: str, met: list[Any], live: bool = False, note: str = "") -> dict[str, Any]:
        """A person's verdict on a report. Only the app's page calls this, never the model."""
        course = self.course(course_id)
        with self._lock:
            desk, learner = self._find(learner_id)
            lesson = self._lesson(course, lesson_id)
            record = learner["courses"].get(course_id)
            attempt = self._open_try(record, lesson) if record and lesson and (lesson["test"] or {}).get("kind") == "practical" else None
            if not attempt or not attempt.get("sent"):
                raise CourseError(f"There is no report from {learner['name']} waiting to be read.")
            name = self._other_person(reviewer, learner, "review the report")
            points = {f"{part}.{index}" for part, step in enumerate(lesson["steps"]) for index in range(len(step["points"]))}
            ticked = points & {str(item) for item in met}
            test = lesson["test"]
            passed = len(ticked) * 100 >= test["pass"] * len(points) and (live or not test["live"])
            verdict = {"reviewer": name, "at": _now(), "met": len(ticked), "points": len(points), "live": bool(live), "note": " ".join(str(note or "").split())[:1000]}
            if passed:
                attempt.update(passed=True, finished=_now(), review=verdict)
                record["lessons"].setdefault(lesson_id, {}).setdefault("finished", _now())
            else:  # back to the learner, with time to put it right
                attempt.update(sent=None, writing=None, returned=verdict, due=_later(test["hours"]))
            desk._save(learner)
        return {**verdict, "passed": passed}

    # ---- certificates -----------------------------------------------------------------
    def _find(self, learner_id: str) -> tuple[CourseDesk, dict[str, Any]]:
        for desk, learner in self._everyone():
            if learner["key"] == learner_id:
                return desk, learner
        raise CourseError("I don't have that learner.")

    @staticmethod
    def _other_person(name: str, learner: dict[str, Any], what: str) -> str:
        clean = clean_learner(name)
        if not clean:
            raise CourseError(f"Give the name of the person who will {what}.")
        if _same_person(clean, learner["name"]):
            raise CourseError(f"{learner['name']} can't {what} for themselves. Someone else has to.")
        return clean

    def _seal(self, facts: dict[str, Any]) -> str:
        path = self.home / "course_seal.key"
        try:
            key = path.read_bytes()
        except FileNotFoundError:
            key = secrets.token_bytes(32)
            atomic_write_bytes(path, key)
        return hmac.new(key, json.dumps(facts, sort_keys=True, ensure_ascii=False).encode(), hashlib.sha256).hexdigest()

    def certificate(self, number: str) -> dict[str, Any]:
        """The certificate with this number, once its seal has been checked."""
        number = str(number or "").strip().upper()
        try:
            if not CERTIFICATE_RE.match(number):
                raise ValueError
            kept = json.loads((self.folder / "certificates" / f"{number}.json").read_text(encoding="utf-8"))
            facts, seal = kept["facts"], str(kept["seal"])
        except (OSError, ValueError, KeyError, TypeError):
            raise CourseError(f"There is no certificate {number or 'with that number'} here.") from None
        if facts.get("number") != number or not hmac.compare_digest(seal, self._seal(facts)):
            raise CourseError(f"The record of {number} has been changed since it was made. Don't trust it.")
        return facts

    def _holds(self, learner: dict[str, Any], course_id: str) -> bool:
        try:
            facts = self.certificate((learner["courses"].get(course_id) or {}).get("certificate") or "")
        except CourseError:
            return False
        return facts["learner"] == learner["key"] and facts["course"] == course_id

    def _ready(self, learner: dict[str, Any], course: dict[str, Any], record: dict[str, Any]) -> bool:
        """Everything the certificate asks for is done and it hasn't been made yet."""
        if not course["certificate"] or record.get("certificate") or (course["needs"] and not self._holds(learner, course["needs"])):
            return False
        return all(bool(self._passed(record, lesson)) if lesson["test"] else bool((record["lessons"].get(lesson["id"]) or {}).get("finished")) for lesson in course["lessons"])

    def certify(self, learner_id: str, course_id: str, full_name: str, signer: str) -> dict[str, Any]:
        """Makes the certificate. Only the app's page calls this, never the model."""
        course = self.course(course_id)
        with self._lock:
            desk, learner = self._find(learner_id)
            record = learner["courses"].get(course_id)
            if record is None or not self._ready(learner, course, record):
                raise CourseError(f"{learner['name']} hasn't done everything for this certificate yet, or already has it.")
            holder = clean_learner(full_name)
            if not holder or len(holder.split()) < 2:
                raise CourseError("Give the learner's full name, as it should be on the certificate.")
            if not _same_person(holder, learner["name"]):
                raise CourseError(f"The name must start with {learner['name'].split()[0]}, the name they took the course under.")
            signer = self._other_person(signer, learner, "sign the certificate")
            kind = course["certificate"]
            results = []
            for lesson in course["lessons"]:
                attempt = self._passed(record, lesson) if lesson["test"] else None
                if attempt and lesson["test"]["kind"] == "exam":
                    results.append(f"Exam: {attempt['right']} of {attempt['total']} right on {attempt['finished'][:10]}")
                elif attempt:
                    results.append(f"Hands-on test: {len(attempt['found'])} of {len(FINDS[lesson['test']['level']])} weaknesses found. Report passed by {attempt['review']['reviewer']} on {attempt['finished'][:10]}{', and explained live' if attempt['review']['live'] else ''}")
            number = f"{kind['prefix']}-{datetime.now(timezone.utc).year}-{''.join(secrets.choice(ALPHABET) for _ in range(6))}"
            facts = {"number": number, "holder": holder, "learner": learner["key"], "course": course_id, "course_title": course["title"], "name": kind["name"], "level": kind["level"], "shows": kind["shows"], "results": results, "signed_by": signer, "date": _now()[:10]}
            folder = self.folder / "certificates"
            atomic_write_json(folder / f"{number}.json", {"facts": facts, "seal": self._seal(facts)})
            atomic_write_bytes(folder / f"{number}.html", certificate_page(facts).encode())
            record["certificate"] = number
            desk._save(learner)
        return facts

    def certificate_file(self, number: str) -> Path:
        """The page to print, written again from the sealed record so it can't differ from it."""
        facts = self.certificate(number)
        path = self.folder / "certificates" / f"{facts['number']}.html"
        atomic_write_bytes(path, certificate_page(facts).encode())
        return path

    # ---- for the Courses pane ---------------------------------------------------------
    def _test_facts(self, record: dict[str, Any], lesson: dict[str, Any]) -> dict[str, Any] | None:
        test = lesson["test"]
        if not test:
            return None
        tries, passed = self._tries(record, lesson), self._passed(record, lesson)
        last = passed or (tries[-1] if tries else None)
        facts: dict[str, Any] = {"kind": test["kind"], "tries": len(tries), "review": None}
        score = f", {last['right']} of {last['total']} right" if last and "right" in last else ""
        if passed:
            by = f", report passed by {passed['review']['reviewer']}" if passed.get("review") else ""
            state = f"passed on {passed['finished'][:10]}{score}{by}"
        elif last is None:
            state = "not begun"
        elif last.get("passed") is False:
            state = f"not passed{score}, {len(tries)} {'try' if len(tries) == 1 else 'tries'} so far"
        elif last.get("sent"):
            state = "report waiting to be read"
            facts["review"] = {"found": [FINDS[test["level"]][find] for find in last["found"]], "needed": test["needed"], "all": len(FINDS[test["level"]]), "number": last["number"], "live": test["live"], "pass": test["pass"],
                               "parts": [{"q": step["q"], "answer": last["report"].get(step["key"], ""), "points": step["points"]} for step in lesson["steps"]]}
        else:
            state = "open now"
        return {**facts, "state": state}


def certificate_page(facts: dict[str, Any]) -> str:
    safe = lambda value: html.escape(str(value))
    items = lambda values: "".join(f"<li>{safe(value)}</li>" for value in values)
    try:
        logo = f'<img alt="Axiom" src="data:image/png;base64,{base64.b64encode(LOGO.read_bytes()).decode()}">'
    except OSError:
        logo = ""
    date = datetime.fromisoformat(facts["date"])
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>{safe(facts['number'])} {safe(facts['holder'])}</title>
<style>
@page {{ size: A4 landscape; margin: 0 }}
* {{ box-sizing: border-box }}
body {{ margin: 0; background: #dfe3e8; color: #14202e; font: 15px/1.5 "Segoe UI", system-ui, sans-serif; -webkit-print-color-adjust: exact; print-color-adjust: exact }}
main {{ width: 297mm; height: 209mm; margin: 0 auto; padding: 17mm 21mm 14mm; background: #fff; border-top: 5mm solid #14202e; display: flex; flex-direction: column }}
header {{ display: flex; align-items: center; justify-content: space-between; font-size: 14px }}
header img {{ height: 17mm }}
h1 {{ font: 600 46px/1.1 Georgia, "Times New Roman", serif; margin: 9mm 0 1mm }}
.level {{ font-size: 21px; color: #42566d; margin: 0 }}
.holder {{ font: 34px/1.2 Georgia, "Times New Roman", serif; margin: 8mm 0 5mm; padding-bottom: 2mm; border-bottom: 1px solid #9aa8b8 }}
.facts {{ display: grid; grid-template-columns: 1fr 1fr; gap: 14mm; flex: 1; min-height: 0 }}
h2 {{ font-size: 15px; margin: 0 0 1mm }} ul {{ margin: 0; padding-left: 5mm }}
footer {{ display: grid; grid-template-columns: 1fr 1fr; gap: 14mm; align-items: end }}
.sign {{ border-top: 1px solid #14202e; padding-top: 1.5mm }} .small {{ font-size: 12px; color: #42566d; margin: 0 }}
</style></head><body><main>
<header>{logo}<span>Certificate {safe(facts['number'])}</span></header>
<h1>{safe(facts['name'])}</h1><p class="level">{safe(facts['level'])}</p>
<p class="holder">{safe(facts['holder'])}</p>
<div class="facts"><section><h2>To earn this, the holder</h2><ul>{items(facts['shows'])}</ul></section><section><h2>Results</h2><ul>{items(facts['results'])}</ul></section></div>
<footer><div class="sign">{safe(facts['signed_by'])}, for Axiom Intelligence Systems L.L.C.<br>{date.day} {date:%B %Y}</div>
<p class="small">This is Axiom's own training certificate. It is not accredited by an outside body, and it gives no permission to test any system. That always needs the owner's written permission.</p></footer>
</main></body></html>
"""
