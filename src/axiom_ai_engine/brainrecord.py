"""The brain record: what the file brain knows *about* each passage, kept in home/brain-record.db.

The vault and the approved folders stay the one home of knowledge. This file never holds
their text. It holds what a Markdown file can't carry well: an id that survives a rename or an
edit, the hash of the original, which reader made the text, a status, every decision about
that status, and an append-only log of searches.

Rules:
- It is not an index. index/brain.db and index/meaning.db can be deleted at any time and come
  back the same; the ids here are given once and can't be worked out again.
- Ids are random. One made from a path or a title could be guessed back.
- Only the owner changes a status, through decide(), and each change leaves a decision row. The
  database itself refuses a status change without one, so a bug elsewhere can't make one either.
- An approval is for the exact words that were approved: when they change, it lapses.
- Events hold ids and numbers, never words: not the question, not a passage, not a path.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

SCHEMA = 1
OWNER = "owner"
HIDDEN = ("retired", "quarantined")  # never offered by a search
MOVES = {
    "proposed": {"tested", "retired", "quarantined"},
    "tested": {"approved", "proposed", "retired", "quarantined"},
    "approved": {"retired", "quarantined"},
    "quarantined": {"proposed", "retired"},
    "retired": {"proposed"},
}
UNIT_ID = re.compile(r"u_[0-9a-f]{32}")
EVENT_ID = re.compile(r"[A-Za-z0-9_.:-]{1,120}")
EVENT_KINDS = {"search"}
WORD = re.compile(r"[a-z_]{1,24}")

TABLES = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS source (
    id TEXT PRIMARY KEY, folder_id TEXT NOT NULL, path TEXT NOT NULL, mtime REAL NOT NULL, size INTEGER NOT NULL,
    sha256 TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, added_at TEXT NOT NULL, changed_at TEXT NOT NULL, missing_at TEXT
);
CREATE INDEX IF NOT EXISTS source_place ON source (folder_id, path);
CREATE TABLE IF NOT EXISTS derived (
    source_id TEXT NOT NULL REFERENCES source(id), source_sha256 TEXT NOT NULL, tool TEXT NOT NULL, version TEXT NOT NULL,
    text_sha256 TEXT NOT NULL, made_at TEXT NOT NULL, PRIMARY KEY (source_id, source_sha256, tool, version, text_sha256)
);
CREATE TABLE IF NOT EXISTS unit (
    id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES source(id), place INTEGER NOT NULL,
    start_line INTEGER NOT NULL, end_line INTEGER NOT NULL, text_sha256 TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed','tested','approved','retired','quarantined')),
    decision_id TEXT, added_at TEXT NOT NULL, changed_at TEXT NOT NULL, gone_at TEXT
);
CREATE INDEX IF NOT EXISTS unit_source ON unit (source_id);
CREATE TABLE IF NOT EXISTS decision (
    id TEXT PRIMARY KEY, at TEXT NOT NULL, actor TEXT NOT NULL, authority TEXT NOT NULL CHECK (authority = 'owner'),
    unit_id TEXT NOT NULL REFERENCES unit(id), text_sha256 TEXT NOT NULL, unit_version INTEGER NOT NULL,
    old_status TEXT NOT NULL, new_status TEXT NOT NULL, reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS event (id TEXT PRIMARY KEY, at TEXT NOT NULL, kind TEXT NOT NULL, ms REAL NOT NULL, data TEXT NOT NULL);

CREATE TRIGGER IF NOT EXISTS unit_starts_proposed BEFORE INSERT ON unit WHEN NEW.status <> 'proposed' OR NEW.decision_id IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'a new unit starts as proposed'); END;
CREATE TRIGGER IF NOT EXISTS status_needs_decision BEFORE UPDATE OF status ON unit
WHEN NEW.status <> OLD.status
 AND NOT (OLD.status IN ('approved','tested') AND NEW.status = 'proposed' AND NEW.text_sha256 <> OLD.text_sha256)
 AND NOT EXISTS (SELECT 1 FROM decision d WHERE d.id = NEW.decision_id AND NEW.decision_id IS NOT OLD.decision_id AND d.unit_id = OLD.id
                 AND d.old_status = OLD.status AND d.new_status = NEW.status AND d.text_sha256 = NEW.text_sha256 AND d.unit_version = OLD.version)
BEGIN SELECT RAISE(ABORT, 'a status changes only with a decision'); END;
CREATE TRIGGER IF NOT EXISTS approval_lapses BEFORE UPDATE OF text_sha256 ON unit
WHEN NEW.text_sha256 <> OLD.text_sha256 AND OLD.status IN ('approved','tested') AND NEW.status = OLD.status
BEGIN SELECT RAISE(ABORT, 'new words need a new approval'); END;
CREATE TRIGGER IF NOT EXISTS decision_kept BEFORE UPDATE ON decision BEGIN SELECT RAISE(ABORT, 'decisions are kept as made'); END;
CREATE TRIGGER IF NOT EXISTS decision_not_deleted BEFORE DELETE ON decision BEGIN SELECT RAISE(ABORT, 'decisions are kept as made'); END;
CREATE TRIGGER IF NOT EXISTS event_kept BEFORE UPDATE ON event BEGIN SELECT RAISE(ABORT, 'events are kept as made'); END;
CREATE TRIGGER IF NOT EXISTS event_not_deleted BEFORE DELETE ON event BEGIN SELECT RAISE(ABORT, 'events are kept as made'); END;
"""


