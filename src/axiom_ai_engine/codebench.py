"""Coding bench: measure how well Sam fixes real bugs, using her own agents and tools.

Each task is a real bug that was fixed in a git repository, with a unit test that failed
before the fix and passes after it:

    {"id": "pic", "fix": "<fix commit>", "test": "tests/x.test.mjs",
     "report": "What the person saw, in their words."}

For each task the bench makes a throwaway git worktree at the commit BEFORE the fix, adds
the fixed test (so it fails, as a bug report with a failing check would), and gives Sam the
report and the failing output. She works there exactly as in a real chat with a folder in
Code mode: search, read, edit, and run the test. The only commands allowed are the test
runner, ``git diff`` and ``git status``; anything else is refused. Afterwards the bench
puts the test file back as the fix had it (so editing the test can't pass) and runs it.

Score = share of tasks whose test passes. Also kept: seconds, steps, files changed. The
worktrees are deleted afterwards; the repository itself is never changed. Results go to
``<out>/codebench-<time>.json``. Nothing leaves the computer except the model calls.

    python -m axiom_ai_engine.codebench --repo C:\\path\\to\\repo --tasks tasks.json
        --model-url http://192.168.1.50:8080 --key-file <model_key> [--only id,id]

--skill, --lesson and --example each hand her one file with every task, the way a chat does. They
are what a trial compares: nothing, a plain past fix, and a skill (benchcompare.py reads the
results). --sealed keeps only pass or fail and the time for each task, so nobody can learn from
a task that still has to measure something.

Each result carries its setup: digests of this program, the tasks, the rules and what she was
given, with the memory size and the limits. Two scores mean something side by side only when
nothing but the thing being tested changed.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .casebench import digest, engine_digest, read_skill

ALLOWED = re.compile(r"^(node --test( [\w./-]+)*|npm test|git (diff|status)( [\w./ -]*)?)$")
MAX_OUTPUT = 3000
SEALED_KEYS = ("id", "passed", "seconds", "steps", "timed_out", "skipped")


def git(repo: Path, *args: str, check: bool = True) -> str:
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {result.stderr.strip()[:300]}")
    return result.stdout


def run_test(folder: Path, test: str, timeout: int = 180) -> tuple[bool, str]:
    try:
        result = subprocess.run(["node", "--test", test], cwd=folder, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, "The test timed out."
    return result.returncode == 0, (result.stdout + result.stderr)


def trim(text: str, limit: int = MAX_OUTPUT) -> str:
    """Keep the failing part: node's test output puts the failures last."""
    return text if len(text) <= limit else "…\n" + text[-limit:]


def prompt(task: dict[str, Any], output: str) -> str:
    return (
        f"Bug report: {task['report']}\n\n"
        f"The check that shows it is `node --test {task['test']}` in the folder you have in Code mode. It fails now:\n\n"
        f"```\n{trim(output)}\n```\n\n"
        "Read the test file first: it shows what the fixed code must do, including any function or name it expects the code to provide. "
        "Then find the cause in the code and fix it. Do not change the test file. Run the test to confirm it passes, "
        "then say in two or three sentences what was wrong and what you changed."
    )


def given(skills: list[str], lessons: list[str], examples: list[str]) -> dict[str, Any]:
    """What goes with every task: (name, text) pairs for a chat's own skill and lesson slots, and past fixes."""
    return {"skills": [read_skill(path) for path in skills], "lessons": [read_skill(path) for path in lessons],
            "examples": [Path(path).read_text(encoding="utf-8").strip() for path in examples]}


def example_note(examples: list[str]) -> str:
    return "".join(f"\n\n(A bug that was fixed earlier, as an example. It is not this bug:)\n{text}" for text in examples)


def approver(request: Any) -> str:
    return "allow" if ALLOWED.match(str(getattr(request, "command", "")).strip()) else "deny"


