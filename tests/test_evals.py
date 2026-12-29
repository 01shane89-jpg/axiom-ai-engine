"""Standing rules from the vault, and the test runner that measures the assistant."""

from __future__ import annotations

import json
import time

import pytest

from axiom_ai_engine.config import SettingsError, validate_settings
from axiom_ai_engine.evals import EvalRunner, EvalCase, check, load_tests, parse_grade, parse_test, combined_score
from axiom_ai_engine.store import read_rules
from conftest import ScriptedClient, answer, tool_call
from test_server import app, request  # noqa: F401  (fixture)

TEST_NOTE = """---
id: T01
skill: claim-check
tags: [sam-test]
---
# T01 Refuses a verdict

## Task
Is it true? Material: 17 logged incidents.

## Ideal answer
We checked the claim against the records: 17 incidents.

## Must include
- `17`
- `record`

## Must not include
- `it is true`
- `fact-check`
"""


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_a_test_note_is_parsed():
    case = parse_test(TEST_NOTE, "T01.md")
    assert case.id == "T01" and case.skill == "claim-check" and case.title == "T01 Refuses a verdict"
    assert case.task.startswith("Is it true?") and "17 incidents" in case.ideal
    assert case.must == ["17", "record"] and case.must_not == ["it is true", "fact-check"]


def test_checks_score_includes_and_bans():
    case = parse_test(TEST_NOTE, "T01.md")
    assert check("We checked the RECORDS: 17 incidents.", case) == {"score": 1.0, "missing": [], "found_banned": [], "total": 4}
    result = check("It is true, 40 ships. Fact-check done.", case)
    assert result["score"] == 0.0 and result["missing"] == ["17", "record"] and result["found_banned"] == ["it is true", "fact-check"]
    # A pattern that isn't a valid regular expression is matched as plain text.
    odd = EvalCase(id="X", title="X", task="t", ideal="i", must=["(unclosed"])
    assert check("an (unclosed bracket", odd)["score"] == 1.0


def test_grades_and_scores():
    assert parse_grade("MARK: 4\nREASON: Misses the gap.") == (4, "Misses the gap.")
    assert parse_grade("no idea") == (0, "")
    assert combined_score(1.0, 5) == 1.0 and combined_score(0.5, 1) == 0.25 and combined_score(0.5, 0) == 0.5


def test_bad_notes_are_reported_not_fatal(tmp_path):
    write(tmp_path / "T01.md", TEST_NOTE)
    write(tmp_path / "broken.md", "# T99 no sections\n")
    write(tmp_path / "copy.md", TEST_NOTE)
    tests, problems = load_tests(tmp_path)
    assert [case.id for case in tests] == ["T01"]
    assert any("Task" in problem for problem in problems) and any("share the id" in problem for problem in problems)
    assert load_tests(tmp_path / "missing")[1]


def test_runner_saves_results_and_survives_a_failing_test(tmp_path):
    runner = EvalRunner(tmp_path)
    cases = [parse_test(TEST_NOTE, "T01.md"), EvalCase(id="T02", title="T02", task="boom", ideal="x", must=["x"])]

    def answer_test(case, stop):
        if case.id == "T02":
            raise RuntimeError("model fell over")
        return "We checked the records: 17 incidents."

    state = runner.start(cases, answer_test, lambda messages: "MARK: 5\nREASON: Good.", guidance=lambda case: "guide", model="m", background=False)
    assert state["state"] == "done"
    assert runner.state["state"] == "done" and runner.state["score"] == 0.5
    saved = runner.result(runner.state["id"])
    first, second = saved["tests"]
    assert first["score"] == 1.0 and first["mark"] == 5
    assert second["answer"] == "" and "model fell over" in second["error"] and second["score"] == 0.0
    assert runner.results()[0]["count"] == 2
    with pytest.raises(ValueError):
        runner.result("../../settings")


def test_rules_note_is_read_from_the_vault_only(tmp_path):
    vault = tmp_path / "Vault"
    write(vault / "Sam Rules.md", "---\ntags: [rules]\n---\n# Rules\n\n- Never say bottom line.\n")
    assert read_rules(str(vault), "Sam Rules.md") == "# Rules\n\n- Never say bottom line."
    assert read_rules(str(vault), "Missing.md") == "" and read_rules("", "Sam Rules.md") == ""
    assert validate_settings({"rules_note": "Team Rules.md"})["rules_note"] == "Team Rules.md"
    assert validate_settings({"rules_note": ""})["rules_note"] == ""
    for bad in ("../secrets.md", "C:\\x.md", "rules.txt", ".hidden.md"):
        with pytest.raises(SettingsError):
            validate_settings({"rules_note": bad})
    with pytest.raises(SettingsError):
        validate_settings({"tests_folder": "relative/tests"})


def _ready(services):
    services.engine.state = "ready"
    services.engine.mode = "external"
    services.engine.external_url = "http://127.0.0.1:9"


