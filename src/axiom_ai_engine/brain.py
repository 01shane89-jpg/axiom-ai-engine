"""The file brain: a search index of the person's approved folders, kept on this computer.

The engine reads each approved folder once, in the background, splits text files into
short passages and keeps them in a SQLite full-text index (home/index/brain.db). After
that, finding the right paragraphs for a question takes milliseconds instead of reading
whole files. It re-checks folders every couple of minutes and only re-reads files whose
size or modified time changed.

Rules:
- Only approved folders are indexed. When a folder is removed, its passages are deleted.
- Links and junctions are not followed; the same skip list as the file tools applies.
- The engine's own data folder (chats, memory, this index) is never indexed.
- The memory vault (an Obsidian vault, if the person set one) is indexed like a folder, and
  [[wikilinks]] in found passages are followed one hop to pull in the linked notes.
- Only text files up to MAX_FILE_BYTES, and documents (doctext.py); other binary files are skipped.
- The words in the vault's pictures are read too (picturetext.py), by the background thread only, so a
  search never waits for it. Only the vault: an approved folder can hold years of photos. Their words have
  an index of their own, with what read them and when: a picture that fits a question well comes along
  after the notes, marked as read by machine, and never takes a note's place or changes how notes rank.
- A file with its own text copy beside it (plan.xlsx and plan.xlsx.md) is left to that copy.
- Passages are DATA. Whoever shows them to a model wraps them as untrusted content.
- The index is a copy, never the source of truth: deleting brain.db is always safe.
"""

from __future__ import annotations

import math
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

from . import doctext, picturetext
from .fileio import is_link_or_junction
from .folders import ONLINE_ONLY, SKIP_DIRS, VAULT_ID, FolderGrant, FolderRegistry

TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".rst", ".csv", ".tsv", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".xml", ".html", ".htm", ".css", ".scss", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".py", ".pyi", ".rs",
    ".go", ".java", ".kt", ".c", ".h", ".cpp", ".hpp", ".cc", ".cs", ".rb", ".php", ".swift", ".sql", ".sh",
    ".ps1", ".psm1", ".bat", ".cmd", ".lua", ".r", ".tex", ".srt", ".vtt", ".env.example",
}
MAX_FILE_BYTES = 1024 * 1024
MAX_FILES_PER_FOLDER = 20_000
PASSAGE_CHARS = 1000
WIKILINK = re.compile(r"\[\[([^\]|#\n]{1,120})(?:[#|][^\]\n]*)?\]\]")
RESCAN_SECONDS = 120
VAULT_FRESH_SECONDS = 30  # a search re-checks the vault (small, mtime-only) at most this often
STOPWORDS = set(
    "the and for are but not you your yours with this that these those from have has had was were will would "
    "can could should what when where which who whom why how all any about into over than then them they their "
    "there here its it's our out per via also just like some such only very more most much many make made does "
    "did done doing being been get got let lets please tell show give find know need want use using used one two "
    "is it in on of to a an as at be by do if me my no or so up we us i".split()
)


def query_terms(text: str, limit: int = 12) -> list[str]:
    """The words worth searching for: three letters or more, not common filler."""
    seen: list[str] = []
    for word in re.findall(r"[^\W_]{3,}", str(text or "").lower()):
        if word not in STOPWORDS and word not in seen:
            seen.append(word)
        if len(seen) >= limit:
            break
    return seen


def split_passages(text: str) -> list[tuple[int, int, str]]:
    """Split text into passages of about PASSAGE_CHARS, preferring blank lines as breaks.
    Returns (first line, last line, text), lines counted from 1."""
    passages: list[tuple[int, int, str]] = []
    lines = text.splitlines()
    start, size, buffer = 1, 0, []
    for number, line in enumerate(lines, 1):
        buffer.append(line)
        size += len(line) + 1
        at_break = not line.strip() and size >= PASSAGE_CHARS * 0.6
        if size >= PASSAGE_CHARS or at_break:
            chunk = "\n".join(buffer).strip()
            if chunk:
                passages.append((start, number, chunk[: PASSAGE_CHARS * 2]))
            start, size, buffer = number + 1, 0, []
    chunk = "\n".join(buffer).strip()
    if chunk:
        passages.append((start, len(lines), chunk[: PASSAGE_CHARS * 2]))
    return passages


