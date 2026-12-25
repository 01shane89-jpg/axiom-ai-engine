"""Sam checks herself, and gets better at her own playbooks, without being asked.

Once a day, in the three hours from a set hour, and only while the computer is idle, she:
  1. checks her health (model, settings, voice, memory vault, skills, tests, disk), then
  2. runs her test set and compares the score with her last check, and then
  3. (if allowed) tries ONE improved version of ONE of the person's own playbooks.

Step 3's rules, which are the point of this file:
  - Only the person's own playbooks (data-home skills) can change. Built-in skills, app
    code, settings, safe mode and its PIN, the tests, the rules note and memory cannot.
  - Every line that carries a safety or permission rule (owner-only, locked, never, ask
    first, safe mode, PIN, children, parents...) must stay word for word, and the header
    (name, description, triggers) is kept as it is.
  - The new version is graded by the SAME guidance as the old one (the old playbook), on
    two runs against two runs of the old one, and kept only if it is clearly better: its
    average beats the old by more than the grader's noise, both of its runs beat the old
    average, and the plain rule checks don't get worse.
  - What she keeps is backed up and can be undone; every change is in the report.
  - The person starting a chat stops a check at once: she gives way.

Before step 3 it also tests one of the lessons the person approved (lessons.py): with it against without it.
"""

from __future__ import annotations

import json
import re
import shutil
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .evals import EvalCase
from .fileio import atomic_write_json
from .skills import MAX_SKILL_BYTES, parse_skill

# The grader moves about 0.05 between runs on the same answers: a smaller gain is noise.
NOISE_MARGIN = 0.05
# Lines that may never change, nor be added by Sam: safety, permission and secrecy rules.
SENSITIVE = re.compile(
    r"owner[- ]only|locked|founder|permission|approv|safe mode|\bpin\b|child|kid|parent|secret|password|classif|SIGINT|MASINT",
    re.IGNORECASE)
# Lines that may never change, but Sam may add new ones (they only make her stricter).
RULES = re.compile(r"\bnever\b|must not|do not|don't|ask (?:the |him|her|first|before)", re.IGNORECASE)


def _protected(line: str) -> bool:
    return bool(SENSITIVE.search(line) or RULES.search(line))


RETRY_DAYS = 7          # don't try the same playbook again for a week
KEEP_REPORTS = 60
WINDOW_HOURS = 3        # the daily check may start only in these hours after self_check_hour
MIN_TESTS = 2           # a playbook needs at least this many tests to be tuned against

IMPROVE_PROMPT = """You improve one playbook: the instructions an assistant follows for one kind of task.
You get the current playbook and how its answers fell short in tests. Write a better playbook.

Rules:
- Keep every line marked KEEP exactly as it is, word for word.
- Keep what already works. Change only what the shortfalls point to. Short, plain lines.
- Do not add facts, sources or numbers that aren't already in the playbook.
- Do not add anything that copies a test question or answer.
- Reply with the new playbook body only, no header, no explanations, no code fences."""


@dataclass
class Hooks:
    """What the self-check needs from the app (supplied by the server)."""
    settings: Callable[[], dict[str, Any]]
    health: Callable[[], list[dict[str, Any]]]
    load_tests: Callable[[], list[EvalCase]]
    # Runs the given tests now (in this thread) and returns the eval summary.
    # skill_override: {name: body} used instead of that playbook's file.
    run_tests: Callable[[list[EvalCase], dict[str, str] | None, str], dict[str, Any]]
    stop_tests: Callable[[], None]
    editable_skills: Callable[[], dict[str, Path]]   # name -> SKILL.md (the person's own only)
    ask_model: Callable[[list[dict[str, str]]], str]
    can_run: Callable[[], str]   # "" when idle and free, otherwise why not
    audit: Callable[..., None]
    # Tests one approved lesson: (tests, baseline, run_tests, stopped) -> result, or None.
    check_lesson: Callable[..., dict[str, Any] | None] = lambda *_args: None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def protected_lines(body: str) -> list[str]:
    return [line.strip() for line in body.splitlines() if line.strip() and _protected(line)]