def attempt(task: dict[str, Any], repo: Path, make_team: Any, max_seconds: int, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    from .agents import Run, run_turn

    extra = extra or given([], [], [])
    base = Path(tempfile.mkdtemp(prefix=f"bench-{task['id']}-"))
    tree = base / "repo"
    record: dict[str, Any] = {"id": task["id"], "fix": task["fix"], "test": task["test"]}
    try:
        git(repo, "worktree", "add", "--detach", str(tree), f"{task['fix']}^")
        git(tree, "checkout", task["fix"], "--", task["test"])
        already_passes, output = run_test(tree, task["test"])
        if already_passes:
            record.update(skipped=True, why="The test already passes before the fix.")
            return record
        team, grant = make_team(tree)
        run = Run("bench")
        run.request_approval = lambda request, agent: approver(request)  # type: ignore[method-assign]
        started = time.monotonic()
        worker = threading.Thread(target=run_turn, args=(team, run, [], prompt(task, output) + example_note(extra["examples"]), lambda finished, history: None),
                                  kwargs={"skills": extra["skills"], "lessons": extra["lessons"]}, daemon=True)
        worker.start()
        while worker.is_alive():
            if time.monotonic() - started > max_seconds:
                run.stop.set()
                record["timed_out"] = True
            worker.join(0.5)
        record["seconds"] = round(time.monotonic() - started, 1)
        steps = [event for event in run.events if event.get("type") == "step"]
        record["steps"] = len(steps)
        record["tools"] = [event.get("tool") for event in steps]
        record["commands_refused"] = sum(1 for event in steps if event.get("tool") == "run_command" and "not allowed" in str(event.get("summary", "")))
        # Why steps failed (an edit that missed, a repeat refused...) and how full the model's memory
        # got at each call: without these a failed task can't be told apart from a weak fix.
        record["failed_steps"] = [str(event.get("summary", ""))[:300] for event in steps if event.get("ok") is False][:40]
        calls = [entry for entry in team.audit.tail(5000) if entry.get("run_id") == run.id]
        record["prompt_tokens"] = [(entry.get("prompt_tokens") or 0) + (entry.get("cached_tokens") or 0) for entry in calls if entry.get("event") == "model_call"]
        record["overflow_retries"] = sum(1 for entry in calls if entry.get("event") == "context_overflow_retry")
        record["answer"] = run.final[:1500]
        record["test_file_edited"] = bool(git(tree, "diff", "--name-only", "--", task["test"]).strip())
        git(tree, "checkout", task["fix"], "--", task["test"])  # editing the test can't pass
        record["files_changed"] = [name for name in git(tree, "diff", "--name-only").split() if name]
        record["diff"] = git(tree, "diff")[:6000]
        passed, after = run_test(tree, task["test"])
        record["passed"] = passed
        if not passed:
            record["test_output"] = trim(after, 3000)
        return record
    except Exception as error:  # one broken task must not stop the bench
        record["error"] = f"{type(error).__name__}: {str(error)[:300]}"
        return record
    finally:
        git(repo, "worktree", "remove", "--force", str(tree), check=False)
        shutil.rmtree(base, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m axiom_ai_engine.codebench", description="Measure Sam fixing real bugs.")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--tasks", required=True)
    parser.add_argument("--model-url", required=True)
    parser.add_argument("--model", default="")
    parser.add_argument("--key-file", default="")
    parser.add_argument("--only", default="")
    parser.add_argument("--max-seconds", type=int, default=600)
    parser.add_argument("--max-steps", type=int, default=30)
    parser.add_argument("--context", type=int, default=16384)
    parser.add_argument("--rules", default="", help="Optional file of extra instructions (a playbook) to add.")
    parser.add_argument("--skill", action="append", default=[], help="A SKILL.md to give her with every task.")
    parser.add_argument("--lesson", action="append", default=[], help="A lesson's SKILL.md to give her with every task.")
    parser.add_argument("--example", action="append", default=[], help="A past fix, as plain text, to give her with every task.")
    parser.add_argument("--label", default="", help="A name for this side of a comparison.")
    parser.add_argument("--sealed", action="store_true", help="Keep only pass or fail and the time for each task.")
    parser.add_argument("--temperature", type=float, default=0.2)
    parser.add_argument("--top-p", type=float, default=None, help="Sent only when given; otherwise the server decides.")
    parser.add_argument("--top-k", type=int, default=None, help="Sent only when given; otherwise the server decides.")
    parser.add_argument("--min-p", type=float, default=None, help="Sent only when given; otherwise the server decides.")
    parser.add_argument("--presence-penalty", type=float, default=None, help="Sent only when given; otherwise the server decides.")
    parser.add_argument("--thinking", action="store_true", help="Let the model think before each answer.")
    parser.add_argument("--max-output", type=int, default=4096, help="Longest answer, in tokens.")
    parser.add_argument("--out", default=".")
    args = parser.parse_args(argv)

    from .config import DEFAULT_SETTINGS
    from .llm import ChatClient
    from .server import Services

    repo = Path(args.repo).resolve()
    tasks = json.loads(Path(args.tasks).read_text(encoding="utf-8"))
    extra = given(args.skill, args.lesson, args.example)
    if args.only:
        wanted = set(args.only.split(","))
        tasks = [task for task in tasks if task["id"] in wanted]
    key = Path(args.key_file).read_text(encoding="utf-8").strip() if args.key_file else ""
    settings = {**DEFAULT_SETTINGS, "max_steps_per_turn": args.max_steps, "context_size": args.context,
                "temperature": args.temperature, "max_output_tokens": args.max_output, "memory_vault": "", "rules_note": ""}
    home = Path(tempfile.mkdtemp(prefix="bench-home-"))
    sampling = {name: value for name, value in {"top_p": args.top_p, "top_k": args.top_k, "min_p": args.min_p,
                                                 "presence_penalty": args.presence_penalty}.items() if value is not None}
    client = ChatClient(args.model_url, args.model or "local", temperature=args.temperature, max_tokens=args.max_output, api_key=key, thinking=args.thinking,
                        remote=not args.model_url.startswith(("http://127.", "http://localhost")), sampling=sampling)
    services = Services(home, client_factory=lambda url, model, s: client)
    rules = Path(args.rules).read_text(encoding="utf-8") if args.rules else ""

    def make_team(tree: Path) -> tuple[Any, Any]:
        for grant in services.folders.list():
            services.folders.remove(grant.id)
        grant = services.folders.add(str(tree), "code", "repo")
        team = services.make_team(client, settings, None, screen=False)
        if rules:
            original = team.prompt
            team.prompt = lambda role: original(role) + "\n\n" + rules  # type: ignore[method-assign]
        return team, grant

    results = []
    try:
        for task in tasks:
            print(f"{task['id']}: working…", flush=True)
            record = attempt(task, repo, make_team, args.max_seconds, extra)
            print(f"{task['id']}: {'PASS' if record.get('passed') else 'fail'} {record.get('seconds', '')}s {record.get('steps', '')} steps {'' if args.sealed else record.get('error') or record.get('why') or ''}", flush=True)
            results.append({key: record[key] for key in SEALED_KEYS if key in record} if args.sealed else record)
    finally:
        services.remote.stop()
        shutil.rmtree(home, ignore_errors=True)
    scored = [record for record in results if "passed" in record]
    summary = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "model_url": args.model_url, "model": args.model,
               "label": args.label, "sealed": args.sealed, "rules": bool(rules),
               "setup": {"engine": engine_digest(), "tasks": digest(*(json.dumps(task, sort_keys=True) for task in tasks)),
                         "rules": digest(rules) if rules else "", "context": args.context, "max_seconds": args.max_seconds,
                         "max_steps": args.max_steps, "temperature": settings["temperature"], "max_output_tokens": settings["max_output_tokens"],
                         **({"sampling": sampling} if sampling else {}), **({"thinking": True} if args.thinking else {})},
               "given": {"skills": [{"name": name, "digest": digest(text)} for name, text in extra["skills"]],
                         "lessons": [{"name": name, "digest": digest(text)} for name, text in extra["lessons"]],
                         "examples": [digest(text) for text in extra["examples"]]},
               "tasks": len(scored), "passed": sum(1 for record in scored if record["passed"]),
               "errors": len(results) - len(scored) - sum(1 for record in results if record.get("skipped")), "results": results}
    out = Path(args.out) / f"codebench-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Passed {summary['passed']} of {summary['tasks']}. Saved {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
