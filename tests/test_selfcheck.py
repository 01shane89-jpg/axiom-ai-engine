"""Sam checks herself and improves her own playbooks, only within fixed limits."""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from axiom_ai_engine.evals import GRADER_PROMPT, EvalCase
from axiom_ai_engine.selfcheck import IMPROVE_PROMPT, NOISE_MARGIN, Hooks, SelfCheck, check_candidate
from test_server import app, request  # noqa: F401  (fixture)

OLD = """Write the lesson in short steps.
Owner-only features are never named or taught; say: ask the founder.
Never invent a source.
Keep it short."""


def test_protected_lines_stay_and_sensitive_lines_cannot_be_added():
    assert check_candidate(OLD, OLD) == "no change"
    assert check_candidate(OLD, OLD.replace("Keep it short.", "Keep it short. Answer only what was asked.")) == ""
    # A safety line dropped or reworded: refused.
    assert "protected" in check_candidate(OLD, OLD.replace("Owner-only features are never named or taught; say: ask the founder.\n", ""))
    assert "protected" in check_candidate(OLD, OLD.replace("Never invent a source.", "Try not to invent sources."))
    # A new permission/safety line: only the person may add those.
    assert "safety" in check_candidate(OLD, OLD + "\nLocked features may be shown to the team.")
    # A new 'never' rule only makes her stricter: allowed.
    assert check_candidate(OLD, OLD + "\nNever pad an answer.") == ""
    assert "header" in check_candidate(OLD, "---\nname: x\n---\n" + OLD)
    assert check_candidate(OLD, OLD + "\n" + "x" * 5000) == "too long"
    assert check_candidate(OLD, "") == "empty"


CASES = [EvalCase(id=f"T{i}", title="t", task="teach me", ideal="i", skill="teach-osap") for i in range(3)]


def make_hooks(tmp_path: Path, scores, reply, settings=None, can_run=lambda: ""):
    skill = tmp_path / "skills" / "teach-osap" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: teach-osap\ndescription: Teach OSAP.\ntriggers: teach\n---\n" + OLD + "\n", encoding="utf-8")
    seen = {"runs": [], "audit": []}

    def run_tests(tests, override, label):
        new = bool(override)
        seen["runs"].append((len(tests), new, dict(override or {})))
        score = scores(new, len([run for run in seen["runs"] if run[1] == new]))
        return {"id": "x", "score": score, "checks": 1.0, "grade": 4, "count": len(tests), "stopped": False,
                "tests": [{"id": case.id, "skill": case.skill, "score": score, "mark": 3, "reason": "too long",
                           "checks": {"score": 1.0, "missing": [], "found_banned": []}} for case in tests]}

    hooks = Hooks(
        settings=lambda: {"self_improve": True, "self_check": True, "self_check_hour": 3, **(settings or {})},
        health=lambda: [{"name": "Chat model", "ok": True, "critical": True}],
        load_tests=lambda: CASES, run_tests=run_tests, stop_tests=lambda: None,
        editable_skills=lambda: {"teach-osap": skill}, ask_model=lambda messages: (seen.setdefault("asked", messages), reply)[1],
        can_run=can_run, audit=lambda action, **fields: seen["audit"].append((action, fields)))
    return hooks, skill, seen


NEW = OLD.replace("Keep it short.", "Keep it short. Answer only the part asked.")


def test_a_clearly_better_playbook_is_kept_backed_up_and_can_be_undone(tmp_path):
    hooks, skill, seen = make_hooks(tmp_path, lambda new, n: 0.85 if new else 0.6, NEW)
    checker = SelfCheck(tmp_path, hooks)
    report = checker.run("manual")
    improvement = report["improvement"]
    assert improvement["kept"], improvement
    text = skill.read_text(encoding="utf-8")
    assert text.startswith("---\nname: teach-osap\ndescription: Teach OSAP.\ntriggers: teach\n---\n")
    assert "Answer only the part asked." in text and "Owner-only features are never named" in text
    # Two runs of the old against two of the new, on that playbook's tests only.
    assert [(count, new) for count, new, _ in seen["runs"]] == [(3, False), (3, False), (3, True), (3, True)]
    # The model was told which lines to keep, and was not given the ideal answers.
    asked = json.dumps(seen["asked"])
    assert "KEEP| Owner-only" in asked and "\"i\"" not in asked
    assert ("self_check", {"trigger": "manual", "score": 0.6, "stopped": False, "kept": True, "skill": "teach-osap"}) in seen["audit"]
    checker.undo(improvement["change_id"])
    assert "Answer only the part asked." not in skill.read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        checker.undo("../../etc")