def check_candidate(old_body: str, new_body: str) -> str:
    """'' if the new playbook may be tried, otherwise why not."""
    new_body = (new_body or "").strip()
    if not new_body:
        return "empty"
    if new_body.startswith("---"):
        return "it tried to change the header"
    if len(new_body.encode("utf-8")) > min(MAX_SKILL_BYTES - 1000, int(len(old_body.encode("utf-8")) * 1.5) + 600):
        return "too long"
    kept = {line.strip() for line in new_body.splitlines()}
    lost = [line for line in protected_lines(old_body) if line not in kept]
    if lost:
        return f"it changed {len(lost)} protected line(s)"
    old_lines = {line.strip() for line in old_body.splitlines()}
    added = [line for line in new_body.splitlines() if line.strip() and SENSITIVE.search(line) and line.strip() not in old_lines]
    if added:
        return f"it added {len(added)} line(s) about safety or permissions, which only the person may add"
    if new_body.strip() == old_body.strip():
        return "no change"
    return ""


def _strip_fences(text: str) -> str:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text)
    return text.strip()


def _header_text(text: str) -> str:
    """The '---' header block exactly as written (empty if none)."""
    if text.startswith("---"):
        parts = text.split("\n---", 1)
        if len(parts) == 2:
            return parts[0] + "\n---\n"
    return ""


def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 3) if values else 0.0


