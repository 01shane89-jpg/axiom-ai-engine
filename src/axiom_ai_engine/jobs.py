"""Long jobs (pictures, video, big batches) and the one graphics card they share.

A laptop has one graphics card, and a chat model, a picture model and a video model
can't all fit on 8 GB at once. So heavy work runs as jobs, one at a time:

* A job is saved to ``jobs.json`` when it is queued and every time it changes, so
  closing the app never loses it. A job that was running when the app closed goes back
  in the queue (once) when the app opens again.
* Before a job uses the graphics card it asks the ``GpuArbiter``. If the chat model the
  app runs itself is loaded, the arbiter unloads it, lets the job run, and loads it again
  afterwards. Chat says "busy" in the meantime instead of failing halfway.
* Every job shows its stage and progress, can be cancelled, and keeps its error.

Job kinds are added by the features that need them (Studio adds pictures and video).
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from .fileio import atomic_write_json

STATES = ("queued", "running", "complete", "failed", "cancelled")
FINISHED = ("complete", "failed", "cancelled")
MAX_KEPT_FINISHED = 200
MAX_ATTEMPTS = 2


class JobError(RuntimeError):
    pass


class JobCancelled(Exception):
    """Raised inside a job when the person pressed Cancel."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Job:
    id: str
    kind: str
    title: str
    params: dict[str, Any]
    state: str = "queued"
    stage: str = "Waiting for the graphics card"
    progress: float = 0.0
    created: str = field(default_factory=_now)
    started: str = ""
    finished: str = ""
    attempts: int = 0
    error: str = ""
    result: dict[str, Any] = field(default_factory=dict)
    cancel_requested: bool = False
    by_ai: bool = False  # shown with the "*" marker


class GpuArbiter:
    """Hands the graphics card to one job at a time and puts the chat model back after.

    ``unload_chat`` and ``reload_chat`` are callables from the engine manager. In
    external mode (LM Studio) the app doesn't own the chat model, so nothing is swapped
    and the person is told the job may be slow while both share the card.
    """

    def __init__(self, unload_chat: Callable[[], bool], reload_chat: Callable[[], None]) -> None:
        self._unload_chat = unload_chat
        self._reload_chat = reload_chat
        self._lock = threading.Lock()
        self.holder = ""  # job id using the card, "" when chat has it
        self._chat_was_loaded = False

    def acquire(self, job_id: str) -> None:
        with self._lock:
            if self.holder and self.holder != job_id:
                raise JobError("The graphics card is already in use by another job.")
            if not self.holder:
                self._chat_was_loaded = bool(self._unload_chat())
            self.holder = job_id

    def release(self, job_id: str) -> None:
        with self._lock:
            if self.holder != job_id:
                return
            self.holder = ""
            reload, self._chat_was_loaded = self._chat_was_loaded, False
        if reload:
            self._reload_chat()

    def busy_with(self) -> str:
        return self.holder


class JobContext:
    """What a running job can use: progress reports, the cancel flag, the graphics card."""

    def __init__(self, queue: "JobQueue", job: Job) -> None:
        self._queue = queue
        self.job = job
        self.output_dir = queue.home / "outputs" / job.id

    def report(self, progress: float | None = None, stage: str | None = None) -> None:
        self.check_cancelled()
        self._queue._update(self.job.id, progress=None if progress is None else max(0.0, min(1.0, float(progress))), stage=stage)

    def check_cancelled(self) -> None:
        if self._queue._is_cancel_requested(self.job.id):
            raise JobCancelled()

    def use_gpu(self) -> None:
        self.report(stage="Freeing the graphics card")
        self._queue.arbiter.acquire(self.job.id)


Handler = Callable[[JobContext], dict[str, Any]]


