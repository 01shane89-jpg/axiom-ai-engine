"""Whether a skill made the difference: what counts, and what is refused."""
import json

import pytest

from axiom_ai_engine.benchcompare import chance, compare, main

SETUP = {"engine": "e1", "tasks": "t1", "rules": "", "context": 32768, "max_seconds": 600, "max_steps": 59, "temperature": 0.2, "max_output_tokens": 4096}
NOTHING = {"skills": [], "lessons": [], "examples": []}
SKILL = {**NOTHING, "skills": [{"name": "write-the-missing-name", "digest": "s1"}]}
EXAMPLE = {**NOTHING, "examples": ["x1"]}


def result(hour, solved, given=NOTHING, total=20, **setup):
    return {"time": f"2027-01-01T{hour:02d}:00:00+00:00", "model": "9b", "model_url": "http://nitro", "setup": {**SETUP, **setup}, "given": given,
            "passed": solved, "results": [{"id": f"t{n}", "passed": n < solved, "seconds": 100 + n} for n in range(total)]}


def test_a_skill_that_works_and_stops_working_when_taken_away():
    report = compare([result(1, 6), result(8, 7)], [result(4, 14, SKILL), result(5, 15, SKILL)], [result(2, 7, EXAMPLE), result(3, 8, EXAMPLE)])
    assert report["skill_vs_none"]["helps"] and report["skill_vs_example"]["helps"] and report["taken_away_again"]
    assert not report["example_vs_none"]["helps"]
    assert report["verdict"] == "The skill helps, and more than a plain past fix does."


def test_a_past_fix_that_does_as_well_is_said():
    report = compare([result(1, 6), result(8, 7)], [result(4, 14, SKILL), result(5, 15, SKILL)], [result(2, 14, EXAMPLE), result(3, 15, EXAMPLE)])
    assert report["verdict"] == "The skill helps, but it isn't shown to beat a plain past fix."


def test_nothing_is_claimed_before_the_skill_was_taken_away_again():
    report = compare([result(1, 6), result(2, 7)], [result(4, 14, SKILL), result(5, 15, SKILL)])
    assert report["skill_vs_none"]["helps"] and "once more without it" in report["verdict"]


def test_a_small_set_cannot_prove_a_small_gain():
    # 3 more of 9 in every run looks good, but three tasks going one way is 1 in 8 by luck.
    report = compare([result(1, 2, total=9), result(8, 2, total=9)], [result(4, 5, SKILL, total=9), result(5, 5, SKILL, total=9)])
    assert report["skill_vs_none"]["every_run_ahead"] and report["skill_vs_none"]["luck"] == 0.125
    assert report["verdict"].startswith("Not shown")
    assert compare([result(1, 5), result(8, 6)], [result(4, 5, SKILL), result(5, 5, SKILL)])["verdict"] == "No gain from the skill."


def test_repeats_do_not_count_as_new_tasks():
    few = compare([result(1, 2), result(8, 2)], [result(4, 6, SKILL), result(5, 6, SKILL)])
    many = compare([result(h, 2) for h in (1, 2, 8, 9)], [result(h, 6, SKILL) for h in (4, 5, 6, 7)])
    assert few["skill_vs_none"]["luck"] == many["skill_vs_none"]["luck"] == chance(4, 0) == 0.0625


@pytest.mark.parametrize("none, skill, why", [
    ([result(1, 2), result(8, 2)], [result(4, 6, SKILL, context=16384), result(5, 6, SKILL)], "memory size"),
    ([result(1, 2, engine="e2"), result(8, 2)], [result(4, 6, SKILL), result(5, 6, SKILL)], "program"),
    ([result(1, 2), result(8, 2)], [result(4, 6, SKILL)], "at least two runs"),
    ([result(1, 2), result(1, 2)], [result(4, 6, SKILL), result(5, 6, SKILL)], "given twice"),
    ([result(1, 2), result(8, 2, SKILL)], [result(4, 6, SKILL), result(5, 6, SKILL)], "--none was given something else"),
    ([result(1, 2), result(8, 2)], [result(4, 6), result(5, 6, SKILL)], "--skill was given something else"),
    ([{**result(1, 2), "setup": None}, result(8, 2)], [result(4, 6, SKILL), result(5, 6, SKILL)], "no record of its setup"),
])
def test_results_that_differ_in_anything_else_are_refused(none, skill, why):
    with pytest.raises(ValueError, match=why):
        compare(none, skill)


def test_a_task_that_broke_spoils_the_comparison():
    broken = result(4, 6, SKILL)
    broken["results"][3] = {"id": "t3", "error": "RuntimeError"}
    with pytest.raises(ValueError, match="t3 broke"):
        compare([result(1, 2), result(8, 2)], [broken, result(5, 6, SKILL)])


def test_the_command_reads_files_and_explains_a_refusal(tmp_path, capsys):
    paths = []
    for number, item in enumerate((result(1, 2), result(8, 2), result(4, 14, SKILL), result(5, 14, SKILL))):
        paths.append(str(tmp_path / f"{number}.json"))
        (tmp_path / f"{number}.json").write_text(json.dumps(item), encoding="utf-8")
    assert main(["--none", *paths[:2], "--skill", *paths[2:]]) == 0
    assert "The skill helps" in capsys.readouterr().out
    assert main(["--none", paths[0], paths[0], "--skill", *paths[2:]]) == 2
    assert "given twice" in capsys.readouterr().out