class SelfCheck:
    def __init__(self, home: Path, hooks: Hooks, *, clock: Callable[[], datetime] = _now) -> None:
        self.folder = home / "selfcheck"
        self.backups = self.folder / "backups"
        self.hooks = hooks
        self.clock = clock
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.state: dict[str, Any] = {"state": "idle", "stage": ""}

    # ---- reports on disk -------------------------------------------------------------
    def reports(self) -> list[dict[str, Any]]:
        found = []
        if self.folder.is_dir():
            for path in sorted(self.folder.glob("*.json"), reverse=True)[:KEEP_REPORTS]:
                try:
                    found.append(json.loads(path.read_text(encoding="utf-8")))
                except (OSError, ValueError):
                    continue
        return found

    def _save(self, report: dict[str, Any]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self.folder / f"{report['id']}.json", report)
        for old in sorted(self.folder.glob("*.json"))[:-KEEP_REPORTS]:
            old.unlink(missing_ok=True)

    def ran_today(self) -> bool:
        today = self.clock().astimezone().date().isoformat()
        return any(str(report.get("local_date")) == today and report.get("trigger") == "schedule" for report in self.reports()[:5])

    # ---- running -----------------------------------------------------------------------
    def busy(self) -> bool:
        return self.state.get("state") == "running"

    def give_way(self) -> None:
        """The person needs Sam (or the graphics card): stop now."""
        if self.busy():
            self._cancel.set()
            self.hooks.stop_tests()

    def start(self, trigger: str = "manual") -> dict[str, Any]:
        with self._lock:
            if self.busy():
                return dict(self.state)
            self._cancel.clear()
            self.state = {"state": "running", "stage": "Checking health", "trigger": trigger}
        threading.Thread(target=self.run, args=(trigger,), name="self-check", daemon=True).start()
        return dict(self.state)

    def run(self, trigger: str = "manual") -> dict[str, Any]:
        """One whole check (call start() for the background version)."""
        started = self.clock()
        report: dict[str, Any] = {
            "id": started.strftime("%Y%m%dT%H%M%SZ"), "trigger": trigger, "started": started.isoformat(),
            "local_date": started.astimezone().date().isoformat(), "health": [], "tests": None,
            "previous_score": None, "change": None, "lesson": None, "improvement": None, "stopped": False, "error": "",
        }
        self.state = {"state": "running", "stage": "Checking health", "trigger": trigger}
        try:
            report["health"] = self.hooks.health()
            if any(item.get("critical") and not item.get("ok") for item in report["health"]):
                report["error"] = "A critical check failed, so the tests were skipped."
                return self._finish(report)
            tests = self.hooks.load_tests()
            if not tests:
                report["error"] = "There are no tests to run."
                return self._finish(report)
            previous = next((old for old in self.reports() if (old.get("tests") or {}).get("score") is not None and not old.get("stopped")), None)
            self.state["stage"] = f"Running {len(tests)} tests"
            baseline = self.hooks.run_tests(tests, None, "self-check")
            if self._cancel.is_set() or baseline.get("stopped"):
                report["stopped"] = True
                return self._finish(report)
            report["tests"] = {key: baseline.get(key) for key in ("id", "score", "checks", "grade", "count")}
            if previous:
                report["previous_score"] = previous["tests"]["score"]
                report["change"] = round(float(baseline["score"]) - float(previous["tests"]["score"]), 3)
            self.state["stage"] = "Testing a lesson"
            report["lesson"] = self.hooks.check_lesson(tests, baseline, self.hooks.run_tests, self._cancel.is_set)
            if self.hooks.settings().get("self_improve") and not self._cancel.is_set():
                self.state["stage"] = "Trying a better playbook"
                report["improvement"] = self._improve(tests, baseline)
            if self._cancel.is_set():
                report["stopped"] = True
        except Exception as error:  # a check must never take the app down
            report["error"] = f"{type(error).__name__}: {error}"[:300]
        return self._finish(report)

    def _finish(self, report: dict[str, Any]) -> dict[str, Any]:
        report["finished"] = self.clock().isoformat()
        self._save(report)
        improvement = report.get("improvement") or {}
        self.hooks.audit("self_check", trigger=report["trigger"], score=(report.get("tests") or {}).get("score"),
                         stopped=report["stopped"], kept=bool(improvement.get("kept")), skill=improvement.get("skill", ""))
        self.state = {"state": "done", "stage": "", "id": report["id"], "stopped": report["stopped"]}
        return report

    # ---- improving one playbook ---------------------------------------------------------
    def _recently_tried(self, name: str) -> bool:
        cutoff = self.clock().timestamp() - RETRY_DAYS * 86400
        for report in self.reports():
            tried = report.get("improvement") or {}
            try:
                when = datetime.fromisoformat(report["started"]).timestamp()
            except (KeyError, ValueError):
                continue
            if tried.get("skill") == name and when >= cutoff:
                return True
        return False

    def pick(self, baseline: dict[str, Any], tests: list[EvalCase]) -> str:
        """The weakest of the person's own playbooks that has enough tests."""
        editable = self.hooks.editable_skills()
        scores: dict[str, list[float]] = {}
        for row in baseline.get("tests") or []:
            if row.get("skill") in editable:
                scores.setdefault(row["skill"], []).append(float(row["score"]))
        ranked = sorted((name for name, values in scores.items() if len(values) >= MIN_TESTS and not self._recently_tried(name)),
                        key=lambda name: _mean(scores[name]))
        return ranked[0] if ranked else ""

    def _improve(self, tests: list[EvalCase], baseline: dict[str, Any]) -> dict[str, Any]:
        name = self.pick(baseline, tests)
        if not name:
            return {"skill": "", "kept": False, "why": "No playbook of yours with enough tests to try (or all tried this week)."}
        path = self.hooks.editable_skills()[name]
        text = path.read_text(encoding="utf-8")
        old_body = parse_skill(text)[1]
        rows = [row for row in baseline.get("tests") or [] if row.get("skill") == name]
        shortfalls = []
        for row in sorted(rows, key=lambda row: row["score"])[:6]:
            missing = ", ".join(row["checks"].get("missing") or []) or "nothing"
            banned = ", ".join(row["checks"].get("found_banned") or []) or "nothing"
            shortfalls.append(f"- Mark {row.get('mark')}/5. Missing: {missing}. Should not have had: {banned}. Grader: {row.get('reason') or 'no reason'}")
        marked = "\n".join(("KEEP| " + line) if _protected(line) else line for line in old_body.splitlines())
        reply = self.hooks.ask_model([
            {"role": "system", "content": IMPROVE_PROMPT},
            {"role": "user", "content": f"CURRENT PLAYBOOK (lines starting 'KEEP| ' must stay exactly, without the 'KEEP| ' mark):\n{marked}\n\nSHORTFALLS IN TESTS:\n" + "\n".join(shortfalls)},
        ])
        new_body = "\n".join(line[6:] if line.startswith("KEEP| ") else line for line in _strip_fences(reply).splitlines()).strip()
        problem = check_candidate(old_body, new_body)
        result: dict[str, Any] = {"skill": name, "kept": False, "why": "", "old": None, "new": None}
        if problem:
            result["why"] = f"The new version was refused: {problem}."
            return result
        subset = [case for case in tests if case.skill == name]
        old_runs = [_mean([float(row["score"]) for row in rows])]
        old_checks = [_mean([float(row["checks"]["score"]) for row in rows])]
        new_runs: list[float] = []
        new_checks: list[float] = []
        for override, runs, checks in ((None, old_runs, old_checks), ({name: new_body}, new_runs, new_checks), ({name: new_body}, new_runs, new_checks)):
            if self._cancel.is_set():
                result["why"] = "Stopped: Sam was needed."
                return result
            self.state["stage"] = f"Comparing {name}: run {len(old_runs) + len(new_runs)} of 4"
            summary = self.hooks.run_tests(subset, override, f"self-check {name}")
            if summary.get("stopped"):
                result["why"] = "Stopped: Sam was needed."
                return result
            runs.append(float(summary["score"]))
            checks.append(float(summary["checks"]))
        old_mean, new_mean = _mean(old_runs), _mean(new_runs)
        result.update(old={"runs": old_runs, "mean": old_mean, "checks": _mean(old_checks)}, new={"runs": new_runs, "mean": new_mean, "checks": _mean(new_checks)})
        better = new_mean > old_mean + NOISE_MARGIN and min(new_runs) > old_mean and _mean(new_checks) >= _mean(old_checks)
        if not better:
            result["why"] = f"Not clearly better ({new_mean} vs {old_mean}); the old playbook stays."
            return result
        stamp = self.clock().strftime("%Y%m%dT%H%M%SZ")
        self.backups.mkdir(parents=True, exist_ok=True)
        backup = self.backups / f"{stamp}-{name}.md"
        shutil.copy2(path, backup)
        temp = path.with_suffix(".tmp")
        temp.write_text(_header_text(text) + new_body + "\n", encoding="utf-8")
        temp.replace(path)
        result.update(kept=True, why=f"Kept: {new_mean} vs {old_mean} over two runs each.", change_id=f"{stamp}-{name}")
        return result

    def undo(self, change_id: str) -> dict[str, Any]:
        """Put a playbook back as it was before a kept change."""
        if not re.fullmatch(r"\d{8}T\d{6}Z-[a-z0-9][a-z0-9-]{0,39}", change_id or ""):
            raise ValueError("Unknown change.")
        backup = self.backups / f"{change_id}.md"
        name = change_id.split("-", 1)[1]
        target = self.hooks.editable_skills().get(name)
        if not backup.is_file() or target is None:
            raise ValueError("That change can't be undone (its backup or playbook is gone).")
        shutil.copy2(target, self.backups / f"{self.clock().strftime('%Y%m%dT%H%M%SZ')}-{name}.undone.md")
        shutil.copy2(backup, target)
        self.hooks.audit("self_check_undone", skill=name)
        return {"undone": change_id}

    # ---- the daily schedule -------------------------------------------------------------
    def due(self) -> str:
        """'' when today's scheduled check should start now, otherwise why not."""
        settings = self.hooks.settings()
        if not settings.get("self_check"):
            return "off"
        if self.busy():
            return "running"
        start = int(settings.get("self_check_hour", 3))
        if (self.clock().astimezone().hour - start) % 24 >= WINDOW_HOURS:
            return f"waits for {start}:00 to {(start + WINDOW_HOURS) % 24}:00"
        if self.ran_today():
            return "done today"
        return self.hooks.can_run()

    def start_schedule(self, every: float = 600) -> None:
        if self._thread is not None:
            return

        def loop() -> None:
            while not self._stop.wait(every):
                try:
                    if not self.due():
                        self.start("schedule")
                except Exception:  # the schedule must never stop the app
                    pass

        self._thread = threading.Thread(target=loop, name="self-check-schedule", daemon=True)
        self._thread.start()

    def stop_schedule(self) -> None:
        self._stop.set()

    def status(self) -> dict[str, Any]:
        reports = self.reports()
        return {**self.state, "last": reports[0] if reports else None, "due": self.due()}


class OverlaySkills:
    """The skill library, with some playbooks read from memory instead of their files, so a
    new version can be tested without writing it anywhere."""

    def __init__(self, base: Any, overrides: dict[str, str]) -> None:
        self._base = base
        self._overrides = dict(overrides)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._base, name)

    def load(self, name: str) -> str:
        name = str(name or "").strip()
        body = self._base.load(name)  # also checks it exists and is switched on
        return self._overrides.get(name, body)

    def lessons_for(self, text: str, playbooks: Any = ()) -> list[tuple[str, str]]:
        """An override of "" leaves a lesson out, to test what it is worth."""
        return [(name, self._overrides.get(name, body)) for name, body in self._base.lessons_for(text, playbooks) if self._overrides.get(name, body)]
