"""Compare coding-bench results, to see whether a skill is what made the difference.

Three sides, at least two runs each, all on the same sealed tasks:

    --none     nothing given. Run one BEFORE the skill runs and one AFTER them: the later one is
               the skill taken away again, and it shows whether anything else drifted meanwhile.
    --example  a plain past fix given. If that does as well, writing a skill wasn't worth it.
    --skill    the skill given.

    python -m axiom_ai_engine.benchcompare --none a1.json a2.json --skill s1.json s2.json [--example e1.json e2.json]

A skill counts as helping only when its worst run beats the best run without it, and the gain is
unlikely to be luck. For the luck, each task counts once however often it ran, because running a
task again doesn't make it a new one: tasks solved more often with the skill are weighed against
tasks solved less often (exact sign test, one-sided). Results with a different setup are refused.
"""

from __future__ import annotations

import argparse
import json
from math import comb
from pathlib import Path
from statistics import median
from typing import Any

LUCK = 0.05
NAMES = {"engine": "program", "tasks": "tasks", "rules": "rules", "context": "memory size", "max_seconds": "time limit",
         "max_steps": "step limit", "temperature": "temperature", "max_output_tokens": "answer length", "sampling": "sampler settings", "thinking": "thinking", "model": "model", "model_url": "computer"}


def chance(better: int, worse: int) -> float:
    """How often luck alone would give at least this many better tasks out of those that changed."""
    changed = better + worse
    return sum(comb(changed, count) for count in range(better, changed + 1)) / 2 ** changed


def same_setup(results: list[dict[str, Any]]) -> None:
    setups = []
    for result in results:
        if not result.get("setup"):
            raise ValueError("A result has no record of its setup. It is from before the bench saved one, so it can't be compared.")
        setups.append({**result["setup"], "model": result.get("model"), "model_url": result.get("model_url")})
    changed = [name for key, name in NAMES.items() if len({json.dumps(setup.get(key)) for setup in setups}) > 1]
    if changed:
        raise ValueError(f"These results can't be compared. Not the same: {', '.join(changed)}.")


def check_sides(none: list[dict[str, Any]], example: list[dict[str, Any]], skill: list[dict[str, Any]]) -> None:
    if len(none) < 2 or len(skill) < 2 or len(example) == 1:
        raise ValueError("Each side needs at least two runs.")
    times = [result.get("time") for result in none + example + skill]
    if len(set(times)) != len(times):
        raise ValueError("The same result was given twice.")
    for side, name, wanted in ((none, "none", set()), (example, "example", {"examples"}), (skill, "skill", None)):
        for result in side:
            kinds = {kind for kind, items in (result.get("given") or {}).items() if items}
            fits = bool(kinds) and "examples" not in kinds if wanted is None else kinds == wanted
            if not fits:
                raise ValueError(f"A result under --{name} was given something else ({', '.join(sorted(kinds)) or 'nothing'}).")
        if len({json.dumps(result.get("given"), sort_keys=True) for result in side}) > 1:
            raise ValueError(f"The runs under --{name} weren't all given the same thing.")


def passes(side: list[dict[str, Any]]) -> dict[str, float]:
    """Share of runs that solved each task."""
    rows: dict[str, list[bool]] = {}
    for result in side:
        for record in result["results"]:
            if record.get("skipped"):
                continue
            if "passed" not in record:
                raise ValueError(f"Task {record.get('id')} broke in one run, so this comparison doesn't count. Run it again.")
            rows.setdefault(record["id"], []).append(bool(record["passed"]))
    if not rows or any(len(marks) != len(side) for marks in rows.values()):
        raise ValueError("The runs don't hold the same tasks.")
    return {task: sum(marks) / len(marks) for task, marks in rows.items()}


def versus(new: list[dict[str, Any]], old: list[dict[str, Any]]) -> dict[str, Any]:
    now, before = passes(new), passes(old)
    if set(now) != set(before):
        raise ValueError("The runs don't hold the same tasks.")
    better = sum(1 for task in now if now[task] > before[task])
    worse = sum(1 for task in now if now[task] < before[task])
    clear = min(result["passed"] for result in new) > max(result["passed"] for result in old)
    luck = chance(better, worse)
    return {"better": better, "worse": worse, "same": len(now) - better - worse, "luck": round(luck, 4),
            "every_run_ahead": clear, "helps": clear and luck < LUCK}


def seconds(side: list[dict[str, Any]]) -> float:
    return median(record.get("seconds", 0) for result in side for record in result["results"] if "passed" in record)


def compare(none: list[dict[str, Any]], skill: list[dict[str, Any]], example: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    example = example or []
    check_sides(none, example, skill)
    same_setup(none + example + skill)
    sides = {"none": none, "example": example, "skill": skill}
    report: dict[str, Any] = {"tasks": len(passes(none)), "passed": {name: [result["passed"] for result in side] for name, side in sides.items() if side},
                              "median_seconds": {name: seconds(side) for name, side in sides.items() if side},
                              "skill_vs_none": versus(skill, none)}
    if example:
        report["example_vs_none"] = versus(example, none)
        report["skill_vs_example"] = versus(skill, example)
    starts = sorted(result["time"] for result in skill)
    times = [result["time"] for result in none]
    report["taken_away_again"] = min(times) < starts[0] and max(times) > starts[-1]
    report["verdict"] = verdict(report)
    return report


def verdict(report: dict[str, Any]) -> str:
    skill = report["skill_vs_none"]
    if not skill["helps"]:
        if skill["better"] > skill["worse"]:
            return "Not shown. More tasks went better than worse, but it could be luck."
        return "No gain from the skill."
    if not report["taken_away_again"]:
        return "The skill side is ahead. Run the tasks once more without it, after the skill runs, to show that the skill is the cause."
    if "example_vs_none" not in report:
        return "The skill helps. Not compared with a plain past fix."
    if report["skill_vs_example"]["helps"]:
        return "The skill helps, and more than a plain past fix does."
    return "The skill helps, but it isn't shown to beat a plain past fix."


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m axiom_ai_engine.benchcompare", description="See whether a skill made the difference on the coding bench.")
    parser.add_argument("--none", nargs="+", required=True, help="Results with nothing given, one from before the skill runs and one from after.")
    parser.add_argument("--skill", nargs="+", required=True, help="Results with the skill or lesson given.")
    parser.add_argument("--example", nargs="+", default=[], help="Results with a plain past fix given.")
    args = parser.parse_args(argv)
    try:
        none, skill, example = ([json.loads(Path(path).read_text(encoding="utf-8")) for path in side] for side in (args.none, args.skill, args.example))
        report = compare(none, skill, example)
    except (OSError, ValueError, KeyError) as problem:
        print(problem if not isinstance(problem, KeyError) else f"A result file has no {problem}.")
        return 2
    print(json.dumps(report, indent=2))
    print(report["verdict"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
