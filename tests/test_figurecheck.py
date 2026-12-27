from __future__ import annotations

from conftest import ScriptedClient, answer, make_team

from axiom_ai_engine.agents import Run, run_turn
from axiom_ai_engine.figurecheck import figures, note, unsourced
from axiom_ai_engine.skills import SkillLibrary


def test_figures_are_numbers_with_two_digits_decimals_or_percentages():
    assert figures("In 2019, 37% of 1,200 ships (4.5 a day) used 3 ports; 37% again.") == ["2019", "37%", "1,200", "4.5"]
    assert figures("Three reasons, step 2, version v12, and ab3.") == []


def test_a_figure_counts_as_sourced_when_any_source_has_it_in_any_comma_or_percent_form():
    sources = ["There were 1200 ships in 2019; 37 percent were flagged."]
    assert unsourced("About 1,200 ships, 37% of them, rose 12.5% since 2019.", sources) == ["12.5%"]
    assert unsourced("No figures here.", sources) == []
    assert "12.5%" in note(["12.5%"]) and "check before using it" in note(["12.5%"])
    assert note([str(n) for n in range(10, 20)]).endswith("check before using them.") and "and 2 more" in note([str(n) for n in range(10, 20)])


def writing_library(home, on: bool) -> SkillLibrary:
    library = SkillLibrary(home)
    folder = home / "skills" / "report-writing"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: report-writing\ndescription: Write a report section.\ntriggers: write a report\n"
        + ("figure_check: on\n" if on else "") + "---\nWrite it.\n",
        encoding="utf-8",
    )
    library.set_enabled("report-writing", True)
    return library


def run_writing(parts, home, on: bool, reply: str) -> tuple[Run, dict]:
    library = writing_library(home, on)
    assert next(skill for skill in library.list() if skill.name == "report-writing").figure_check is on
    team = make_team(parts, ScriptedClient([answer(reply)]))
    team.skills = library
    run = Run("c000000000001")
    saved: dict = {}
    run_turn(team, run, [], "Write a report on port traffic. Last year 1,200 ships called.", lambda finished, items: saved.update(history=items),
             skills=[("report-writing", "Write it.")])
    return run, saved


def test_a_writing_skill_with_the_check_lists_figures_that_came_from_nowhere(parts, home):
    run, saved = run_writing(parts, home, True, "Traffic reached 1,200 ships, up 18% on the year before.")
    assert run.final == ("Traffic reached 1,200 ships, up 18% on the year before.\n\n"
                         "Unverified: I found no source for 18% in anything I was given or read, so check before using it.")
    assert saved["history"][-1]["content"] == run.final
    events = [event for event in run.events if event.get("tool") == "check_figures"]
    assert len(events) == 1 and "1 with no source" in events[0]["summary"]


def test_without_the_check_or_with_every_figure_sourced_the_answer_is_unchanged(parts, home, tmp_path):
    run, _ = run_writing(parts, home, False, "Traffic reached 1,200 ships, up 18% on the year before.")
    assert run.final == "Traffic reached 1,200 ships, up 18% on the year before."
    other = tmp_path / "other-home"
    other.mkdir()
    run, _ = run_writing(parts, other, True, "Traffic reached 1,200 ships last year.")
    assert run.final == "Traffic reached 1,200 ships last year."