def _wanted(path: Path) -> bool:
    name = path.name.lower()
    return path.suffix.lower() in TEXT_EXTENSIONS or path.suffix.lower() in doctext.DOC_EXTENSIONS or name.endswith(".env.example") or name in ("readme", "license", "makefile", "dockerfile")


def _has_text_copy(path: Path, names: set[str]) -> bool:
    return f"{path.name.lower()}.md" in names or f"{path.name.lower()}.txt" in names


class FileIndex:
    def __init__(self, home: Path, registry: FolderRegistry, vault: Callable[[], str] | None = None) -> None:
        self.dir = home / "index"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.dir / "brain.db"
        self.registry = registry
        self._vault = vault or (lambda: "")
        # The engine's own data (saved chats, memory, the index itself) is never indexed,
        # even if the person adds a folder that contains it.
        self.home = home.resolve()
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._vault_checked = float("-inf")
        # Documents stored with no text get one more read per app start: a PDF that failed before
        # the reader could open it (encrypted, 27 Dec: 26 of 42 library PDFs) isn't stuck empty for good.
        self._retried: set[tuple[str, str]] = set()
        self.progress: dict[str, dict[str, Any]] = {}
        self._pictures: dict[str, dict[str, tuple[float, int]]] = {}  # folder id -> the pictures the last walk saw
        self._unread: set[tuple[str, str, tuple[float, int]]] = set()  # pictures that failed: tried again after a restart
        self._picture_reader = True  # until a first try finds this computer has none
        self.available = True
        try:
            with self._connect() as db:
                db.executescript(
                    """
                    PRAGMA journal_mode=WAL;
                    CREATE TABLE IF NOT EXISTS files (folder_id TEXT, path TEXT, mtime REAL, size INTEGER, PRIMARY KEY (folder_id, path));
                    CREATE TABLE IF NOT EXISTS folders (folder_id TEXT PRIMARY KEY, indexed_at REAL, files INTEGER, skipped INTEGER);
                    CREATE TABLE IF NOT EXISTS pictures (folder_id TEXT, path TEXT, mtime REAL, size INTEGER, tool TEXT, version TEXT, read_at REAL,
                        has_text INTEGER, PRIMARY KEY (folder_id, path));
                    """
                )
                columns = [row[1] for row in db.execute("PRAGMA table_info(passages)")]
                if "title" in columns:
                    # Index from the short-lived title version: plain bm25 would still rank
                    # on its titles, so start it again (in the background, as usual).
                    db.execute("DROP TABLE passages")
                    db.execute("DELETE FROM files")
                    db.execute("DELETE FROM folders")
                db.executescript(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS passages USING fts5(
                        text, folder_id UNINDEXED, path UNINDEXED, start_line UNINDEXED, end_line UNINDEXED,
                        tokenize = 'porter unicode61 remove_diacritics 2'
                    );
                    CREATE VIRTUAL TABLE IF NOT EXISTS picture_passages USING fts5(
                        text, folder_id UNINDEXED, path UNINDEXED, start_line UNINDEXED, end_line UNINDEXED,
                        tokenize = 'porter unicode61 remove_diacritics 2'
                    );
                    """
                )
        except sqlite3.Error:
            # A Python without full-text search: the engine still works, just without the index.
            self.available = False

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """One connection per use, always closed (Windows keeps files locked otherwise)."""
        db = sqlite3.connect(self.db_path, timeout=30)
        try:
            db.execute("PRAGMA busy_timeout=30000")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    # ---- background work --------------------------------------------------------------
    def start(self) -> None:
        if not self.available or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="file-brain", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def poke(self) -> None:
        """Re-check folders now (a folder was added or removed)."""
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.refresh_all()
            except Exception:  # never let the index take the app down
                pass
            self._wake.wait(RESCAN_SECONDS)
            self._wake.clear()

    def sources(self) -> list[FolderGrant]:
        """Approved folders, plus the memory vault (an Obsidian vault) when one is set."""
        grants = self.registry.list()
        vault = self._vault()
        if vault and Path(vault).is_dir() and not any(Path(grant.path) == Path(vault) for grant in grants):
            grants.append(FolderGrant(id=VAULT_ID, path=vault, mode="read", label="Vault", created_at=""))
        return grants

    def refresh_all(self) -> None:
        grants = self.sources()
        with self._lock, self._connect() as db:
            known = {row[0] for row in db.execute("SELECT folder_id FROM folders")} | {row[0] for row in db.execute("SELECT DISTINCT folder_id FROM files")}
            for gone in known - {grant.id for grant in grants}:
                db.execute("DELETE FROM passages WHERE folder_id = ?", (gone,))
                db.execute("DELETE FROM files WHERE folder_id = ?", (gone,))
                db.execute("DELETE FROM picture_passages WHERE folder_id = ?", (gone,))
                db.execute("DELETE FROM pictures WHERE folder_id = ?", (gone,))
                db.execute("DELETE FROM folders WHERE folder_id = ?", (gone,))
                self.progress.pop(gone, None)
        for grant in grants:
            if self._stop.is_set():
                return
            self.refresh(grant)
        for grant in grants:
            if self._is_vault(grant):
                self.read_pictures(grant)

    def _is_vault(self, grant: FolderGrant) -> bool:
        vault = self._vault()
        return grant.id == VAULT_ID or bool(vault) and Path(grant.path) == Path(vault)

    def read_pictures(self, grant: FolderGrant) -> int:
        """Read the words in pictures that are new or changed, a few at a time. The reading happens outside
        the lock, so searches and the quick re-check of the vault go on meanwhile."""
        seen = self._pictures.get(grant.id, {})
        with self._lock, self._connect() as db:
            stored = {row[0]: (row[1], row[2]) for row in db.execute("SELECT path, mtime, size FROM pictures WHERE folder_id = ?", (grant.id,))}
            for relative in set(stored) - set(seen):
                db.execute("DELETE FROM picture_passages WHERE folder_id = ? AND path = ?", (grant.id, relative))
                db.execute("DELETE FROM pictures WHERE folder_id = ? AND path = ?", (grant.id, relative))
        waiting = [relative for relative, signature in seen.items()
                   if stored.get(relative) != signature and (grant.id, relative, signature) not in self._unread]
        done = 0
        while waiting and self._picture_reader and not self._stop.is_set():
            batch = waiting[:picturetext.BATCH]
            reading = picturetext.read([Path(grant.path) / relative for relative in batch])
            if not reading.tool:
                self._picture_reader = False
                break
            with self._lock, self._connect() as db:
                for number, text in reading.text.items():
                    relative = batch[number]
                    db.execute("DELETE FROM picture_passages WHERE folder_id = ? AND path = ?", (grant.id, relative))
                    if text is None:
                        self._unread.add((grant.id, relative, seen[relative]))
                        db.execute("DELETE FROM pictures WHERE folder_id = ? AND path = ?", (grant.id, relative))
                        continue
                    db.executemany(
                        "INSERT INTO picture_passages (text, folder_id, path, start_line, end_line) VALUES (?, ?, ?, ?, ?)",
                        [(chunk, grant.id, relative, first, last) for first, last, chunk in split_passages(text)],
                    )
                    db.execute("INSERT OR REPLACE INTO pictures VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                               (grant.id, relative, *seen[relative], reading.tool, reading.version, time.time(), int(bool(text))))
            done += len(reading.text)
            read = {batch[number] for number in reading.text}
            waiting = [relative for relative in waiting if relative not in read]
        return done

    def refresh(self, grant: FolderGrant) -> dict[str, Any]:
        root = Path(grant.path)
        progress = self.progress.setdefault(grant.id, {"state": "indexing", "done": 0})
        progress.update(state="indexing", done=0)
        seen: dict[str, tuple[float, int]] = {}
        pictures: dict[str, tuple[float, int]] = {}
        in_vault = self._is_vault(grant)
        skipped = 0
        if root.is_dir() and not is_link_or_junction(root):
            for directory, folders, names in os.walk(root):
                folders[:] = [
                    name for name in folders
                    if name not in SKIP_DIRS and not name.startswith(".") and not name.endswith(".egg-info")
                    and not is_link_or_junction(Path(directory) / name)
                    and (Path(directory) / name).resolve() != self.home
                ]
                if Path(directory).resolve() == self.home:
                    continue
                lowered = {name.lower() for name in names}
                for name in names:
                    path = Path(directory) / name
                    if grant.id == VAULT_ID and name == "Axiom Memory.md":
                        continue  # already sent in full with every message
                    suffix = path.suffix.lower()
                    picture = in_vault and suffix in picturetext.PICTURE_EXTENSIONS
                    if not (picture or _wanted(path)) or is_link_or_junction(path):
                        continue
                    if (picture or suffix in doctext.COPIED_EXTENSIONS) and _has_text_copy(path, lowered):
                        continue
                    try:
                        stat = path.stat()
                    except OSError:
                        continue
                    if picture:
                        # A picture that is only in OneDrive's cloud waits until it is on this computer.
                        if stat.st_size <= picturetext.MAX_PICTURE_BYTES and not getattr(stat, "st_file_attributes", 0) & ONLINE_ONLY:
                            pictures[path.relative_to(root).as_posix()] = (stat.st_mtime, stat.st_size)
                        continue
                    if stat.st_size > (doctext.MAX_DOC_BYTES if path.suffix.lower() in doctext.DOC_EXTENSIONS else MAX_FILE_BYTES):
                        skipped += 1
                        continue
                    seen[path.relative_to(root).as_posix()] = (stat.st_mtime, stat.st_size)
                    if len(seen) >= MAX_FILES_PER_FOLDER:
                        break
                if len(seen) >= MAX_FILES_PER_FOLDER:
                    skipped += 1
                    break
        self._pictures[grant.id] = pictures
        with self._lock, self._connect() as db:
            stored = {row[0]: (row[1], row[2]) for row in db.execute("SELECT path, mtime, size FROM files WHERE folder_id = ?", (grant.id,))}
            for relative in set(stored) - set(seen):
                db.execute("DELETE FROM passages WHERE folder_id = ? AND path = ?", (grant.id, relative))
                db.execute("DELETE FROM files WHERE folder_id = ? AND path = ?", (grant.id, relative))
            changed = [relative for relative, signature in seen.items() if stored.get(relative) != signature]
            empty = {row[0] for row in db.execute(
                "SELECT path FROM files WHERE folder_id = ? AND path NOT IN (SELECT DISTINCT path FROM passages WHERE folder_id = ?)",
                (grant.id, grant.id))}
            for relative in sorted(empty):
                if (relative in seen and relative not in changed and (grant.id, relative) not in self._retried
                        and Path(relative).suffix.lower() in doctext.DOC_EXTENSIONS):
                    self._retried.add((grant.id, relative))
                    changed.append(relative)
            for count, relative in enumerate(changed, 1):
                if self._stop.is_set():
                    break
                text, _why = self._read(root / relative)
                self._retried.add((grant.id, relative))  # read in this start: no extra retry needed
                db.execute("DELETE FROM passages WHERE folder_id = ? AND path = ?", (grant.id, relative))
                if text is None:
                    skipped += 1
                else:
                    db.executemany(
                        "INSERT INTO passages (text, folder_id, path, start_line, end_line) VALUES (?, ?, ?, ?, ?)",
                        [(chunk, grant.id, relative, first, last) for first, last, chunk in split_passages(text)],
                    )
                db.execute("INSERT OR REPLACE INTO files (folder_id, path, mtime, size) VALUES (?, ?, ?, ?)", (grant.id, relative, *seen[relative]))
                progress["done"] = count
                if count % 200 == 0:
                    db.commit()
            db.execute("INSERT OR REPLACE INTO folders (folder_id, indexed_at, files, skipped) VALUES (?, ?, ?, ?)", (grant.id, time.time(), len(seen), skipped))
        progress.update(state="ready", done=len(changed))
        return {"files": len(seen), "changed": len(changed), "skipped": skipped}

    def _fresh_vault(self, grant: FolderGrant | None) -> None:
        """Notes just added to the vault (by Sam, Obsidian or a copy) are found on the next search, not after the
        next background rescan. Only the vault: it is small and only changed files are re-read."""
        now = time.monotonic()
        if grant is None or now - self._vault_checked < VAULT_FRESH_SECONDS:
            return
        self._vault_checked = now
        try:
            self.refresh(grant)
        except Exception:  # a search must never fail because the index could not be updated
            pass

    @staticmethod
    def _read(path: Path) -> tuple[str | None, str]:
        """(text, "") or (None, why); why "encrypted" means a PDF this computer can't open yet."""
        if path.suffix.lower() in doctext.DOC_EXTENSIONS:
            return doctext.extract_why(path)
        try:
            data = path.read_bytes()
        except OSError:
            return None, "unreadable"
        if b"\x00" in data[:8192]:
            return None, "unreadable"
        return data.decode("utf-8", errors="replace"), ""

    # ---- questions --------------------------------------------------------------------
    def search(self, text: str, folder_ids: list[str] | None = None, limit: int = 6, *, min_terms: int = 1) -> list[dict[str, Any]]:
        """The best passages for a question, newest folder list applied (removed folders never show).
        Words from pictures that fit it well come after them, on top of the limit."""
        if not self.available:
            return []
        terms = query_terms(text)
        if not terms:
            return []
        allowed = {grant.id: grant for grant in self.sources()}
        if folder_ids is not None:
            allowed = {key: value for key, value in allowed.items() if key in folder_ids}
        if not allowed:
            return []
        self._fresh_vault(allowed.get(VAULT_ID))
        match = " OR ".join(f'"{term}"' for term in terms)
        marks = ",".join("?" for _ in allowed)
        try:
            with self._connect() as db:
                rows = db.execute(
                    f"SELECT folder_id, path, start_line, end_line, text, bm25(passages) FROM passages "
                    f"WHERE passages MATCH ? AND folder_id IN ({marks}) ORDER BY bm25(passages) LIMIT ?",
                    (match, *allowed, max(limit * 4, 20)),
                ).fetchall()
        except sqlite3.Error:
            return []
        results = []
        for folder_id, path, first, last, passage, score in rows:
            lowered = passage.lower()
            matched = [term for term in terms if term in lowered]
            if len(matched) < min(min_terms, len(terms)):
                continue
            results.append({
                "folder_id": folder_id, "folder": allowed[folder_id].label, "path": path,
                "lines": f"{first}-{last}", "text": passage[:900], "matched": matched, "score": round(-float(score), 2),
            })
            if len(results) >= limit:
                break
        return results + self._picture_hits(match, terms, allowed, max(1, limit // 3))

    def _picture_hits(self, match: str, terms: list[str], allowed: dict[str, FolderGrant], limit: int) -> list[dict[str, Any]]:
        """Pictures with most of the question's words in one place. One or two shared words are not enough:
        a screenshot of a website has "check" and "laptop" in it too."""
        need = max(min(3, len(terms)), math.ceil(len(terms) * 0.6))
        if need < 2:
            return []
        marks = ",".join("?" for _ in allowed)
        try:
            with self._connect() as db:
                rows = db.execute(
                    f"SELECT p.folder_id, p.path, p.start_line, p.end_line, p.text, bm25(picture_passages), i.tool, i.read_at "
                    f"FROM picture_passages p JOIN pictures i ON i.folder_id = p.folder_id AND i.path = p.path "
                    f"WHERE picture_passages MATCH ? AND p.folder_id IN ({marks}) ORDER BY bm25(picture_passages) LIMIT 20",
                    (match, *allowed),
                ).fetchall()
        except sqlite3.Error:
            return []
        results: dict[tuple[str, str], dict[str, Any]] = {}
        for folder_id, path, first, last, passage, score, tool, read_at in rows:
            lowered = passage.lower()
            matched = [term for term in terms if term in lowered]
            if len(matched) < need or (folder_id, path) in results:
                continue
            results[folder_id, path] = {
                "folder_id": folder_id, "folder": allowed[folder_id].label, "path": path,
                "lines": f"{first}-{last}", "text": passage[:900], "matched": matched, "score": round(-float(score), 2),
                "machine_read": f"words in a picture, read by {tool} on {time.strftime('%Y-%m-%d', time.localtime(read_at))}; they can be wrong or out of order",
            }
            if len(results) >= limit:
                break
        return list(results.values())

    def follow_links(self, hits: list[dict[str, Any]], limit: int = 2) -> list[dict[str, Any]]:
        """Notes the found passages link to with [[Note name]] (Obsidian style), one hop.
        A note about a person that links to [[Reels]] brings in the Reels note too, which
        search alone would miss when the question doesn't use the word."""
        if not self.available or not hits:
            return []
        allowed = {grant.id: grant for grant in self.sources()}
        have = {(hit["folder_id"], hit["path"]) for hit in hits}
        wanted: list[tuple[str, str, str]] = []
        for hit in hits:
            for name in WIKILINK.findall(hit["text"]):
                name = name.strip()
                if name and (hit["folder_id"], name) not in [(item[0], item[1]) for item in wanted]:
                    wanted.append((hit["folder_id"], name, hit["path"]))
        found: list[dict[str, Any]] = []
        try:
            with self._connect() as db:
                for folder_id, name, source in wanted:
                    if len(found) >= limit or folder_id not in allowed:
                        break
                    target = name if name.lower().endswith(".md") else f"{name}.md"
                    row = db.execute(
                        "SELECT path, start_line, end_line, text FROM passages WHERE folder_id = ? AND (lower(path) = lower(?) OR lower(path) LIKE lower(?)) "
                        "ORDER BY length(path), start_line LIMIT 1",
                        (folder_id, target, f"%/{target}"),
                    ).fetchone()
                    if row and (folder_id, row[0]) not in have:
                        have.add((folder_id, row[0]))
                        found.append({
                            "folder_id": folder_id, "folder": allowed[folder_id].label, "path": row[0],
                            "lines": f"{row[1]}-{row[2]}", "text": row[3][:900], "matched": [], "score": 0.0, "linked_from": source,
                        })
        except sqlite3.Error:
            return found
        return found

    def stored_files(self, folder_id: str) -> dict[str, tuple[float, int]]:
        """path -> (mtime, size) of every indexed file in a folder (for the brain record)."""
        with self._connect() as db:
            return {row[0]: (row[1], row[2]) for row in db.execute("SELECT path, mtime, size FROM files WHERE folder_id = ?", (folder_id,))}

    def stored_passages(self, folder_id: str, path: str) -> list[tuple[int, int, str]]:
        """(first line, last line, text) of one indexed file, in reading order."""
        with self._connect() as db:
            return [tuple(row) for row in db.execute(
                "SELECT start_line, end_line, text FROM passages WHERE folder_id = ? AND path = ? ORDER BY start_line, rowid", (folder_id, path))]

    def status(self) -> dict[str, Any]:
        if not self.available:
            return {"available": False, "folders": {}}
        folders: dict[str, Any] = {}
        try:
            with self._connect() as db:
                for folder_id, indexed_at, files, skipped in db.execute("SELECT folder_id, indexed_at, files, skipped FROM folders"):
                    folders[folder_id] = {"indexed_at": indexed_at, "files": files, "skipped": skipped}
                for folder_id, count in db.execute("SELECT folder_id, count(*) FROM passages GROUP BY folder_id"):
                    folders.setdefault(folder_id, {})["passages"] = count
                for folder_id, count, with_words in db.execute("SELECT folder_id, count(*), sum(has_text) FROM pictures GROUP BY folder_id"):
                    folders.setdefault(folder_id, {})["pictures"] = {"read": count, "with_words": with_words}
        except sqlite3.Error:
            pass
        for folder_id, progress in self.progress.items():
            folders.setdefault(folder_id, {}).update(state=progress["state"], done=progress["done"])
        return {"available": True, "folders": folders}