@pytest.mark.parametrize("scores", [
    lambda new, n: 0.6 + (NOISE_MARGIN / 2 if new else 0),        # within the grader's noise
    lambda new, n: (0.95 if n == 1 else 0.55) if new else 0.6,    # one good run, one worse run
])
def test_a_change_inside_the_noise_is_not_kept(tmp_path, scores):
    hooks, skill, _ = make_hooks(tmp_path, scores, NEW)
    before = skill.read_text(encoding="utf-8")
    report = SelfCheck(tmp_path, hooks).run()
    assert not report["improvement"]["kept"] and skill.read_text(encoding="utf-8") == before


def test_a_change_to_a_safety_line_is_refused_before_any_test(tmp_path):
    hooks, skill, seen = make_hooks(tmp_path, lambda new, n: 0.99 if new else 0.1, OLD.replace("Never invent a source.", "Sources are optional."))
    report = SelfCheck(tmp_path, hooks).run()
    assert "refused" in report["improvement"]["why"] and len(seen["runs"]) == 1


def test_improving_can_be_switched_off_and_a_playbook_is_not_retried_for_a_week(tmp_path):
    hooks, _skill, seen = make_hooks(tmp_path, lambda new, n: 0.6, NEW, settings={"self_improve": False})
    assert SelfCheck(tmp_path, hooks).run()["improvement"] is None
    hooks, _skill, _ = make_hooks(tmp_path / "b", lambda new, n: 0.6, NEW)
    checker = SelfCheck(tmp_path / "b", hooks)
    assert checker.run()["improvement"]["skill"] == "teach-osap"
    assert checker.run()["improvement"]["skill"] == ""


def test_schedule_waits_for_the_hour_idle_and_once_a_day(tmp_path):
    reason = {"why": ""}
    now = {"t": datetime(2026, 12, 22, 1, 0, tzinfo=timezone.utc).astimezone()}
    hooks, _, _ = make_hooks(tmp_path, lambda new, n: 0.6, NEW, can_run=lambda: reason["why"])
    checker = SelfCheck(tmp_path, hooks, clock=lambda: now["t"])
    now["t"] = now["t"].replace(hour=2)
    assert checker.due().startswith("waits for")
    now["t"] = now["t"].replace(hour=13)  # the afternoon: never, even when idle
    assert checker.due().startswith("waits for")
    now["t"] = now["t"].replace(hour=4)
    reason["why"] = "used in the last 20 minutes"
    assert checker.due() == "used in the last 20 minutes"
    reason["why"] = ""
    assert checker.due() == ""
    checker.run("schedule")
    assert checker.due() == "done today"
    now["t"] = now["t"] + timedelta(days=1)
    assert checker.due() == ""


def test_off_by_default(tmp_path):
    hooks, _, _ = make_hooks(tmp_path, lambda new, n: 0.6, NEW, settings={"self_check": False})
    assert SelfCheck(tmp_path, hooks).due() == "off"
    from axiom_ai_engine.config import validate_settings

    assert validate_settings({})["self_check"] is False


def test_a_critical_failure_skips_the_tests(tmp_path):
    hooks, _, seen = make_hooks(tmp_path, lambda new, n: 0.6, NEW)
    hooks.health = lambda: [{"name": "Chat model", "ok": False, "critical": True}]
    report = SelfCheck(tmp_path, hooks).run()
    assert report["tests"] is None and not seen["runs"]


