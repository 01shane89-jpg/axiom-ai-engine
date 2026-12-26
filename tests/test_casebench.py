"""Worked cases: what is scored, what the coaches see, what stays sealed."""

from __future__ import annotations

import json

import pytest

from axiom_ai_engine import casebench
from axiom_ai_engine.evals import load_tests
from axiom_ai_engine.room import held_out_lines
from conftest import ScriptedClient, answer

NOTE = """---
id: {id}
---
# {id} The bridge

## Task
Shared instructions that every case of this kind starts with, word for word.
Document for {id}: the roads agency closed the bridge at six in the morning.

## Ideal answer
The agency's own order is the only source for {id}.

## Must include
- `^SOURCES: 1$`
- `^RESULT: ONE SOURCE$`
"""
RIGHT, WRONG = "SOURCES: 1\nRESULT: ONE SOURCE", "SOURCES: 2\nRESULT: ONE SOURCE"


@pytest.fixture
def bench(tmp_path, monkeypatch):
    cases = tmp_path / "cases"
    cases.mkdir()
    for name in ("C1", "C2"):
        (cases / f"{name}.md").write_text(NOTE.format(id=name), encoding="utf-8")
    (tmp_path / "claim-check.md").write_text("---\nname: claim-check\n---\nTrace each claim.\n", encoding="utf-8")
    (tmp_path / "lesson.md").write_text("---\nname: lesson-1a2b3c4d\nkind: lesson\n---\nCount the origin once.\n", encoding="utf-8")

    def run(replies, *extra):
        client = ScriptedClient([answer(text) for text in replies])
        monkeypatch.setattr("axiom_ai_engine.llm.ChatClient", lambda *a, **k: client)
        out = tmp_path / f"out{len(list(tmp_path.glob('out*')))}"
        out.mkdir()
        code = casebench.main(["--cases", str(cases), "--playbook", str(tmp_path / "claim-check.md"), "--model-url", "http://127.0.0.1:1", "--out", str(out), *extra])
        saved = next(out.glob("casebench-*.json"))
        return code, saved, client

    run.folder = tmp_path
    return run


def test_she_gets_the_playbook_and_is_scored_on_plain_checks(bench):
    code, saved, client = bench([RIGHT, WRONG])
    result = json.loads(saved.read_text(encoding="utf-8"))
    assert code == 0
    assert result["runs"][0]["score"] == 0.75 and result["runs"][0]["all_right"] == 1
    sent = json.dumps(client.calls[0]["messages"])
    assert "Trace each claim." in sent
    assert "only source for C1" not in sent  # the right answer never reaches her


def test_a_sealed_run_keeps_no_answer_and_no_case_name(bench, capsys):
    _code, saved, _client = bench([RIGHT, WRONG], "--sealed")
    text = saved.read_text(encoding="utf-8") + capsys.readouterr().out
    assert "ONE SOURCE" not in text and "C1" not in text and "bridge" not in text
    with pytest.raises(SystemExit):
        bench([RIGHT, WRONG], "--sealed", "--review", str(bench.folder / "r.md"))


def test_the_coaches_pack_has_her_answers_but_not_the_right_ones(bench):
    pack = bench.folder / "review.md"
    bench([RIGHT, WRONG], "--review", str(pack))
    text = pack.read_text(encoding="utf-8")
    assert "SOURCES: 2" in text and "Document for C2" in text and "only source for" not in text and "^SOURCES" not in text


def test_a_case_without_an_answer_is_counted_as_one(bench):
    _code, saved, _client = bench([RIGHT, ""], "--sealed")
    assert json.loads(saved.read_text(encoding="utf-8"))["runs"][0]["errors"] == 1


def test_the_room_guards_a_cases_own_text_but_not_the_shared_instructions(tmp_path):
    for name in ("C1", "C2", "C3"):
        (tmp_path / f"{name}.md").write_text(NOTE.format(id=name), encoding="utf-8")
    lines = held_out_lines(load_tests(tmp_path)[0])
    assert any("document for c1" in line for line in lines) and not any("shared instructions" in line for line in lines)


def test_the_apps_room_refuses_sealed_cases(home):
    from axiom_ai_engine.room import RoomError
    from axiom_ai_engine.server import Services

    sealed = home / "tests" / "sealed"
    sealed.mkdir(parents=True)
    (sealed / "C1.md").write_text(NOTE.format(id="C1"), encoding="utf-8")
    services = Services(home)
    try:
        assert not services.tests_overview()["tests"]  # the daily check doesn't run them
        with pytest.raises(RoomError, match="held-out"):
            services.room.send(services.room.create()["id"], "Document for C1: the roads agency closed the bridge at six in the morning.", ["sam"])
    finally:
        services.remote.stop()


def test_lessons_are_tried_beside_runs_without_them_and_reach_her_as_in_a_chat(bench):
    lesson = ("--lesson", str(bench.folder / "lesson.md"), "--sealed", "--runs", "2")
    _code, saved, client = bench([RIGHT, WRONG, RIGHT, RIGHT] * 2, *lesson)
    result = json.loads(saved.read_text(encoding="utf-8"))
    assert result["verdict"] == {"keep": True, "gain": 0.25} and result["lessons"] == ["lesson-1a2b3c4d"]
    given = ["(Lessons from earlier jobs like this one, approved by the person. Follow each one that fits:)\\n- Count the origin once." in json.dumps(call["messages"]) for call in client.calls]
    assert given == [False, False, True, True] * 2
    # One coached run that is no better than a run without: not kept.
    _code, saved, _client = bench([RIGHT, WRONG, RIGHT, RIGHT, RIGHT, WRONG, RIGHT, WRONG], *lesson)
    assert json.loads(saved.read_text(encoding="utf-8"))["verdict"]["keep"] is False


def test_too_few_runs_or_a_missing_answer_give_no_verdict(bench):
    lesson = ("--lesson", str(bench.folder / "lesson.md"))
    for replies, runs in (([RIGHT, WRONG, RIGHT, RIGHT], "1"), ([RIGHT, WRONG, RIGHT, ""] + [RIGHT] * 4, "2")):
        _code, saved, _client = bench(replies, "--runs", runs, *lesson)
        assert "keep" not in json.loads(saved.read_text(encoding="utf-8"))["verdict"]
