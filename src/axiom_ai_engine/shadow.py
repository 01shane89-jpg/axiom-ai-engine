"""The brain record and meaning search, in shadow: they watch and write down, and change nothing.

With "brain_record" on, a background thread keeps the brain record (brainrecord.py) in step with
the file brain. After each question it also searches the way a later version might (words and
meaning together) and logs, by id, what today's search gave and what the other would have given.
Sam still answers from today's search: the passages are chosen before this is told about them,
and nothing here is handed back.

- Off by default. Off means no thread work, no file and no extra time.
- Nothing is logged for private, network-capture, phone or OSAP chats, added files or safe mode.
- The question is kept in memory until it has been searched, and never written down.
- It waits while Sam is answering, and gives way between small batches.
"""

from __future__ import annotations

import importlib.metadata
import queue
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import doctext
from .brain import FileIndex
from .brainrecord import BrainRecord, sha_file
from .meaning import Embedder, MeaningError, MeaningIndex

SYNC_SECONDS = 120
BATCH = 8
DEPTH = 50  # how far down each list the two searches are merged
SHOWN = 10  # how many of each are logged
WAITING = 50  # questions kept waiting; more than this are skipped, never slowed for


def merge(lists: list[list[str]], limit: int, k: int = 60) -> list[str]:
    """Reciprocal rank fusion: no score of one search is compared with a score of another."""
    points: dict[str, float] = {}
    for found in lists:
        for rank, key in enumerate(found, 1):
            points[key] = points.get(key, 0.0) + 1 / (k + rank)
    return sorted(points, key=lambda key: -points[key])[:limit]


def reader_of(path: str) -> tuple[str, str]:
    """(tool, version) that made a file's text."""
    suffix = Path(path).suffix.lower()
    if suffix == ".pdf":
        try:
            return "pypdf", importlib.metadata.version("pypdf")
        except importlib.metadata.PackageNotFoundError:
            return "pypdf", "unknown"
    return (suffix[1:] if suffix in doctext.OFFICE_EXTENSIONS else "text"), "1"


class Searcher:
    """The record, the vectors and the two searches, without any threads (braincheck.py uses it too)."""

    def __init__(self, home: Path, brain: FileIndex) -> None:
        self.brain = brain
        self.record = BrainRecord(home)
        self.vectors = MeaningIndex(home / "index")
        self.embedder: Embedder | None = None
        self._folder = ""
        self.model_problem = ""

    def use_model(self, folder: str) -> None:
        """Load the text model in a folder once. If it can't be used, words are still recorded."""
        if folder == self._folder:
            return
        self._folder, self.embedder, self.model_problem = folder, None, ""
        if folder:
            try:
                self.embedder = Embedder(Path(folder).expanduser())
            except MeaningError as error:
                self.model_problem = str(error)

    def allowed(self) -> list[str]:
        return [grant.id for grant in self.brain.sources()]

    def sync(self, go_on: Callable[[], bool] = lambda: True) -> int:
        """Bring the record up to date with the file brain. Returns how many files changed."""
        changed = 0
        grants = {grant.id: Path(grant.path) for grant in self.brain.sources()}
        for gone in self.record.folders() - set(grants):
            self.record.mark_missing(gone, ())
        for folder_id, root in grants.items():
            files = self.brain.stored_files(folder_id)
            known = self.record.known(folder_id)
            for path, signature in files.items():
                if known.get(path) == signature:
                    continue
                if not go_on():
                    return changed
                try:
                    stat = (root / path).stat()
                    if (stat.st_mtime, stat.st_size) != signature:
                        continue  # changed since it was indexed: next round
                    sha = sha_file(root / path)
                except OSError:
                    continue
                self.record.sync_file(folder_id, path, *signature, sha, self.brain.stored_passages(folder_id, path), files, reader_of(path))
                changed += 1
            self.record.mark_missing(folder_id, files)
        return changed

    def embed(self, go_on: Callable[[], bool] = lambda: True) -> int:
        """Give every unit its vector, in small batches. Returns how many are still to do."""
        units = self.record.units(self.allowed())
        model = self.embedder
        todo = self.vectors.missing(units, model.name if model else None)
        if model is None:
            return 0
        texts: dict[tuple[str, str], dict[tuple[int, int], str]] = {}
        for start in range(0, len(todo), BATCH):
            if not go_on():
                return len(todo) - start
            batch, words = [], []
            for unit in todo[start: start + BATCH]:
                place = (unit["folder_id"], unit["path"])
                if place not in texts:
                    texts = {place: {(a, b): text for a, b, text in self.brain.stored_passages(*place)}}
                text = texts[place].get((unit["start_line"], unit["end_line"]))
                if text is not None:
                    batch.append(unit)
                    words.append(f"{Path(unit['path']).stem}\n{text}")
            if batch:
                self.vectors.add(batch, model.passages(words), model.name)
        return 0

    def units_by_place(self) -> tuple[list[dict[str, Any]], dict[tuple[str, str, str], str]]:
        units = self.record.units(self.allowed())
        return units, {(unit["folder_id"], unit["path"], f"{unit['start_line']}-{unit['end_line']}"): unit["id"] for unit in units}

    def compare(self, question: str, *, gate: float = 0.0, min_terms: int = 1) -> dict[str, Any]:
        """Both searches for one question, as ids. gate: how close a passage must be for meaning to offer it."""
        units, places = self.units_by_place()
        hits = self.brain.search(question, limit=DEPTH, min_terms=min_terms)
        words = [key for key in (places.get((hit["folder_id"], hit["path"], hit["lines"])) for hit in hits) if key]
        near: list[tuple[str, float]] = []
        if self.embedder is not None:
            near = [item for item in self.vectors.search(self.embedder.question(question), units, self.embedder.name, DEPTH) if item[1] >= gate]
        return {"words": words, "meaning": near, "both": merge([words, [key for key, _score in near]], DEPTH), "places": places, "units": len(units)}


