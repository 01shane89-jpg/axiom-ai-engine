from __future__ import annotations

import json

import pytest

from axiom_ai_engine.agents import Run, run_turn
from axiom_ai_engine.mathtext import CalcError, calculate, plain_maths
from conftest import ScriptedClient, answer, make_team, tool_call


def test_latex_maths_shows_as_plain_symbols():
    said = "To solve the equation $12352123 \\times 2348 \\times Y = ?$, we need the value of $Y$."
    assert plain_maths(said) == "To solve the equation 12352123 × 2348 × Y = ?, we need the value of Y."
    assert plain_maths("Area is $\\frac{a+b}{2}$, and $x^2 + 1 \\geq 1$.") == "Area is (a+b)/2, and x^2 + 1 ≥ 1."
    assert plain_maths("\\[ E = mc^2 \\]") == "E = mc^2"


def test_money_and_code_stay_as_written():
    assert plain_maths("It costs $5 and $10 in total.") == "It costs $5 and $10 in total."
    assert plain_maths("between $3 and $4 = good") == "between $3 and $4 = good"
    code = "Set `$HOME` first:\n```\necho $x \\times $y\n```"
    assert plain_maths(code) == code


def test_calculate_is_exact_and_refuses_anything_but_arithmetic():
    assert calculate("12352123 * 2348") == "29,002,784,804"
    assert calculate("12352123 x 2348") == "29,002,784,804"
    assert calculate("10 / 4") == "2.5" and calculate("(1+2)*3") == "9"
    for bad in ("__import__('os').system('x')", "Y * 3", "1/0", "9**9**9", "open('a')"):
        with pytest.raises(CalcError):
            calculate(bad)


def test_sam_works_out_the_known_part_and_the_page_gets_plain_maths(parts):
    client = ScriptedClient([
        tool_call("calculate", expression="12352123 * 2348"),
        answer("$12352123 \\times 2348 = 29,002,784,804$, so the answer is $29,002,784,804 \\times Y$."),
    ])
    run = Run("c000000000000")
    run_turn(make_team(parts, client), run, [], "12352123 x 2348 x Y =?", lambda finished, history: None)
    step = next(event for event in run.events if event["type"] == "step")
    assert step["ok"] and "29,002,784,804" in step["summary"]
    assert "29,002,784,804" in json.dumps(client.calls[1]["messages"][-1])
    assert run.final == "12352123 × 2348 = 29,002,784,804, so the answer is 29,002,784,804 × Y."
    assert next(event for event in run.events if event["type"] == "final")["text"] == run.final