class JobQueue:
    def __init__(self, home: Path, arbiter: GpuArbiter, handlers: dict[str, Handler] | None = None, *, autostart: bool = True) -> None:
        self.home = home
        self.path = home / "jobs.json"
        self.arbiter = arbiter
        self.handlers: dict[str, Handler] = dict(handlers or {})
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._jobs: dict[str, Job] = {}
        self._stopping = False
        self._load()
        self._worker: threading.Thread | None = None
        if autostart:
            self.start()

    # ---- saving ----------------------------------------------------------------
    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            items = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return  # a damaged file must not stop the app; the queue starts empty
        for item in items if isinstance(items, list) else []:
            try:
                job = Job(**{key: item[key] for key in Job.__dataclass_fields__ if key in item})
            except TypeError:
                continue
            if job.state == "running":
                # The app closed while this ran. Try again once; after that, report it.
                if job.attempts < MAX_ATTEMPTS:
                    job.state, job.stage, job.progress = "queued", "Restarting after the app closed", 0.0
                else:
                    job.state, job.finished, job.error = "failed", _now(), "The app closed while this was running, twice."
            self._jobs[job.id] = job

    def _save_locked(self) -> None:
        finished = [job for job in self._jobs.values() if job.state in FINISHED]
        finished.sort(key=lambda job: job.finished or job.created)
        for old in finished[:-MAX_KEPT_FINISHED] if len(finished) > MAX_KEPT_FINISHED else []:
            del self._jobs[old.id]
        atomic_write_json(self.path, [asdict(job) for job in sorted(self._jobs.values(), key=lambda job: job.created)])

    def _update(self, job_id: str, **changes: Any) -> None:
        with self._lock:
            job = self._jobs[job_id]
            for key, value in changes.items():
                if value is not None:
                    setattr(job, key, value)
            self._save_locked()

    def _is_cancel_requested(self, job_id: str) -> bool:
        with self._lock:
            return self._jobs[job_id].cancel_requested

    # ---- public ------------------------------------------------------------------
    def submit(self, kind: str, title: str, params: dict[str, Any], *, by_ai: bool = False) -> Job:
        if kind not in self.handlers:
            raise JobError(f"Unknown job kind: {kind}")
        job = Job(id=f"j{uuid4().hex[:12]}", kind=kind, title=str(title)[:200], params=dict(params), by_ai=by_ai)
        with self._wake:
            self._jobs[job.id] = job
            self._save_locked()
            self._wake.notify_all()
        return job

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            jobs = sorted(self._jobs.values(), key=lambda job: job.created, reverse=True)
            return [asdict(job) for job in jobs]

    def get(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise KeyError("Unknown job.")
            return asdict(job)

    def cancel(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise KeyError("Unknown job.")
            if job.state == "queued":
                job.state, job.stage, job.finished = "cancelled", "Cancelled before it started", _now()
            elif job.state == "running":
                job.cancel_requested = True
                job.stage = "Cancelling…"
            self._save_locked()
            return asdict(job)

    def start(self) -> None:
        if self._worker is None:
            self._worker = threading.Thread(target=self._run_forever, name="axiom-jobs", daemon=True)
            self._worker.start()

    def stop(self, timeout: float = 5) -> None:
        with self._wake:
            self._stopping = True
            self._wake.notify_all()
        if self._worker is not None:
            self._worker.join(timeout)

    # ---- worker ------------------------------------------------------------------
    def _next_locked(self) -> Job | None:
        queued = [job for job in self._jobs.values() if job.state == "queued"]
        return min(queued, key=lambda job: job.created) if queued else None

    def run_next(self) -> bool:
        """Run one queued job to its end. Returns False when nothing was waiting."""

        with self._lock:
            job = self._next_locked()
            if job is None:
                return False
            job.state, job.started, job.stage, job.progress = "running", _now(), "Starting", 0.0
            job.attempts += 1
            job.cancel_requested = False
            self._save_locked()
        context = JobContext(self, job)
        try:
            result = self.handlers[job.kind](context) or {}
        except JobCancelled:
            self._update(job.id, state="cancelled", stage="Cancelled", finished=_now())
        except Exception as error:  # noqa: BLE001 - every failure is kept on the job, never swallowed
            self._update(job.id, state="failed", stage="Failed", finished=_now(), error=f"{type(error).__name__}: {error}"[:2000])
        else:
            self._update(job.id, state="complete", stage="Done", progress=1.0, finished=_now(), result=result)
        finally:
            self.arbiter.release(job.id)
        return True

    def _run_forever(self) -> None:
        while True:
            with self._wake:
                while not self._stopping and self._next_locked() is None:
                    self._wake.wait(timeout=5)
                if self._stopping:
                    return
            self.run_next()