class Shadow:
    def __init__(self, home: Path, brain: FileIndex, settings: Callable[[], dict[str, Any]], answering: Callable[[], bool] = lambda: False) -> None:
        self.home = home
        self.brain = brain
        self._settings = settings
        self._answering = answering
        self._asked: queue.Queue[tuple[str, str, list[tuple[str, str, str]]]] = queue.Queue(WAITING)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.searcher: Searcher | None = None
        self.problem = ""
        self.skipped = 0

    def on(self) -> bool:
        return bool(self._settings().get("brain_record"))

    def start(self) -> None:
        if self._thread is None and self.brain.available:
            self._thread = threading.Thread(target=self._loop, name="brain-record", daemon=True)
            self._thread.start()

    def stop(self, wait: float = 2.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(wait)

    def observe(self, ask_id: str, question: str, passages: list[dict[str, Any]]) -> None:
        """Told what today's search gave. Never raises, never waits, returns nothing."""
        try:
            if self._thread is None or not self.on():
                return
            self._asked.put_nowait((ask_id, question, [(hit["folder_id"], hit["path"], hit["lines"]) for hit in passages]))
        except queue.Full:
            self.skipped += 1
        except Exception:  # noqa: BLE001 - a record must never cost an answer
            pass

    def _go_on(self) -> bool:
        """Between small steps: stop for closing, the switch or a waiting question; wait while Sam answers."""
        while self._answering() and not self._stop.is_set():
            self._stop.wait(0.5)
        return not self._stop.is_set() and self._asked.empty() and self.on()

    def _ready(self) -> Searcher:
        if self.searcher is None:
            self.searcher = Searcher(self.home, self.brain)
        self.searcher.use_model(str(self._settings().get("meaning_model") or ""))
        self.problem = self.searcher.model_problem
        return self.searcher

    def _loop(self) -> None:
        due = 0.0
        while not self._stop.is_set():
            try:
                if not self.on():
                    while not self._asked.empty():
                        self._asked.get_nowait()
                    self._stop.wait(2)
                    continue
                searcher = self._ready()
                try:
                    ask = self._asked.get(timeout=1)
                except queue.Empty:
                    ask = None
                if ask is not None:
                    while self._answering() and not self._stop.is_set():
                        self._stop.wait(0.5)
                    if not self._stop.is_set():
                        self.log(searcher, *ask)
                elif time.monotonic() >= due:
                    searcher.sync(self._go_on)
                    left = searcher.embed(self._go_on)
                    due = time.monotonic() + (0 if left or not self._asked.empty() else SYNC_SECONDS)
            except Exception as error:  # noqa: BLE001 - never let the record take the app down
                self.problem = type(error).__name__
                self._stop.wait(30)

    @staticmethod
    def log(searcher: Searcher, ask_id: str, question: str, today: list[tuple[str, str, str]]) -> bool:
        started = time.perf_counter()
        found = searcher.compare(question)
        ids = [found["places"].get(place) for place in today]
        data = {
            "today": [key for key in ids if key], "unplaced": sum(1 for key in ids if not key), "words": found["words"][:SHOWN],
            "meaning": [[key, round(score, 4)] for key, score in found["meaning"][:SHOWN]], "both": found["both"][:SHOWN],
            "units": found["units"], "vectors": searcher.vectors.count() if searcher.embedder else 0,  # half-built: don't count this one
        }
        return searcher.record.event(f"{ask_id}:auto", "search", data, (time.perf_counter() - started) * 1000)
