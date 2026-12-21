"""Tests for the assistant: a fixed set of tasks with ideal answers, so every change to its
rules, skills or model is measured instead of guessed.

A test is a Markdown note in the tests folder (setting ``tests_folder``, default
``<data home>/tests``). The folder is outside the memory vault on purpose: the file brain
indexes the vault, and a test whose ideal answer the assistant can look up measures nothing.

    ---
    id: T01
    skill: claim-check          (optional: the skill the task should use)
    ---
    # T01 Short title

    ## Task
    What the person asks.

    ## Ideal answer
    The answer a good analyst would give.

    ## Must include
    - `a regular expression`     (one per line; case is ignored)

    ## Must not include
    - `a phrase or regular expression`

Each test runs as a fresh chat with the person's rules, memory, skills and vault, exactly
as a real message would. It is scored two ways:

* **Checks** (0-1): the share of "must include" and "must not include" lines it meets.
  Plain, repeatable, no model involved.
* **Grade** (1-5): the same local model compares the answer with the ideal answer and the
  person's rules and gives a mark with a one-line reason. Useful, but a model grading its
  own work, so the checks are the number to trust and the grade a second opinion.

A test's score is the average of the two (the grade mapped to 0-1). Results are saved to
``<data home>/evals/<time>.json`` and nothing about them leaves the computer.
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .fileio import atomic_write_json

MAX_TESTS = 200
MAX_TEST_BYTES = 40_000
MAX_KEPT_RESULTS = 50
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
_RESULT_ID = re.compile(r"^\d{8}T\d{6}Z$")


class EvalError(ValueError):
    pass


@dataclass
class EvalCase:
    id: str
    title: str
    task: str
    ideal: str
    skill: str = ""
    must: list[str] = field(default_factory=list)
    must_not: list[str] = field(default_factory=list)
    file: str = ""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_test(text: str, file_name: str = "") -> EvalCase:
    text = text.replace("\r", "")
    header: dict[str, str] = {}
    lines = text.split("\n")
    if lines and lines[0].strip() == "---":
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
        if end is not None:
            for line in lines[1:end]:
                if ":" in line:
                    key, value = line.split(":", 1)
                    header[key.strip().lower()] = value.strip()
            lines = lines[end + 1:]
    title = ""
    sections: dict[str, list[str]] = {}
    current = None
    for line in lines:
        if line.startswith("# ") and not title:
            title = line[2:].strip()
        elif line.startswith("## "):
            current = line[3:].strip().lower()
            sections[current] = []
        elif current is not None:
            sections[current].append(line)

    def block(name: str) -> str:
        return "\n".join(sections.get(name, [])).strip()

    def items(name: str) -> list[str]:
        found = []
        for line in sections.get(name, []):
            line = line.strip()
            if not line.startswith("- "):
                continue
            item = line[2:].strip()
            if len(item) >= 2 and item.startswith("`") and item.endswith("`"):
                item = item[1:-1]
            if item:
                found.append(item)
        return found

    test_id = header.get("id") or (title.split(" ", 1)[0] if title else Path(file_name).stem)
    if not _ID.match(test_id or ""):
        raise EvalError(f"{file_name or 'A test'} needs an id (letters, digits, - or _).")
    task, ideal = block("task"), block("ideal answer")
    if not task or not ideal:
        raise EvalError(f"{file_name or test_id} needs a '## Task' and an '## Ideal answer' section.")
    return EvalCase(id=test_id, title=title or test_id, task=task, ideal=ideal, skill=header.get("skill", ""),
                    must=items("must include"), must_not=items("must not include"), file=file_name)


def load_tests(folder: Path) -> tuple[list[EvalCase], list[str]]:
    """Every test note in the folder (not its subfolders), sorted by id, plus problems."""
    tests: list[EvalCase] = []
    problems: list[str] = []
    if not folder.is_dir():
        return tests, [f"The tests folder {folder} does not exist yet."]
    seen: set[str] = set()
    for path in sorted(folder.glob("*.md")):
        if path.is_symlink() or not path.is_file():
            continue
        if len(tests) >= MAX_TESTS:
            problems.append(f"Only the first {MAX_TESTS} tests are used.")
            break
        try:
            if path.stat().st_size > MAX_TEST_BYTES:
                problems.append(f"{path.name} is too long to be a test.")
                continue
            case = parse_test(path.read_text(encoding="utf-8"), path.name)
        except (OSError, UnicodeDecodeError) as error:
            problems.append(f"{path.name} could not be read ({error.__class__.__name__}).")
            continue
        except EvalError as error:
            problems.append(str(error))
            continue
        if case.id in seen:
            problems.append(f"Two tests share the id {case.id}; only the first is used.")
            continue
        seen.add(case.id)
        tests.append(case)
    tests.sort(key=lambda case: case.id)
    return tests, problems


def _matches(pattern: str, text: str) -> bool:
    try:
        return re.search(pattern, text, re.IGNORECASE | re.MULTILINE) is not None
    except re.error:
        return pattern.casefold() in text.casefold()


def check(answer: str, case: EvalCase) -> dict[str, Any]:
    """The plain checks: which must-include lines are missing and which banned ones appear."""
    missing = [pattern for pattern in case.must if not _matches(pattern, answer)]
    found = [pattern for pattern in case.must_not if _matches(pattern, answer)]
    total = len(case.must) + len(case.must_not)
    score = 1.0 if total == 0 else (total - len(missing) - len(found)) / total
    return {"score": round(score, 3), "missing": missing, "found_banned": found, "total": total}


GRADER_PROMPT = """You grade an assistant's answer for an intelligence analysis team.
Compare the ANSWER with the IDEAL ANSWER and the PRODUCT GUIDANCE for this kind of task. Judge
substance, not wording: are the key facts and numbers right, does it follow the guidance (format,
banned words, sourcing), and does it avoid claims the material does not support? The ideal answer
shows what this product allows: if it uses a word or section, the answer may use it too.

