"""Case bench: measure Sam on worked cases, so coaching can be judged by a score.

A case is a test note (evals.py). Only its plain checks count here: no model gives a mark, so
an answer is right or wrong whoever coached her. Each case is a fresh chat in an empty home
with the playbook and the rules note given on the command line, and nothing else: no vault,
no memory, no chats. Her real playbooks and settings are never touched.

    python -m axiom_ai_engine.casebench --cases practice --playbook claim-check/SKILL.md
        --model-url http://192.168.1.50:8080 --key-file <model_key> --review review.md
    python -m axiom_ai_engine.casebench --cases <tests folder>/sealed --sealed --runs 3 --label coached
        --lesson skills/lesson-1a2b3c4d/SKILL.md ...

With --lesson every run is done twice, without the lessons and then with them, so both sides
have the same model, computer and program. The lessons reach her as they do in a real chat.
They are worth keeping only if every run with them beats every run without, and the average
rises by at least MARGIN.

--review writes her answers with the cases but without the right answers, for coaches to read.
--sealed keeps only totals: no answer, no case name. A case that people or models have
discussed can't measure anything afterwards.

Each result carries digests of the cases, the playbook with the rules, and this program, so
two results are only compared when nothing but the thing being tested changed. Nothing leaves
the computer except the model calls.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .evals import EvalCase, check, load_tests
from .skills import MAX_LESSONS_A_TURN, parse_skill

MARGIN = 0.05


def digest(*texts: str) -> str:
    return hashlib.sha256("\0".join(texts).encode("utf-8")).hexdigest()[:16]


def read_skill(path: str) -> tuple[str, str]:
    """(name, instructions) of a SKILL.md, which is what a chat gets when the skill fits."""
    header, body = parse_skill(Path(path).read_text(encoding="utf-8"))
    if not body:
        raise ValueError(f"{path} has no instructions in it.")
    return header.get("name") or Path(path).resolve().parent.name, body


def run_once(cases: list[EvalCase], ask: Callable[[EvalCase], str]) -> list[dict[str, Any]]:
    rows = []
    for case in cases:
        started = time.monotonic()
        error, reply = "", ""
        try:
            reply = ask(case)
        except Exception as problem:  # noqa: BLE001 - one broken case must not end the run
            error = f"{type(problem).__name__}: {str(problem)[:200]}"
        if not reply and not error:
            error = "No answer."
        rows.append({"id": case.id, "title": case.title, "answer": reply, "error": error,
                     "seconds": round(time.monotonic() - started, 1), "checks": check(reply, case)})
    return rows


def totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {"score": round(sum(row["checks"]["score"] for row in rows) / len(rows), 3),
            "all_right": sum(1 for row in rows if row["checks"]["score"] == 1.0),
            "cases": len(rows), "errors": sum(1 for row in rows if row["error"]),
            "seconds": round(sum(row["seconds"] for row in rows), 1)}


def verdict(without: list[dict[str, Any]], coached: list[dict[str, Any]]) -> dict[str, Any]:
    """Whether the lessons are worth keeping, or why these runs can't say."""
    if len(without) < 2 or len(coached) < 2:
        return {"why": "It takes at least two runs of each to tell."}
    if any(run["errors"] for run in [*without, *coached]):
        return {"why": "Some cases got no answer, so this doesn't count. Run it again."}
    old, new = ([run["score"] for run in runs] for runs in (without, coached))
    gain = round(sum(new) / len(new) - sum(old) / len(old), 3)
    return {"keep": min(new) > max(old) and gain >= MARGIN, "gain": gain}


def engine_digest() -> str:
    folder = Path(__file__).resolve().parent
    return digest(*(path.read_text(encoding="utf-8") for path in sorted(folder.glob("*.py"))))


def review_pack(cases: list[EvalCase], rows: list[dict[str, Any]]) -> str:
    """Every case with her answer. The right answers stay out, so a coach has to work from the documents."""
    parts = ["# Cases and the assistant's answers\n\nThe cases are made up. Nothing here says which answers are right."]
    for case, row in zip(cases, rows):
        parts.append(f"## {case.title}\n\n{case.task}\n\n### Her answer\n\n{row['answer'] or '(no answer)'}")
    return "\n\n".join(parts) + "\n"