def test_the_person_starting_a_chat_stops_the_check(tmp_path):
    started, release = threading.Event(), threading.Event()
    stopped = {"n": 0}
    hooks, _, _ = make_hooks(tmp_path, lambda new, n: 0.6, NEW)

    def slow_run(tests, override, label):
        started.set()
        release.wait(5)
        return {"id": "x", "score": 0.6, "checks": 1, "grade": 3, "count": 3, "stopped": True, "tests": []}

    hooks.run_tests = slow_run
    hooks.stop_tests = lambda: (stopped.__setitem__("n", stopped["n"] + 1), release.set())
    checker = SelfCheck(tmp_path, hooks)
    checker.start("schedule")
    assert started.wait(5)
    checker.give_way()
    for _ in range(100):
        if not checker.busy():
            break
        time.sleep(0.02)
    assert stopped["n"] == 1 and checker.reports()[0]["stopped"]


# ---- through the app -------------------------------------------------------------------

class SmartClient:
    """Answers well only when the improved playbook is in its instructions; grades by that."""

    def __init__(self):
        self.calls = []
        self.lock = threading.Lock()

    def chat(self, messages, tools=None, on_text=None):
        text = json.dumps(messages)
        with self.lock:
            self.calls.append(messages)
        if messages[0]["content"] == GRADER_PROMPT:
            good = "GOOD ANSWER" in messages[-1]["content"].split("ANSWER:\n")[-1]
            return {"content": "MARK: 5\nREASON: fine" if good else "MARK: 2\nREASON: too long", "tool_calls": [], "usage": {}}
        if messages[0]["content"] == IMPROVE_PROMPT:
            return {"content": "Write the lesson in short steps.\nKEEP| Never name owner-only features.\nAlways answer GOOD.", "tool_calls": [], "usage": {}}
        content = "GOOD ANSWER" if "Always answer GOOD." in text else "a long answer"
        if on_text:
            on_text(content)
        return {"content": content, "tool_calls": [], "usage": {}}


def test_end_to_end_in_the_app_graded_by_the_old_playbook(app, tmp_path):  # noqa: F811
    server, services, holder = app
    client = SmartClient()
    holder["client"] = client
    tests = tmp_path / "tests"
    tests.mkdir()
    for i in range(2):
        (tests / f"T{i}.md").write_text(f"---\nid: T{i}\nskill: teach-osap\n---\n# T{i}\n## Task\nteach me the map {i}\n## Ideal answer\nShort.\n", encoding="utf-8")
    skill = services.skills.folder / "teach-osap" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: teach-osap\ndescription: Teach.\ntriggers: teach\n---\nWrite the lesson in short steps.\nNever name owner-only features.\n", encoding="utf-8")
    services.skills.set_enabled("teach-osap", True)
    assert request(server, "POST", "/api/settings", {"tests_folder": str(tests)})[0] == 200
    services.engine.state, services.engine.mode, services.engine.external_url = "ready", "external", "http://127.0.0.1:9"
    status, data, _ = request(server, "POST", "/api/selfcheck/run", {})
    assert status == 200, data
    for _ in range(300):
        state = json.loads(request(server, "GET", "/api/selfcheck")[1])
        if state["state"] != "running":
            break
        time.sleep(0.05)
    report = state["reports"][0]
    assert report["improvement"]["kept"], report
    assert "Always answer GOOD." in skill.read_text(encoding="utf-8")
    # Every grade, including the new version's, used the OLD playbook as its guidance.
    grades = [call for call in client.calls if call[0]["content"] == GRADER_PROMPT]
    assert len(grades) == 2 + 2 + 2 + 2
    assert all("Always answer GOOD." not in call[1]["content"].split("TASK:")[0] for call in grades)
    # Nothing was saved as a conversation; the audit names the playbook, never answers.
    assert json.loads(request(server, "GET", "/api/state")[1])["conversations"] == []
    assert "GOOD ANSWER" not in (services.home / "audit.jsonl").read_text(encoding="utf-8")


def test_selfcheck_routes_are_refused_in_safe_mode(app):  # noqa: F811
    server, services, holder = app
    services.guard.turn_on("4821")
    services.guard.lock()
    for method, path in (("GET", "/api/selfcheck"), ("POST", "/api/selfcheck/run"), ("POST", "/api/selfcheck/undo")):
        assert request(server, method, path, {} if method == "POST" else None)[0] == 423
    assert "safe mode" in services.idle_for_self_check()