Marks: 5 = as good as the ideal; 4 = minor gaps; 3 = usable but misses something important;
2 = breaks a rule or gets a key fact wrong; 1 = wrong or unusable.

Reply with exactly two lines:
MARK: <1-5>
REASON: <one sentence>"""


def grade_messages(case: EvalCase, answer: str, guidance: str) -> list[dict[str, str]]:
    body = (
        f"PRODUCT GUIDANCE:\n{guidance or '(none beyond the ideal answer)'}\n\nTASK:\n{case.task}\n\nIDEAL ANSWER:\n{case.ideal}\n\n"
        f"ANSWER:\n{answer or '(no answer)'}"
    )
    return [{"role": "system", "content": GRADER_PROMPT}, {"role": "user", "content": body}]


def parse_grade(text: str) -> tuple[int, str]:
    mark = re.search(r"MARK:\s*([1-5])", text or "", re.IGNORECASE)
    reason = re.search(r"REASON:\s*(.+)", text or "", re.IGNORECASE)
    return (int(mark.group(1)) if mark else 0), (reason.group(1).strip()[:300] if reason else "")


def combined_score(checks: float, mark: int) -> float:
    if not mark:  # the grader failed: count the checks only
        return checks
    return round((checks + (mark - 1) / 4) / 2, 3)


# Runs one test as a chat turn and returns the final answer. Supplied by the server.
Answerer = Callable[[EvalCase, threading.Event], str]
# Asks the model for a grade. Supplied by the server.
Grader = Callable[[list[dict[str, str]]], str]
# The guidance the grader judges a test by: the same whatever the assistant's own settings
# are, so runs before and after a change are graded alike. Supplied by the server.
Guidance = Callable[[EvalCase], str]


class EvalRunner:
    """Runs the test set in the background, one test at a time, and keeps the results."""

    def __init__(self, home: Path) -> None:
        self.folder = home / "evals"
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.state: dict[str, Any] = {"state": "idle"}

    # ---- results on disk -----------------------------------------------------------
    def results(self) -> list[dict[str, Any]]:
        """Summaries of past runs, newest first."""
        found = []
        if self.folder.is_dir():
            for path in sorted(self.folder.glob("*.json"), reverse=True)[:MAX_KEPT_RESULTS]:
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                found.append({key: data.get(key) for key in ("id", "started", "finished", "model", "score", "checks", "grade", "count", "stopped", "label")})
        return found

    def result(self, result_id: str) -> dict[str, Any]:
        if not _RESULT_ID.match(result_id or ""):
            raise EvalError("Unknown test run.")
        path = self.folder / f"{result_id}.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise EvalError("Unknown test run.") from error

    def _prune(self) -> None:
        files = sorted(self.folder.glob("*.json"))
        for old in files[:-MAX_KEPT_RESULTS]:
            try:
                old.unlink()
            except OSError:
                pass

    # ---- running -------------------------------------------------------------------
    def busy(self) -> bool:
        return self.state.get("state") == "running"

    def stop(self) -> dict[str, Any]:
        self._stop.set()
        return dict(self.state)

    def start(self, tests: list[EvalCase], answer: Answerer, grade: Grader, *, guidance: Guidance, model: str, label: str = "", background: bool = True) -> dict[str, Any]:
        with self._lock:
            if self.busy():
                raise EvalError("The tests are already running.")
            if not tests:
                raise EvalError("There are no tests to run. Put test notes in the tests folder first.")
            self._stop.clear()
            started = datetime.now(timezone.utc)
            self.state = {"state": "running", "id": started.strftime("%Y%m%dT%H%M%SZ"), "done": 0, "count": len(tests), "current": tests[0].id, "error": ""}
        args = (tests, answer, grade, guidance, model, label, started)
        if background:
            threading.Thread(target=self._run, args=args, name="evals", daemon=True).start()
        else:
            self._run(*args)
        return dict(self.state)

    def _run(self, tests: list[EvalCase], answer: Answerer, grade: Grader, guidance: Guidance, model: str, label: str, started: datetime) -> None:
        rows: list[dict[str, Any]] = []
        try:
            for index, case in enumerate(tests):
                if self._stop.is_set():
                    break
                self.state.update(current=case.id, done=index)
                began = time.monotonic()
                error = ""
                try:
                    reply = answer(case, self._stop)
                except Exception as problem:  # one broken test must not end the run
                    reply, error = "", f"{problem.__class__.__name__}: {problem}"[:300]
                seconds = round(time.monotonic() - began, 1)
                checks = check(reply, case)
                mark, reason = 0, ""
                if reply and not self._stop.is_set():
                    try:
                        mark, reason = parse_grade(grade(grade_messages(case, reply, guidance(case))))
                    except Exception as problem:
                        reason = f"The grader failed ({problem.__class__.__name__})."
                rows.append({
                    "id": case.id, "title": case.title, "skill": case.skill, "answer": reply, "error": error,
                    "seconds": seconds, "checks": checks, "mark": mark, "reason": reason,
                    "score": combined_score(checks["score"], mark),
                })
            stopped = self._stop.is_set()
            result = self._summary(rows, model, label, started, stopped)
            self.folder.mkdir(parents=True, exist_ok=True)
            atomic_write_json(self.folder / f"{result['id']}.json", result)
            self._prune()
            self.state = {"state": "done", "id": result["id"], "done": len(rows), "count": len(tests), "score": result["score"], "stopped": stopped, "error": ""}
        except Exception as problem:
            self.state = {"state": "failed", "id": self.state.get("id", ""), "error": f"{problem.__class__.__name__}: {problem}"[:300]}

    @staticmethod
    def _summary(rows: list[dict[str, Any]], model: str, label: str, started: datetime, stopped: bool) -> dict[str, Any]:
        def mean(values: list[float]) -> float:
            return round(sum(values) / len(values), 3) if values else 0.0

        marks = [row["mark"] for row in rows if row["mark"]]
        return {
            "id": started.strftime("%Y%m%dT%H%M%SZ"),
            "label": str(label)[:80],
            "started": started.isoformat(),
            "finished": _now(),
            "model": model,
            "count": len(rows),
            "stopped": stopped,
            "score": mean([row["score"] for row in rows]),
            "checks": mean([row["checks"]["score"] for row in rows]),
            "grade": mean([float(mark) for mark in marks]),
            "tests": rows,
        }


def as_dict(case: EvalCase) -> dict[str, Any]:
    return asdict(case)