def make_ask(args: argparse.Namespace, home: Path, playbook: tuple[str, str], rules: str) -> tuple[Callable[..., str], Callable[[], None]]:
    from .agents import Run, run_turn
    from .config import DEFAULT_SETTINGS
    from .llm import ChatClient
    from .server import Services
    from .agents import rules_block

    key = Path(args.key_file).read_text(encoding="utf-8").strip() if args.key_file else ""
    settings = {**DEFAULT_SETTINGS, "context_size": args.context, "memory_vault": "", "rules_note": ""}
    client = ChatClient(args.model_url, args.model or "local", temperature=settings["temperature"], max_tokens=settings["max_output_tokens"],
                        api_key=key, remote=not args.model_url.startswith(("http://127.", "http://localhost")))
    services = Services(home, client_factory=lambda url, model, s: client)

    def ask(case: EvalCase, lessons: list[tuple[str, str]]) -> str:
        team = services.make_team(client, settings, None, read_only=True, screen=False)
        run = Run("case")
        run.request_approval = lambda request, agent: "deny"  # type: ignore[method-assign]
        worker = threading.Thread(target=run_turn, args=(team, run, [], case.task, lambda finished, history: None),
                                  kwargs={"memory": rules_block(rules), "skills": [playbook], "lessons": lessons}, daemon=True)
        worker.start()
        worker.join(args.max_seconds)
        if worker.is_alive():
            run.stop.set()
            worker.join(30)
            raise TimeoutError(f"No answer within {args.max_seconds} seconds.")
        return run.final

    return ask, services.remote.stop


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m axiom_ai_engine.casebench", description="Measure Sam on worked cases.")
    parser.add_argument("--cases", required=True, help="Folder of test notes.")
    parser.add_argument("--playbook", required=True, help="The SKILL.md she works from.")
    parser.add_argument("--lesson", action="append", default=[], help="A lesson's SKILL.md. Runs everything without and with the lessons.")
    parser.add_argument("--rules", default="", help="Her rules note.")
    parser.add_argument("--model-url", required=True)
    parser.add_argument("--model", default="")
    parser.add_argument("--key-file", default="")
    parser.add_argument("--context", type=int, default=16384)
    parser.add_argument("--max-seconds", type=int, default=300)
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--label", default="run")
    parser.add_argument("--sealed", action="store_true", help="Keep totals only.")
    parser.add_argument("--review", default="", help="Write her first run here for the coaches, without the right answers.")
    parser.add_argument("--out", default=".")
    args = parser.parse_args(argv)
    if args.sealed and args.review:
        parser.error("Sealed cases can't be written out for review.")
    if len(args.lesson) > MAX_LESSONS_A_TURN:
        parser.error(f"At most {MAX_LESSONS_A_TURN} lessons: a question never gets more than that.")
    if args.runs < 1:
        parser.error("--runs has to be 1 or more.")

    cases, problems = load_tests(Path(args.cases))
    if problems or not cases:
        # A sealed case's file name can give it away, so only the count is printed.
        print(f"{len(problems)} case(s) can't be used." if args.sealed else "\n".join(problems) or "There are no cases in that folder.")
        return 2
    playbook = read_skill(args.playbook)
    lessons = [read_skill(path) for path in args.lesson]
    rules = Path(args.rules).read_text(encoding="utf-8") if args.rules else ""

    home = Path(tempfile.mkdtemp(prefix="casebench-"))
    close: Callable[[], None] = lambda: None
    runs: list[dict[str, Any]] = []
    coached: list[dict[str, Any]] = []
    try:
        ask, close = make_ask(args, home, playbook, rules)
        for number in range(1, args.runs + 1):
            for given, kept in (([], runs), (lessons, coached)) if lessons else (([], runs),):
                rows = run_once(cases, lambda case: ask(case, given))
                total = totals(rows)
                print(f"Run {number}{' with lessons' if given else ''}: {total['score']:.3f}, {total['all_right']} of {total['cases']} cases fully right, {total['errors']} without an answer, {total['seconds']} s", flush=True)
                if number == 1 and args.review and not given:
                    Path(args.review).write_text(review_pack(cases, rows), encoding="utf-8")
                kept.append(total if args.sealed else {**total, "rows": rows})
    finally:
        close()
        shutil.rmtree(home, ignore_errors=True)
    result = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "label": args.label, "sealed": args.sealed,
              "model": args.model, "model_url": args.model_url, "context": args.context,
              "cases_digest": digest(*(f"{case.id}\n{case.task}\n{case.must}\n{case.must_not}" for case in cases)),
              "playbook_digest": digest(*playbook, rules), "engine_digest": engine_digest(), "runs": runs}
    if lessons:
        result.update(lessons=[name for name, _body in lessons], lessons_digest=digest(*(text for lesson in lessons for text in lesson)), coached=coached, verdict=verdict(runs, coached))
        found = result["verdict"]
        print(found["why"] if "why" in found else f"{'KEEP' if found['keep'] else 'DROP'} the lessons: {found['gain']:+.3f} on average.")
    safe = "".join(letter if letter.isalnum() or letter in "-_" else "-" for letter in args.label)[:40]
    out = Path(args.out) / f"casebench-{safe}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