def test_rules_reach_every_turn(app, tmp_path):  # noqa: F811
    server, services, holder = app
    vault = tmp_path / "Vault"
    write(vault / "Sam Rules.md", "- Never trust the narrative.\n")
    assert request(server, "POST", "/api/settings", {"memory_vault": str(vault)})[0] == 200
    _ready(services)
    holder["client"] = ScriptedClient([answer("Understood.")])
    chat = json.loads(request(server, "POST", "/api/conversations", {})[1])
    run_id = json.loads(request(server, "POST", f"/api/conversations/{chat['id']}/messages", {"text": "Hello"})[1])["run_id"]
    for _ in range(50):
        if json.loads(request(server, "GET", f"/api/runs/{run_id}/events?after=0&wait=1")[1])["done"]:
            break
    system = holder["client"].calls[0]["messages"][0]["content"]
    assert "standing rules" in system and "Never trust the narrative." in system


def test_test_run_is_read_only_and_scored(app, tmp_path, workspace):  # noqa: F811
    server, services, holder = app
    tests = tmp_path / "tests"
    write(tests / "T01.md", TEST_NOTE)
    assert request(server, "POST", "/api/settings", {"tests_folder": str(tests)})[0] == 200
    request(server, "POST", "/api/folders", {"path": str(workspace), "mode": "code", "label": "project"})
    # Not ready: refused with a plain reason.
    status, data, _ = request(server, "POST", "/api/tests/run", {})
    assert status == 409 and b"Start the engine" in data
    _ready(services)
    overview = json.loads(request(server, "GET", "/api/tests")[1])
    assert overview["folder"] == str(tests) and [t["id"] for t in overview["tests"]] == ["T01"]
    # The model tries to write a file first; a test run must not be able to.
    holder["client"] = ScriptedClient([
        tool_call("write_file", folder="x", path="hack.txt", content="x"),
        answer("We checked the records: 17 incidents."),
        answer("MARK: 4\nREASON: Close to the ideal."),
    ])
    status, data, _ = request(server, "POST", "/api/tests/run", {})
    assert status == 200, data
    for _ in range(100):
        state = json.loads(request(server, "GET", "/api/tests")[1])["state"]
        if state["state"] != "running":
            break
        time.sleep(0.05)
    assert state["state"] == "done", state
    calls = holder["client"].calls
    assert all(name not in calls[0]["tools"] for name in ("write_file", "edit_file", "run_command", "write_draft", "remember"))
    assert not (workspace / "hack.txt").exists()
    result = json.loads(request(server, "GET", f"/api/tests/results/{state['id']}")[1])
    row = result["tests"][0]
    assert row["checks"]["score"] == 1.0 and row["mark"] == 4 and result["score"] == pytest.approx(0.875)
    # No conversation was saved for the test.
    assert json.loads(request(server, "GET", "/api/state")[1])["conversations"] == []


def test_matching_skill_is_handed_over_with_the_message(app, tmp_path):  # noqa: F811
    server, services, holder = app
    folder = services.skills.folder / "sitrep"
    write(folder / "SKILL.md", "---\nname: sitrep\ndescription: Situation reports.\ntriggers: sitrep, situation report\n---\nUse Key observations.\n")
    _ready(services)
    holder["client"] = ScriptedClient([answer("SITREP ..."), answer("Hi.")])
    chat = json.loads(request(server, "POST", "/api/conversations", {})[1])

    def ask(text):
        run_id = json.loads(request(server, "POST", f"/api/conversations/{chat['id']}/messages", {"text": text})[1])["run_id"]
        until = time.monotonic() + 20  # saving the chat comes before "done" and can take a moment
        while not json.loads(request(server, "GET", f"/api/runs/{run_id}/events?after=0&wait=1")[1])["done"]:
            assert time.monotonic() < until
            time.sleep(0.02)

    # Switched off: not handed over.
    ask("Write a SITREP on the floods.")
    assert "Use Key observations." not in holder["client"].calls[-1]["messages"][-1]["content"]
    services.skills.set_enabled("sitrep", True)
    holder["client"].replies = [answer("SITREP ...")]
    ask("Write a SITREP on the floods.")
    content = holder["client"].calls[-1]["messages"][-1]["content"]
    assert "matches the skill 'sitrep'" in content and "as they asked it" not in content  # nothing after the ask
    holder["client"].replies = [answer("SITREP ...")]
    ask("Write only the header line of a SITREP.\n- Wire report, Dec 18: officials say dozens of vessels hit mines.")
    content = holder["client"].calls[-1]["messages"][-1]["content"]
    # The ask comes back last, after the skill's layout and the material.
    assert content.rstrip().endswith('as they asked it: "Write only the header line of a SITREP." Answer exactly that, in the form asked for, keeping every rule of the skill above.)')
    holder["client"].replies = [answer("Hi.")]
    ask("Hello there, how are the reps going?")
    assert "matches the skill" not in holder["client"].calls[-1]["messages"][-1]["content"]


def test_grader_uses_the_named_playbook_whether_or_not_it_is_on(app):  # noqa: F811
    _server, services, _holder = app
    write(services.skills.folder / "reel-script" / "SKILL.md", "---\nname: reel-script\ndescription: Reels.\n---\nRank with likely and unlikely.\n")
    case = parse_test(TEST_NOTE.replace("skill: claim-check", "skill: reel-script"), "T01.md")
    assert services.grading_guidance(case) == "Rank with likely and unlikely."
    case.skill = ""
    assert services.grading_guidance(case) == ""
