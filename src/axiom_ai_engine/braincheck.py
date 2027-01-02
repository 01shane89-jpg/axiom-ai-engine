"""Does searching by words and meaning beat today's word search? Counts only, no text.

    python -m axiom_ai_engine.braincheck QUESTIONS.jsonl --vault FOLDER --model FOLDER --gate 0.84

Each line of the questions file is one of:
    {"ask": "...", "needs": [{"path": "notes/harbour.md", "has": "seven to two"}]}   every passage the answer needs
    {"ask": "how was your day?", "needs": []}                                        small talk: nothing should come

A needed passage counts as found when one of the top 5 is from that file and holds those words.
Two things are measured, each for today's search and for the new one:
- found: questions with EVERY needed passage in the top 5 (the search Sam asks for herself).
- pulled: small-talk lines that bring in any passage (the automatic search: two shared words, or a
  meaning score of at least --gate).

Pick the gate on practice questions, then run a sealed set once. It works in a folder of its own
(--work), never in Sam's, and reads the vault without changing it. The pass mark is fixed in the
plan: found +10 points, pulled no higher than today.
"""

from __future__ import annotations

import argparse
import json
import random
import tempfile
import time
from pathlib import Path
from typing import Any

from .brain import FileIndex
from .folders import FolderRegistry
from .shadow import Searcher, merge

TOP = 5
GAIN = 10.0


def load(path: Path) -> list[dict[str, Any]]:
    cases = []
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
            assert isinstance(case["ask"], str) and case["ask"].strip()
            assert isinstance(case["needs"], list) and all(isinstance(n["path"], str) and isinstance(n["has"], str) and n["has"] for n in case["needs"])
        except (ValueError, KeyError, TypeError, AssertionError) as error:
            raise SystemExit(f"Line {number} of the questions file is not a question.") from error
        cases.append(case)
    return cases


def spread(gains: list[int], seed: int = 1) -> tuple[float, float]:
    """95 percent range of the mean gain, in points, by drawing the questions again 2,000 times."""
    draw = random.Random(seed)
    means = sorted(sum(draw.choices(gains, k=len(gains))) / len(gains) * 100 for _ in range(2000))
    return round(means[49], 1), round(means[1949], 1)


def check(searcher: Searcher, cases: list[dict[str, Any]], gate: float) -> dict[str, Any]:
    texts: dict[tuple[str, str], dict[str, str]] = {}

    def holds(places: dict[str, tuple[str, str, str]], unit: str, need: dict[str, str]) -> bool:
        folder, path, lines = places[unit]
        if path != need["path"]:
            return False
        if (folder, path) not in texts:
            texts[folder, path] = {f"{a}-{b}": text for a, b, text in searcher.brain.stored_passages(folder, path)}
        return " ".join(need["has"].lower().split()) in " ".join(texts[folder, path].get(lines, "").lower().split())

    asked = [case for case in cases if case["needs"]]
    talk = [case for case in cases if not case["needs"]]
    lost = 0
    found: dict[str, list[int]] = {"today": [], "both": []}
    took = []
    for case in asked:
        began = time.perf_counter()
        result = searcher.compare(case["ask"])
        took.append((time.perf_counter() - began) * 1000)
        places = {unit: place for place, unit in result["places"].items()}
        lost += any(not any(holds(places, unit, need) for unit in places if places[unit][1] == need["path"]) for need in case["needs"])
        for name, units in (("today", result["words"][:TOP]), ("both", result["both"][:TOP])):
            found[name].append(int(all(any(holds(places, unit, need) for unit in units) for need in case["needs"])))
    pulled = {"today": 0, "both": 0}
    for case in talk:
        result = searcher.compare(case["ask"], gate=gate, min_terms=2)
        pulled["today"] += bool(result["words"])
        pulled["both"] += bool(merge([result["words"], [key for key, _score in result["meaning"]]], TOP))
    gains = [b - a for a, b in zip(found["today"], found["both"])]
    gain = round(sum(gains) / len(gains) * 100, 1) if gains else 0.0
    return {
        "questions": len(asked), "small_talk": len(talk), "needs_not_in_index": lost,
        "found_percent": {name: round(sum(hits) / len(hits) * 100, 1) if hits else 0.0 for name, hits in found.items()},
        "gain_points": gain, "gain_range": spread(gains) if gains else (0.0, 0.0), "pulled": pulled, "gate": gate,
        "ms_median": round(sorted(took)[len(took) // 2], 1) if took else 0.0,
        "pass": bool(gains) and bool(talk) and not lost and gain >= GAIN and pulled["both"] <= pulled["today"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m axiom_ai_engine.braincheck", description=__doc__.split("\n")[0])
    parser.add_argument("questions", type=Path)
    parser.add_argument("--vault", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--gate", type=float, action="append", required=True, help="May be given more than once, on practice questions.")
    parser.add_argument("--work", type=Path, help="A folder to keep the index in between runs (default: a temporary one).")
    args = parser.parse_args(argv)
    cases = load(args.questions)
    if not args.vault.is_dir():
        raise SystemExit("The vault folder is not there.")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
        home = args.work or Path(temporary)
        brain = FileIndex(home, FolderRegistry(home), lambda: str(args.vault.resolve()))
        brain.refresh_all()
        searcher = Searcher(home, brain)
        searcher.use_model(str(args.model.resolve()))
        if searcher.embedder is None:
            raise SystemExit(searcher.model_problem)
        searcher.sync()
        searcher.embed()
        for gate in args.gate:
            print(json.dumps(check(searcher, cases, gate)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