class RecordError(Exception):
    """A change the record refuses."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def sha_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def pair_up(old: list[str], new: list[str]) -> list[int | None]:
    """For each new passage (by hash), which old one it continues, or None for a new one.
    The same words keep their id wherever they move; an edited passage keeps the id of the one
    that stood in its place."""
    pairs: list[int | None] = [None] * len(new)
    used: set[int] = set()
    gaps: list[tuple[int, int, int, int]] = []
    for tag, a0, a1, b0, b1 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag == "equal":
            for a, b in zip(range(a0, a1), range(b0, b1)):
                pairs[b] = a
                used.add(a)
        elif tag == "replace":
            gaps.append((a0, a1, b0, b1))
    left: dict[str, list[int]] = {}
    for a, sha in enumerate(old):
        if a not in used:
            left.setdefault(sha, []).append(a)
    for b, sha in enumerate(new):
        if pairs[b] is None and left.get(sha):
            pairs[b] = left[sha].pop(0)
            used.add(pairs[b])
    for a0, a1, b0, b1 in gaps:
        for a, b in zip([a for a in range(a0, a1) if a not in used], [b for b in range(b0, b1) if pairs[b] is None]):
            pairs[b] = a
            used.add(a)
    return pairs


class BrainRecord:
    def __init__(self, home: Path) -> None:
        self.path = home / "brain-record.db"
        self._lock = threading.Lock()
        home.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if "meta" in tables:
                found = int(db.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()[0])
                if found != SCHEMA:
                    raise RecordError(f"brain-record.db has layout {found}; this version of the app reads layout {SCHEMA}.")
            db.executescript(TABLES)
            db.execute("INSERT OR IGNORE INTO meta VALUES ('schema', ?)", (str(SCHEMA),))

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """One connection per use, always closed (Windows keeps files locked otherwise)."""
        db = sqlite3.connect(self.path, timeout=30)
        try:
            db.execute("PRAGMA foreign_keys=ON")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    # ---- keeping up with the index ------------------------------------------------------
    def known(self, folder_id: str) -> dict[str, tuple[float, int]]:
        """path -> (mtime, size) as last recorded, for files that are still there."""
        with self._connect() as db:
            return {path: (mtime, size) for path, mtime, size in db.execute(
                "SELECT path, mtime, size FROM source WHERE folder_id = ? AND missing_at IS NULL", (folder_id,))}

    def sync_file(self, folder_id: str, path: str, mtime: float, size: int, sha256: str, passages: list[tuple[int, int, str]],
                  present: Iterable[str], tool: tuple[str, str] = ("text", "1")) -> str:
        """Record one new or changed file. present: every path now in the folder, so that a file
        whose old path is gone and whose content is the same is seen as renamed, not as new."""
        now = _now()
        with self._lock, self._connect() as db:
            row = db.execute("SELECT id, sha256, version FROM source WHERE folder_id = ? AND path = ? ORDER BY missing_at IS NOT NULL, changed_at DESC LIMIT 1",
                             (folder_id, path)).fetchone()
            if row is None and size:
                here = set(present)
                row = next(((i, s, v) for i, s, v, where in db.execute(
                    "SELECT id, sha256, version, path FROM source WHERE folder_id = ? AND sha256 = ? ORDER BY changed_at DESC", (folder_id, sha256))
                    if where not in here), None)
            if row is None:
                source_id = "s_" + secrets.token_hex(16)
                db.execute("INSERT INTO source (id, folder_id, path, mtime, size, sha256, added_at, changed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                           (source_id, folder_id, path, mtime, size, sha256, now, now))
            else:
                source_id, old_sha, version = row
                db.execute("UPDATE source SET path = ?, mtime = ?, size = ?, sha256 = ?, version = ?, changed_at = ?, missing_at = NULL WHERE id = ?",
                           (path, mtime, size, sha256, version + (old_sha != sha256), now, source_id))
            self._sync_units(db, source_id, passages, now)
            db.execute("INSERT OR IGNORE INTO derived VALUES (?, ?, ?, ?, ?, ?)",
                       (source_id, sha256, *tool, sha_text("\n\x1e\n".join(text for _a, _b, text in passages)), now))
        return source_id

    @staticmethod
    def _sync_units(db: sqlite3.Connection, source_id: str, passages: list[tuple[int, int, str]], now: str) -> None:
        old = db.execute("SELECT id, text_sha256 FROM unit WHERE source_id = ? AND gone_at IS NULL ORDER BY place", (source_id,)).fetchall()
        new = [sha_text(text) for _first, _last, text in passages]
        pairs = pair_up([sha for _id, sha in old], new)
        for place, ((first, last, _text), sha, pair) in enumerate(zip(passages, new, pairs)):
            if pair is None:
                db.execute("INSERT INTO unit (id, source_id, place, start_line, end_line, text_sha256, added_at, changed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                           ("u_" + secrets.token_hex(16), source_id, place, first, last, sha, now, now))
            elif old[pair][1] == sha:
                db.execute("UPDATE unit SET place = ?, start_line = ?, end_line = ? WHERE id = ?", (place, first, last, old[pair][0]))
            else:
                db.execute("UPDATE unit SET place = ?, start_line = ?, end_line = ?, text_sha256 = ?, version = version + 1, changed_at = ?, "
                           "status = CASE WHEN status IN ('approved','tested') THEN 'proposed' ELSE status END WHERE id = ?",
                           (place, first, last, sha, now, old[pair][0]))
        kept = {pair for pair in pairs if pair is not None}
        db.executemany("UPDATE unit SET gone_at = ? WHERE id = ?", [(now, unit_id) for a, (unit_id, _sha) in enumerate(old) if a not in kept])

    def mark_missing(self, folder_id: str, present: Iterable[str]) -> int:
        """Files that are no longer there. Their ids stay, so they come back with the file."""
        here = set(present)
        with self._lock, self._connect() as db:
            gone = [i for i, path in db.execute("SELECT id, path FROM source WHERE folder_id = ? AND missing_at IS NULL", (folder_id,)) if path not in here]
            db.executemany("UPDATE source SET missing_at = ? WHERE id = ?", [(_now(), i) for i in gone])
        return len(gone)

    def folders(self) -> set[str]:
        with self._connect() as db:
            return {row[0] for row in db.execute("SELECT DISTINCT folder_id FROM source WHERE missing_at IS NULL")}

    # ---- reading ------------------------------------------------------------------------
    def units(self, folder_ids: Iterable[str]) -> list[dict[str, Any]]:
        """Every unit a search may show: in these folders, still there, not retired or quarantined."""
        wanted = list(folder_ids)
        if not wanted:
            return []
        with self._connect() as db:
            rows = db.execute(
                "SELECT u.id, s.folder_id, s.path, u.start_line, u.end_line, u.text_sha256, u.status, u.version FROM unit u JOIN source s ON s.id = u.source_id "
                f"WHERE s.folder_id IN ({','.join('?' for _ in wanted)}) AND s.missing_at IS NULL AND u.gone_at IS NULL "
                f"AND u.status NOT IN ({','.join('?' for _ in HIDDEN)}) ORDER BY s.folder_id, s.path, u.place", (*wanted, *HIDDEN)).fetchall()
        return [dict(zip(("id", "folder_id", "path", "start_line", "end_line", "text_sha256", "status", "version"), row)) for row in rows]

    def decisions(self, unit_id: str) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute("SELECT at, actor, authority, unit_version, old_status, new_status, reason FROM decision WHERE unit_id = ? ORDER BY rowid", (unit_id,)).fetchall()
        return [dict(zip(("at", "actor", "authority", "unit_version", "old_status", "new_status", "reason"), row)) for row in rows]

    # ---- decisions ----------------------------------------------------------------------
    def decide(self, unit_id: str, status: str, *, authority: str, actor: str, reason: str, expected_version: int) -> str:
        """The one way a status changes. authority says what the caller is; only the owner may.
        The assistant has no tool for this, and the index builder is not the owner."""
        if authority != OWNER:
            raise RecordError("Only the owner can change what counts.")
        if not reason.strip():
            raise RecordError("A decision needs a reason.")
        decision_id = "d_" + secrets.token_hex(16)
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status, version, text_sha256 FROM unit WHERE id = ? AND gone_at IS NULL", (unit_id,)).fetchone()
            if row is None:
                raise RecordError("That item is not in the record.")
            if row[1] != expected_version:
                raise RecordError("The item changed since it was shown. Look at it again first.")
            if status not in MOVES[row[0]]:
                raise RecordError(f"An item can't go from {row[0]} to {status}.")
            db.execute("INSERT INTO decision VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (decision_id, _now(), actor, authority, unit_id, row[2], row[1], row[0], status, reason.strip()[:500]))
            db.execute("UPDATE unit SET status = ?, decision_id = ? WHERE id = ?", (status, decision_id, unit_id))
        return decision_id

    # ---- events -------------------------------------------------------------------------
    def event(self, event_id: str, kind: str, data: dict[str, Any], ms: float = 0.0) -> bool:
        """Add one event. The same id twice is recorded once. False when it was there already."""
        if not EVENT_ID.fullmatch(event_id) or kind not in EVENT_KINDS:
            raise RecordError("Not an event this record keeps.")
        _numbers_and_ids(data)
        with self._lock, self._connect() as db:
            return db.execute("INSERT OR IGNORE INTO event VALUES (?, ?, ?, ?, ?)",
                              (event_id, _now(), kind, round(float(ms), 1), json.dumps(data, separators=(",", ":")))).rowcount == 1

    def events(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute("SELECT id, at, kind, ms, data FROM event ORDER BY rowid DESC LIMIT ?", (limit,)).fetchall()
        return [{"id": i, "at": at, "kind": kind, "ms": ms, "data": json.loads(data)} for i, at, kind, ms, data in rows]


def _numbers_and_ids(value: Any) -> None:
    """Refuse anything that could carry words out of a chat or a note."""
    if isinstance(value, dict):
        for key, item in value.items():
            if not (isinstance(key, str) and WORD.fullmatch(key)):
                raise RecordError("Event fields have plain short names.")
            _numbers_and_ids(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _numbers_and_ids(item)
    elif isinstance(value, str):
        if not UNIT_ID.fullmatch(value):
            raise RecordError("Events hold ids and numbers, never words.")
    elif value is not None and not isinstance(value, (bool, int, float)):
        raise RecordError("Events hold ids and numbers, never words.")
