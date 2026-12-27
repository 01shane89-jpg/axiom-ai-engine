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
- Only text files up to MAX_FILE_BYTES; binary files are skipped.
- Passages are DATA. Whoever shows them to a model wraps them as untrusted content.
- The index is a copy, never the source of truth: deleting brain.db is always safe.
"""

from __future__ import annotations

import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

from . import doctext
from .fileio import is_link_or_junction
from .folders import SKIP_DIRS, VAULT_ID, FolderGrant, FolderRegistry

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
MAX_LINKS_LOOKED_AT = 60  # links checked per search when ranking them against the question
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


def word_stem(word: str) -> str:
    """A rough English stem, so a question's "memories" still counts as matching "memory" the way the
    full-text index (porter) already matched it. Only used to count matched terms, never to search."""
    for suffix, keep in (("ies", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", "")):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: len(word) - len(suffix)] + keep
    return word


def matched_terms(terms: list[str], text: str) -> list[str]:
    """The query terms a passage contains, by whole word or by stem."""
    lowered = text.lower()
    stems = {word_stem(word) for word in re.findall(r"[^\W_]{3,}", lowered)}
    return [term for term in terms if term in lowered or word_stem(term) in stems]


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
        self.available = True
        try:
            with self._connect() as db:
                db.executescript(
                    """
                    PRAGMA journal_mode=WAL;
                    CREATE TABLE IF NOT EXISTS files (folder_id TEXT, path TEXT, mtime REAL, size INTEGER, PRIMARY KEY (folder_id, path));
                    CREATE TABLE IF NOT EXISTS folders (folder_id TEXT PRIMARY KEY, indexed_at REAL, files INTEGER, skipped INTEGER);
                    CREATE VIRTUAL TABLE IF NOT EXISTS passages USING fts5(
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
                db.execute("DELETE FROM folders WHERE folder_id = ?", (gone,))
                self.progress.pop(gone, None)
        for grant in grants:
            if self._stop.is_set():
                return
            self.refresh(grant)

    def refresh(self, grant: FolderGrant) -> dict[str, Any]:
        root = Path(grant.path)
        progress = self.progress.setdefault(grant.id, {"state": "indexing", "done": 0})
        progress.update(state="indexing", done=0)
        seen: dict[str, tuple[float, int]] = {}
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
                for name in names:
                    path = Path(directory) / name
                    if grant.id == VAULT_ID and name == "Axiom Memory.md":
                        continue  # already sent in full with every message
                    if not _wanted(path) or is_link_or_junction(path):
                        continue
                    try:
                        stat = path.stat()
                    except OSError:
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
        """The best passages for a question, newest folder list applied (removed folders never show)."""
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
            matched = matched_terms(terms, passage)
            if len(matched) < min(min_terms, len(terms)):
                continue
            results.append({
                "folder_id": folder_id, "folder": allowed[folder_id].label, "path": path,
                "lines": f"{first}-{last}", "text": passage[:900], "matched": matched, "score": round(-float(score), 2),
            })
            if len(results) >= limit:
                break
        return results

    def follow_links(self, hits: list[dict[str, Any]], limit: int = 2, *, text: str = "") -> list[dict[str, Any]]:
        """Notes the found passages link to with [[Note name]] (Obsidian style), one hop.
        A note about a person that links to [[Reels]] brings in the Reels note too, which
        search alone would miss when the question doesn't use the word. With the question's
        text, a long linked note gives the passage that best matches the question, not just its
        opening lines (so a map of links to manual sections lands on the right paragraph)."""
        terms = query_terms(text)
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
        picked: list[tuple[int, int, str, tuple[Any, ...], str]] = []  # (score, order, folder, row, source)
        try:
            with self._connect() as db:
                for order, (folder_id, name, source) in enumerate(wanted[:MAX_LINKS_LOOKED_AT]):
                    if folder_id not in allowed:
                        continue
                    if not terms and len(picked) >= limit:
                        break
                    target = name if name.lower().endswith(".md") else f"{name}.md"
                    rows = db.execute(
                        "SELECT path, start_line, end_line, text FROM passages WHERE folder_id = ? AND (lower(path) = lower(?) OR lower(path) LIKE lower(?)) "
                        "ORDER BY length(path), start_line LIMIT 200",
                        (folder_id, target, f"%/{target}"),
                    ).fetchall()
                    rows = [item for item in rows if item[0] == rows[0][0]] if rows else []
                    if not rows or (folder_id, rows[0][0]) in have:
                        continue
                    row, score = rows[0], 0
                    if terms:
                        scored = [(len(matched_terms(terms, f"{name} {item[3]}")), -index) for index, item in enumerate(rows)]
                        best = max(scored)
                        score, row = best[0], rows[-best[1]]
                    picked.append((score, order, folder_id, row, source))
        except sqlite3.Error:
            pass  # what was picked before the error still counts
        # With the question, the links whose notes match it best come first; when none match, the
        # first links in the found passage, as before.
        if any(item[0] for item in picked):
            picked = sorted((item for item in picked if item[0]), key=lambda item: (-item[0], item[1]))
        for score, _order, folder_id, row, source in picked:
            if len(found) >= limit:
                break
            if (folder_id, row[0]) in have:
                continue
            have.add((folder_id, row[0]))
            found.append({
                "folder_id": folder_id, "folder": allowed[folder_id].label, "path": row[0],
                "lines": f"{row[1]}-{row[2]}", "text": row[3][:900], "matched": [], "score": 0.0, "linked_from": source,
            })
        return found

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
        except sqlite3.Error:
            pass
        for folder_id, progress in self.progress.items():
            folders.setdefault(folder_id, {}).update(state=progress["state"], done=progress["done"])
        return {"available": True, "folders": folders}
