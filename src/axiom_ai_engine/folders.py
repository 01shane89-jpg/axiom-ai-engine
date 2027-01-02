"""Folders the person has approved, and the file tools the AI may use inside them.

Rules that hold for every tool:
- Deny by default. The AI can only touch folders the person added, by their id.
- Paths are relative to the approved folder. Absolute paths, "..", drive letters,
  Windows alternate data streams and links/junctions that lead elsewhere are refused.
- Three modes:
    read  - list, read, search, file info.
    draft - read, plus write NEW files into an "AI drafts" subfolder. Never overwrites.
    code  - read, plus create, edit and overwrite files anywhere in the folder (except
            inside .git), and run commands there after the person allows each one.
            Every change keeps a backup so it can be undone.
"""

from __future__ import annotations

import fnmatch
import functools
import inspect
import io
import json
import os
import re
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Callable
from uuid import uuid4

from . import doctext
from .fileio import atomic_write_bytes, atomic_write_json, is_link_or_junction
from .safety import envelope_lines, wrap_untrusted

MODES = ("read", "draft", "code")
DRAFTS_FOLDER = "AI drafts"
MAX_READ_BYTES = 512 * 1024
MAX_WRITE_BYTES = 2 * 1024 * 1024
MAX_LIST_ENTRIES = 500
MAX_SEARCH_RESULTS = 60
MAX_SEARCH_FILES = 4000
MAX_SEARCH_FILE_BYTES = 2 * 1024 * 1024
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache", "dist", "build", ".next", "target"}
# Drafts must never be something that runs when double-clicked.
BLOCKED_DRAFT_SUFFIXES = {
    ".exe", ".dll", ".bat", ".cmd", ".com", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse",
    ".wsf", ".wsh", ".msi", ".msp", ".scr", ".lnk", ".url", ".hta", ".cpl", ".jar", ".reg",
    ".sh", ".app", ".pif", ".inf", ".sys", ".drv",
}
_RESERVED_WINDOWS_NAMES = {"con", "prn", "aux", "nul", *{f"com{i}" for i in range(1, 10)}, *{f"lpt{i}" for i in range(1, 10)}}


class FolderError(ValueError):
    """A refused file operation. The message is shown to the AI and the person."""


@dataclass
class FolderGrant:
    id: str
    path: str
    mode: str
    label: str
    created_at: str


VAULT_ID = "vault"
CHANGE_ID = re.compile(r"c\d{1,20}[0-9a-f]{6}")
COMPUTER_ID = "computer"  # the whole computer, when the person switched that on (computer.py)
OTHER_ID = "other-computer"  # another computer of the person's, while it is connected (other_computer.py)
SECOND_OTHER_ID = "other-computer-2"  # and one more
OTHER_IDS = (OTHER_ID, SECOND_OTHER_ID)
NAME_SEARCH_SECONDS = 8.0
FOLDER_SEARCH_SECONDS = 15.0  # one folder: stop on time rather than after a fixed number of files
MAX_FOLDER_SEARCH_FILES = 60000
MATCHES_PER_FILE = 5
# Searched last inside a folder, so code and notes are reached before bulk data.
BULKY_DIRS = {"data", "datasets", "assets", "static", "public", "vendor", "third_party", "fixtures", "samples",
              "logs", "cache", ".cache", "coverage", "out", "tmp", "docs", "media", "images", "img", "archive", "backups"}
# Windows marks files that are only in the cloud (OneDrive): offline, recall on open, recall on data access.
ONLINE_ONLY = 0x1000 | 0x40000 | 0x400000
NO_TEXT_INSIDE = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".ico", ".mp3", ".wav", ".m4a", ".flac", ".mp4", ".mov", ".avi", ".mkv", ".webm", ".zip", ".7z", ".rar",
    ".gz", ".exe", ".msi", ".dll", ".iso", ".vdi", ".gguf", ".onnx", ".bin", ".safetensors", ".pdf", ".docx", ".xlsx", ".pptx", ".psd", ".ttf", ".woff2",
}
SEARCH_FIRST = ("documents", "desktop", "onedrive", "downloads", "pictures", "videos")


class FolderRegistry:
    def __init__(self, home: Path, vault: Callable[[], str] | None = None, computer: Any = None, others: tuple[Any, ...] = ()) -> None:
        self.computer = computer
        self.others = others
        self.path = home / "folders.json"
        self._lock = threading.Lock()
        # The memory vault (an Obsidian vault, Settings > Memory). The AI may read it
        # like a read-only folder; it is not listed in the sidebar's folders.
        self._vault = vault or (lambda: "")

    def other(self, folder_id: str) -> Any:
        """The other computer with this folder id, connected or not."""
        return next((other for other in self.others if other.id == folder_id), None)

    def vault_grant(self, grants: list[FolderGrant] | None = None) -> FolderGrant | None:
        vault = str(self._vault() or "").strip()
        if not vault:
            return None
        root = Path(vault)
        if not root.is_absolute() or is_link_or_junction(root) or not root.is_dir():
            return None
        if any(Path(grant.path) == root for grant in (grants if grants is not None else self.list())):
            return None  # the person also added it as a folder: use that grant
        return FolderGrant(id=VAULT_ID, path=str(root), mode="read", label="Memory vault", created_at="")

    def for_agents(self) -> list[FolderGrant]:
        """The folders the AI may use: the approved folders, the memory vault and, when the
        person switched it on, the whole computer and the other ones that are connected."""
        grants = self.list()
        more = (self.vault_grant(grants), self.computer.grant() if self.computer else None, *(other.grant() for other in self.others))
        return grants + [grant for grant in more if grant]

    def _load(self) -> list[FolderGrant]:
        if not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return [FolderGrant(**item) for item in raw.get("folders", []) if item.get("mode") in MODES]
        except (OSError, json.JSONDecodeError, TypeError):
            return []

    def list(self) -> list[FolderGrant]:
        with self._lock:
            return self._load()

    def get(self, folder_id: str) -> FolderGrant:
        for grant in self.for_agents():
            if grant.id == folder_id:
                return grant
        raise FolderError(f"No approved folder with id '{folder_id}'. Use one of the folder ids you were given.")

    def add(self, path: str, mode: str, label: str = "") -> FolderGrant:
        if mode not in MODES:
            raise FolderError(f"Mode must be one of {', '.join(MODES)}.")
        candidate = Path(str(path).strip().strip('"')).expanduser()
        if not candidate.is_absolute():
            raise FolderError("Give the full path of the folder.")
        if is_link_or_junction(candidate):
            raise FolderError("That folder is a link or junction. Add the real folder instead.")
        root = candidate.resolve()
        if not root.is_dir():
            raise FolderError("That folder does not exist.")
        if root == Path(root.anchor):
            raise FolderError("A whole drive cannot be added. Pick a folder.")
        if root == Path.home().resolve():
            raise FolderError("Your whole home folder cannot be added. Pick a folder inside it.")
        grant = FolderGrant(
            id=f"f{uuid4().hex[:8]}",
            path=str(root),
            mode=mode,
            label=(label.strip() or root.name)[:80],
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        with self._lock:
            grants = [item for item in self._load() if Path(item.path) != root]
            grants.append(grant)
            atomic_write_json(self.path, {"folders": [asdict(item) for item in grants]})
        return grant

    def remove(self, folder_id: str) -> bool:
        with self._lock:
            grants = self._load()
            kept = [item for item in grants if item.id != folder_id]
            atomic_write_json(self.path, {"folders": [asdict(item) for item in kept]})
            return len(kept) != len(grants)


def _relative_parts(relative: str) -> list[str]:
    text = str(relative or ".").strip()
    if "\x00" in text:
        raise FolderError("Path contains a null character.")
    if text.startswith(("/", "\\")) or PureWindowsPath(text).drive or PureWindowsPath(text).is_absolute():
        raise FolderError("Use a path relative to the approved folder, not a full path.")
    parts = [part for part in re.split(r"[\\/]+", text) if part not in ("", ".")]
    for part in parts:
        if part == "..":
            raise FolderError("'..' is not allowed. Stay inside the approved folder.")
        if ":" in part:
            raise FolderError("':' is not allowed in a path.")
        if part.split(".")[0].lower() in _RESERVED_WINDOWS_NAMES:
            raise FolderError(f"'{part}' is a reserved Windows name.")
    return parts


def resolve_inside(root: Path, relative: str) -> Path:
    """Turn a relative path into a real path inside root, refusing anything that escapes."""

    parts = _relative_parts(relative)
    current = root
    for part in parts:
        current = current / part
        if is_link_or_junction(current):
            raise FolderError(f"'{PurePosixPath(*parts)}' goes through a link or junction, which is not followed.")
    resolved = current.resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError as error:
        raise FolderError("That path leads outside the approved folder.") from error
    return resolved


def _search_order(name: str) -> tuple[int, str]:
    """The person's own places first, so a search that runs out of time has seen those."""
    low = name.lower()
    return next((at for at, first in enumerate(SEARCH_FIRST) if low.startswith(first)), len(SEARCH_FIRST)), low


def _display(root: Path, path: Path) -> str:
    relative = path.relative_to(root).as_posix()
    return relative or "."


def _looks_binary(sample: bytes) -> bool:
    return b"\x00" in sample[:8192]


def _there_too(tool: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """For another computer, hand the step to the helper there: it applies these same rules on its side."""
    signature = inspect.signature(tool)

    @functools.wraps(tool)
    def step(self: "FileTools", folder_id: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        other = self.registry.other(folder_id)
        if other is None:
            return tool(self, folder_id, *args, **kwargs)
        given = dict(signature.bind(self, folder_id, *args, **kwargs).arguments)
        for name in ("self", "folder_id"):
            given.pop(name)
        run_id, approver = given.pop("run_id", ""), given.pop("approver", None)
        result = other.file_tool(tool.__name__, given, approver)
        if "change_id" in result:
            self._note_change_there(run_id, folder_id, result)
        return result

    return step


class FileTools:
    """The tools the AI calls. Each returns (result_for_model, summary_for_person, meta)."""

    def __init__(self, registry: FolderRegistry, backups_home: Path) -> None:
        self.registry = registry
        self.backups_home = backups_home

    # ---- helpers -------------------------------------------------------------------
    def _grant(self, folder_id: str, *, need: str = "read") -> tuple[FolderGrant, Path]:
        grant = self.registry.get(folder_id)
        if grant.id in OTHER_IDS:
            raise FolderError(f"That doesn't work on {grant.label}. Use the file tools or run_command there.")
        root = Path(grant.path)
        if not root.is_dir():
            raise FolderError(f"The folder '{grant.label}' is no longer there.")
        if need == "draft" and grant.mode not in ("draft", "code"):
            raise FolderError(f"'{grant.label}' is read-only. The person must give it draft or code access first.")
        if need == "code" and grant.mode != "code":
            raise FolderError(f"'{grant.label}' does not have code access. The person must switch it to code mode first.")
        return grant, root.resolve()

    def _open(self, grant: FolderGrant, root: Path, path: str) -> Path:
        """The real path for a relative one, refused when it is off limits on the whole computer."""
        target = resolve_inside(root, path)
        if grant.id == COMPUTER_ID and (reason := self.registry.computer.secret(target)):
            raise FolderError(reason)
        return target

    def _hidden(self, grant: FolderGrant, path: Path) -> bool:
        return grant.id == COMPUTER_ID and bool(self.registry.computer.secret(path))

    def _may_change(self, grant: FolderGrant, target: Path, approver: Callable[[Any], str] | None, what: str, text: str, *, replaces: bool = False) -> None:
        """On the whole computer: some places never change, and some changes wait for a yes."""
        if grant.id != COMPUTER_ID:
            return
        computer = self.registry.computer
        if reason := computer.secret(target) or computer.fixed(target):
            raise FolderError(reason)
        if reason := computer.asks(target, replaces):
            from .computer import FileRequest

            shown = text if len(text) <= 3000 else f"{text[:3000]}\n… and {len(text) - 3000} more characters"
            if approver is None or approver(FileRequest(command=f"{what} {target}\n({reason})\n\n{shown}", folder_label=grant.label)) == "deny":
                raise FolderError("The person did not allow this change. Don't retry it or look for another way.")

    # ---- read tools ----------------------------------------------------------------
    @_there_too
    def list_folder(self, folder_id: str, path: str = ".") -> dict[str, Any]:
        grant, root = self._grant(folder_id)
        target = self._open(grant, root, path)
        if not target.is_dir():
            raise FolderError("That is not a folder.")
        entries = []
        truncated = False
        for child in sorted(target.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower())):
            if len(entries) >= MAX_LIST_ENTRIES:
                truncated = True
                break
            if self._hidden(grant, child):
                continue
            link = is_link_or_junction(child)
            kind = "link" if link else ("folder" if child.is_dir() else "file")
            entry: dict[str, Any] = {"name": child.name, "type": kind}
            if kind == "file":
                try:
                    entry["bytes"] = child.stat().st_size
                except OSError:
                    pass
            entries.append(entry)
        return {"folder": grant.label, "path": _display(root, target), "entries": entries, "truncated": truncated}

    @_there_too
    def read_file(self, folder_id: str, path: str, offset: int = 0, max_bytes: int = MAX_READ_BYTES, start_line: int | None = None,
                  page: int | None = None) -> dict[str, Any]:
        """Read part of a text file: from a byte offset, or from a line number (1 = first line).
        PDF and Word files are read as their extracted text (with [page N] lines in PDFs); page jumps to a PDF page."""
        grant, root = self._grant(folder_id)
        target = self._open(grant, root, path)
        if not target.is_file():
            raise FolderError("That file does not exist.")
        document = target.suffix.lower() in doctext.DOC_EXTENSIONS
        if document:
            text, why = _document_text(target)
            if text is None:
                # Said plainly, because on the laptop (writing bench, 27 Dec) the model went on to
                # describe and cite documents it had failed to open.
                unread = " Its text isn't available, so don't describe, quote or cite it as if you had read it; say you couldn't open it."
                if why == "encrypted":
                    raise FolderError("That PDF is encrypted, and opening it needs the 'cryptography' package on this computer "
                                      "(the engine's 'documents' extra installs it)." + unread)
                hint = " (PDF reading needs the optional 'documents' extra: pypdf)" if target.suffix.lower() == ".pdf" and not doctext.pdf_available() else ""
                raise FolderError(f"That document's text can't be read (scanned, damaged, too big or too slow){hint}.{unread}")
            body = text.encode("utf-8")
            if page is not None:
                marker = re.search(rf"^\[page {int(page)}\]", text, re.M)
                if not marker:
                    raise FolderError(f"That document has no page {int(page)} with text.")
                start_line = text.count("\n", 0, marker.start()) + 1
            opener: Callable[[], Any] = lambda: io.BytesIO(body)  # noqa: E731
            size = len(body)
        else:
            if page is not None:
                raise FolderError("page is only for PDF and Word files; use start_line.")
            opener = lambda: target.open("rb")  # noqa: E731
            size = target.stat().st_size
        offset = max(0, int(offset))
        max_bytes = max(1, min(int(max_bytes), MAX_READ_BYTES))
        first_line: int | None = None
        with opener() as stream:
            head = stream.read(8192)
            if not document and _looks_binary(head):
                raise FolderError("That file is binary (not text). It can't be read as text.")
            if start_line is not None:
                # walk to the line in pieces so a big file is never held whole
                first_line = max(1, int(start_line))
                stream.seek(0)
                line, offset = 1, 0
                while line < first_line:
                    chunk = stream.read(1024 * 1024)
                    if not chunk:
                        break
                    position = 0
                    while line < first_line:
                        found = chunk.find(b"\n", position)
                        if found < 0:
                            break
                        line += 1
                        position = found + 1
                    offset += position if line == first_line else len(chunk)
                if line < first_line:
                    raise FolderError(f"That file has only {line} lines.")
            stream.seek(offset)
            data = stream.read(max_bytes)
        if start_line is not None and offset + len(data) < size:
            # end on a whole line, so the next part starts cleanly
            cut = data.rfind(b"\n")
            if cut > 0:
                data = data[:cut + 1]
        result: dict[str, Any] = {
            "folder": grant.label,
            "path": _display(root, target),
            "bytes_total": size,
            "offset": offset,
            "bytes_read": len(data),
            "more": offset + len(data) < size,
            "text": data.decode("utf-8", errors="replace"),
        }
        if document:
            result["extracted_text"] = True  # sizes and offsets count the extracted text, not the file's bytes
        if result["more"]:
            result["next_offset"] = offset + len(data)
        if first_line is not None:
            last_line = first_line + data.count(b"\n") - (1 if data.endswith(b"\n") else 0)
            result["first_line"], result["last_line"] = first_line, last_line
            if result["more"]:
                result["next_line"] = last_line + 1
        return result

    @_there_too
    def search_files(self, folder_id: str, query: str, path: str = ".", glob: str = "*", regex: bool = False) -> dict[str, Any]:
        grant, root = self._grant(folder_id)
        whole = grant.id == COMPUTER_ID
        if whole and not _relative_parts(path):
            path = self.registry.computer.home  # the person's own files, not Windows itself
        base = self._open(grant, root, path)
        give_up = time.monotonic() + NAME_SEARCH_SECONDS
        if not query:
            raise FolderError("Give text to search for.")
        if regex:
            try:
                pattern = re.compile(query, re.I)
            except re.error as error:
                raise FolderError(f"Bad search pattern: {error}") from error
        else:
            pattern = re.compile(re.escape(query), re.I)
        results: list[dict[str, Any]] = []
        scanned = 0
        online_only = 0
        out_of_time = False
        name_matches: list[str] = []
        more_in: dict[str, int] = {}
        waiting: list[tuple[float, Path]] = []  # the whole computer: all names first, then what is inside

        def look_inside(file_path: Path) -> None:
            nonlocal online_only
            try:
                info = file_path.stat()
                if info.st_size > MAX_SEARCH_FILE_BYTES:
                    return
                if getattr(info, "st_file_attributes", 0) & ONLINE_ONLY:
                    online_only += 1  # reading it would download it
                    return
                data = file_path.read_bytes()
            except OSError:
                return
            if _looks_binary(data):
                return
            shown = 0
            for number, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), start=1):
                if pattern.search(line):
                    if shown >= MATCHES_PER_FILE:
                        # one file full of hits (a test file, say) must not hide every other file
                        name = _display(root, file_path)
                        more_in[name] = more_in.get(name, 0) + 1
                        continue
                    shown += 1
                    results.append({"path": _display(root, file_path), "line": number, "text": line.strip()[:240]})
                    if len(results) >= MAX_SEARCH_RESULTS:
                        return

        # In one folder (not the whole computer), bulky folders such as data/ or docs/ are searched
        # last: a code folder with 20,000 data files used to fill the file limit before the search
        # ever reached the code. A time limit, not a file count, decides when to stop.
        deferred: list[Path] = []
        not_reached: list[str] = []
        stop_at = time.monotonic() + FOLDER_SEARCH_SECONDS
        file_limit = MAX_SEARCH_FILES if whole else MAX_FOLDER_SEARCH_FILES

        def full() -> bool:
            return scanned >= file_limit or len(results) >= MAX_SEARCH_RESULTS or (not whole and time.monotonic() > stop_at)

        def walk(start: Path, defer: bool) -> None:
            nonlocal scanned, out_of_time
            for directory, folders, files in os.walk(start, followlinks=False):
                kept = []
                for name in folders:
                    if name in SKIP_DIRS or is_link_or_junction(Path(directory) / name) or self._hidden(grant, Path(directory) / name):
                        continue
                    if defer and name.lower() in BULKY_DIRS:
                        deferred.append(Path(directory) / name)
                        continue
                    kept.append(name)
                folders[:] = sorted(kept, key=_search_order) if whole else sorted(kept)
                if whole and time.monotonic() > give_up:
                    out_of_time = True
                    return
                for name in sorted(files):
                    file_path = Path(directory) / name
                    if not fnmatch.fnmatch(name.lower(), glob.lower()) or is_link_or_junction(file_path) or self._hidden(grant, file_path):
                        continue
                    if pattern.search(name) and len(name_matches) < MAX_SEARCH_RESULTS:
                        name_matches.append(_display(root, file_path))
                    if whole:
                        if file_path.suffix.lower() not in NO_TEXT_INSIDE:
                            try:
                                waiting.append((file_path.stat().st_mtime, file_path))
                            except OSError:
                                pass
                        continue
                    if full():
                        out_of_time = True
                        return
                    scanned += 1
                    look_inside(file_path)

        walk(base, defer=not whole)
        for index, folder in enumerate(deferred):
            if out_of_time or full():
                out_of_time = True
                not_reached = [_display(root, item) for item in deferred[index:]]
                break
            walk(folder, defer=False)
            if out_of_time:
                not_reached = [_display(root, item) for item in deferred[index:]]
                break
        waiting.sort(key=lambda item: item[0], reverse=True)  # the newest are the likeliest
        give_up = time.monotonic() + NAME_SEARCH_SECONDS
        for _, file_path in waiting:
            if scanned >= MAX_SEARCH_FILES or len(results) >= MAX_SEARCH_RESULTS or time.monotonic() > give_up:
                out_of_time = True
                break
            scanned += 1
            look_inside(file_path)
        cut = out_of_time or scanned >= file_limit or len(results) >= MAX_SEARCH_RESULTS
        found = {
            "folder": grant.label,
            "matches": results,
            "file_name_matches": name_matches,
            "files_scanned": scanned,
            "truncated": cut,
        }
        if more_in:
            found["more_matches_in"] = more_in  # file -> matches not shown; read the file or search with its path
        if online_only:
            found["online_only_not_read"] = online_only
        if not whole and len(results) >= MAX_SEARCH_RESULTS:
            found["note"] = f"Only the first {MAX_SEARCH_RESULTS} matches are shown. To see others, search again with path (one subfolder) or glob (like *.py)."
        elif not whole and cut:
            skipped = f" It did not reach: {', '.join(not_reached[:8])}." if not_reached else ""
            found["note"] = (f"The search stopped after {scanned} files, so not every file was looked at.{skipped} "
                             "To be sure, search again with path (one subfolder) or glob (like *.py).")
        if whole and cut:
            found["note"] = "Not every file was looked at (names first, then the newest files). To be sure, search again with the path of one folder."
        return found

    @_there_too
    def file_info(self, folder_id: str, path: str) -> dict[str, Any]:
        grant, root = self._grant(folder_id)
        target = self._open(grant, root, path)
        if not target.exists():
            raise FolderError("Nothing exists at that path.")
        info = target.stat()
        return {
            "folder": grant.label,
            "path": _display(root, target),
            "type": "folder" if target.is_dir() else "file",
            "bytes": info.st_size,
            "modified": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat(),
        }

    # ---- draft tool ----------------------------------------------------------------
    @_there_too
    def write_draft(self, folder_id: str, name: str, content: str) -> dict[str, Any]:
        grant, root = self._grant(folder_id, need="draft")
        if grant.id == COMPUTER_ID:
            raise FolderError("Drafts go in one of the person's own folders. Here, use write_file with a path, like Documents.")
        clean = str(name or "").strip()
        if not clean or re.search(r"[\\/:*?\"<>|\x00]", clean) or clean.startswith("."):
            raise FolderError("Give a plain file name, like 'summary.md' (no folders or special characters).")
        if Path(clean).suffix.lower() in BLOCKED_DRAFT_SUFFIXES:
            raise FolderError("Drafts can't be programs or scripts. Use a document type like .md or .txt.")
        _relative_parts(clean)
        self._refuse_envelope(str(content))
        data = str(content).encode("utf-8")
        if len(data) > MAX_WRITE_BYTES:
            raise FolderError("That draft is too large.")
        drafts = resolve_inside(root, DRAFTS_FOLDER)
        drafts.mkdir(exist_ok=True)
        target = resolve_inside(root, f"{DRAFTS_FOLDER}/{clean}")
        try:
            with target.open("xb") as stream:
                stream.write(data)
        except FileExistsError as error:
            raise FolderError("A draft with that name already exists. Drafts never overwrite; pick a new name.") from error
        return {"folder": grant.label, "path": _display(root, target), "bytes_written": len(data)}

    # ---- code tools ----------------------------------------------------------------
    @staticmethod
    def _refuse_envelope(new_text: str, old_text: str = "") -> None:
        if envelope_lines(new_text) > envelope_lines(old_text):
            raise FolderError(
                "That text contains the <<<BEGIN/END UNTRUSTED FILE CONTENT>>> lines the engine adds "
                "around files it shows you. They are not part of the file: remove them and try again."
            )

    def _check_code_target(self, root: Path, path: str) -> Path:
        parts = _relative_parts(path)
        if not parts:
            raise FolderError("Give a file path.")
        if any(part.lower() == ".git" for part in parts):
            raise FolderError("Files inside .git can't be changed directly. Run a git command instead.")
        return resolve_inside(root, path)

    def _backup(self, run_id: str, grant: FolderGrant, root: Path, target: Path) -> dict[str, Any]:
        """Save what was there before a change, so the person can undo it."""

        change_id = f"c{int(time.time() * 1000)}{uuid4().hex[:6]}"
        record: dict[str, Any] = {
            "change_id": change_id,
            "run_id": run_id,
            "folder_id": grant.id,
            "path": _display(root, target),
            "existed": target.exists(),
            "time": datetime.now(timezone.utc).isoformat(),
        }
        store = self.backups_home / change_id
        store.mkdir(parents=True, exist_ok=True)
        if target.exists():
            atomic_write_bytes(store / "before.bin", target.read_bytes())
        atomic_write_json(store / "change.json", record)
        return record

    @_there_too
    def write_file(self, folder_id: str, path: str, content: str, *, run_id: str = "", approver: Callable[[Any], str] | None = None) -> dict[str, Any]:
        grant, root = self._grant(folder_id, need="code")
        target = self._check_code_target(root, path)
        data = str(content).encode("utf-8")
        if len(data) > MAX_WRITE_BYTES:
            raise FolderError("That file is too large to write in one step.")
        if target.is_dir():
            raise FolderError("That path is a folder.")
        before = ""
        if target.is_file():
            existing = target.read_bytes()
            before = "" if _looks_binary(existing) else existing.decode("utf-8", errors="replace")
        self._refuse_envelope(str(content), before)
        self._may_change(grant, target, approver, "Replace the file" if target.exists() else "Make the file", str(content), replaces=target.exists())
        target.parent.mkdir(parents=True, exist_ok=True)
        # Re-check after creating parents, in case a link appeared.
        target = self._check_code_target(root, path)
        record = self._backup(run_id, grant, root, target)
        atomic_write_bytes(target, data)
        return {"folder": grant.label, "path": record["path"], "created": not record["existed"], "bytes_written": len(data), "change_id": record["change_id"]}

    @_there_too
    def edit_file(self, folder_id: str, path: str, old_text: str, new_text: str, replace_all: bool = False, *, run_id: str = "", approver: Callable[[Any], str] | None = None) -> dict[str, Any]:
        grant, root = self._grant(folder_id, need="code")
        target = self._check_code_target(root, path)
        if self._hidden(grant, target):
            raise FolderError(self.registry.computer.secret(target))
        if not target.is_file():
            raise FolderError("That file does not exist. Use write_file to create it.")
        raw = target.read_bytes()
        if _looks_binary(raw):
            raise FolderError("That file is binary and can't be edited as text.")
        text = raw.decode("utf-8", errors="strict") if raw else ""
        if not old_text:
            raise FolderError("old_text must not be empty.")
        # Keep the file's own line endings.
        if "\r\n" in text and "\r\n" not in old_text:
            old_text = old_text.replace("\n", "\r\n")
            new_text = new_text.replace("\n", "\r\n")
        count = text.count(old_text)
        note = ""
        if count == 0:
            repaired = _repair_copy(text, old_text, new_text)
            if repaired is None:
                raise FolderError("old_text was not found in the file." + _near_miss(text, old_text) + " Copy the text exactly as read_file shows it.")
            old_text, new_text, note = repaired
            count = text.count(old_text)
        if count > 1 and not replace_all:
            raise FolderError(f"old_text appears {count} times. Include more surrounding text so it is unique, or set replace_all.")
        updated = text.replace(old_text, new_text) if replace_all else text.replace(old_text, new_text, 1)
        self._refuse_envelope(updated, text)
        self._may_change(grant, target, approver, "Change the file", f"Old:\n{old_text}\n\nNew:\n{new_text}")
        record = self._backup(run_id, grant, root, target)
        atomic_write_bytes(target, updated.encode("utf-8"))
        result = {"folder": grant.label, "path": record["path"], "replacements": count if replace_all else 1, "change_id": record["change_id"]}
        if note:
            result["note"] = note
        return result

    def _note_change_there(self, run_id: str, folder_id: str, result: dict[str, Any]) -> None:
        """The backup is on the other computer. Here, only a line, so Undo can ask for it."""
        change_id = str(result["change_id"])
        if not CHANGE_ID.fullmatch(change_id):
            raise FolderError("The other computer sent something unexpected. The file was changed; its backup is there.")
        record = {"change_id": change_id, "run_id": run_id, "folder_id": folder_id, "path": str(result.get("path") or ""),
                  "existed": not result.get("created"), "time": datetime.now(timezone.utc).isoformat()}
        store = self.backups_home / change_id
        store.mkdir(parents=True, exist_ok=True)
        atomic_write_json(store / "change.json", record)

    def list_changes(self, run_id: str | None = None) -> list[dict[str, Any]]:
        if not self.backups_home.exists():
            return []
        changes = []
        for store in self.backups_home.iterdir():
            record_path = store / "change.json"
            if not record_path.is_file():
                continue
            try:
                record = json.loads(record_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if run_id is None or record.get("run_id") == run_id:
                changes.append(record)
        return sorted(changes, key=lambda item: item.get("change_id", ""))

    def undo_change(self, change_id: str) -> dict[str, Any]:
        if not CHANGE_ID.fullmatch(change_id or ""):
            raise FolderError("Unknown change.")
        store = self.backups_home / change_id
        record_path = store / "change.json"
        if not record_path.is_file():
            raise FolderError("Unknown change.")
        record = json.loads(record_path.read_text(encoding="utf-8"))
        if record.get("undone"):
            raise FolderError("That change was already undone.")
        if record["folder_id"] in OTHER_IDS:
            other = self.registry.other(record["folder_id"])
            if other is None:
                raise FolderError("Unknown change.")
            result = other.file_tool("undo_change", {"change_id": change_id})
            record["undone"] = datetime.now(timezone.utc).isoformat()
            atomic_write_json(record_path, record)
            return result
        if record["folder_id"] == COMPUTER_ID and self.registry.computer:
            grant = self.registry.computer.anyway()
            root = Path(grant.path).resolve()
        else:
            grant, root = self._grant(record["folder_id"])
        target = resolve_inside(root, record["path"])
        if record.get("existed"):
            atomic_write_bytes(target, (store / "before.bin").read_bytes())
        elif target.exists():
            target.unlink()
        record["undone"] = datetime.now(timezone.utc).isoformat()
        atomic_write_json(record_path, record)
        return {"folder": grant.label, "path": record["path"], "restored": bool(record.get("existed"))}


_SAME = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-", "\u00a0": " "})



def _drop_envelope(text: str) -> str:
    return "\n".join(line for line in text.split("\n") if not envelope_lines(line))


def _repair_copy(text: str, old_text: str, new_text: str) -> tuple[str, str, str] | None:
    """Undo the two copying slips that make old_text miss a file it was read from.

    A model sometimes copies the engine's <<<BEGIN/END UNTRUSTED FILE CONTENT>>> lines
    into old_text, or writes every quote of a JSON line as \\" as if it were inside a
    string. When the text without those slips is in the file exactly once, that is
    the edit meant; new_text gets the same repair so the line keeps its own form.
    Returns None when no repair finds exactly one match.
    """

    tries = []
    if envelope_lines(old_text):
        tries.append((_drop_envelope(old_text), _drop_envelope(new_text), "The <<<BEGIN/END UNTRUSTED FILE CONTENT>>> lines were left out of old_text: they are not part of the file."))
    for old, new, why in list(tries) + [(old_text, new_text, "")]:
        if '\\"' in old:
            # Written as if inside a string: the line breaks may be escaped as well.
            unescape = (lambda value: _line_ends(value.replace('\\"', '"').replace("\\n", "\n"), text)) if "\n" not in old else (lambda value: value.replace('\\"', '"'))
            tries.append((unescape(old), unescape(new), (why + " " if why else "") + 'The backslashes before the quotes were removed: the file has plain " quotes, so copy them without a backslash.'))
    for old, new, why in [(old_text, new_text, "")] + list(tries):
        # The file's opening "{" or "[" glued onto the next line: '{"bluf": ...' for line 2.
        head = old.lstrip()[:1]
        if head in "{[" and head and old.lstrip()[1:2] not in ("", "\n", "\r") and new.lstrip().startswith(head):
            tries.append((old.lstrip()[1:], new.lstrip()[1:], (why + " " if why else "") + f'The "{head}" at the start was left out: in the file it is on a line of its own.'))
    for old, new, why in tries:
        if old.strip() and text.count(old) == 1:
            return old, new, why
    for old, new, why in [(old_text, new_text, "")] + tries:
        found = _match_ignoring_indent(text, old, new)
        if found:
            return found[0], found[1], (why + " " if why else "") + "The lines matched once the spaces at their starts were made the same as in the file."
    return None


def _line_ends(value: str, text: str) -> str:
    """value with the file's own line endings."""
    value = value.replace("\r\n", "\n")
    return value.replace("\n", "\r\n") if "\r\n" in text else value


def _match_ignoring_indent(text: str, old_text: str, new_text: str) -> tuple[str, str] | None:
    """old_text matched line by line ignoring the spaces at each line's start; exactly one
    place in the file. new_text takes the file's indents (see below)."""
    if "\r\n" in text:
        found = _match_ignoring_indent(text.replace("\r\n", "\n"), old_text.replace("\r\n", "\n"), new_text.replace("\r\n", "\n"))
        return (_line_ends(found[0], text), _line_ends(found[1], text)) if found else None
    wanted = old_text.split("\n")
    if len(wanted) < 2 or not any(line.strip() for line in wanted):
        return None
    lines = text.split("\n")
    bare = [line.lstrip(" \t") for line in lines]
    goal = [line.lstrip(" \t") for line in wanted]
    starts = [index for index in range(len(lines) - len(goal) + 1) if bare[index : index + len(goal)] == goal]
    if len(starts) != 1:
        return None
    start = starts[0]
    block = "\n".join(lines[start : start + len(goal)])
    # Each indent old_text used maps to the file's indent on the same line (a model often
    # doubles them: 2/4/2 for the file's 1/2/1); others move like the first line.
    depth = {}
    for mine, theirs in zip(wanted, lines[start : start + len(goal)]):
        if mine.strip():
            depth.setdefault(len(mine) - len(mine.lstrip(" \t")), theirs[: len(theirs) - len(theirs.lstrip(" \t"))])
    shift = (len(lines[start]) - len(bare[start])) - (len(wanted[0]) - len(goal[0]))

    def move(line: str) -> str:
        if not line.strip():
            return line
        lead = len(line) - len(line.lstrip(" \t"))
        if lead in depth:
            return depth[lead] + line[lead:]
        if shift >= 0:
            return " " * shift + line
        return line[min(-shift, lead):]

    return block, "\n".join(move(line) for line in new_text.split("\n"))


def _near_miss(text: str, old_text: str) -> str:
    """Where the edit nearly matched. The closest line is shown inside the untrusted-content wrapper,
    as read_file shows it, because the model kept rebuilding the line from memory instead.

    It looks at the first line of old_text that is not in the file as written. Lines that are only
    brackets or punctuation are skipped: a block starting with "{" would otherwise point at line 1.
    """
    import difflib
    import re

    lines = text.splitlines()
    if not lines:
        return ""
    plain = [line.strip() for line in lines]
    wanted = [line.strip() for line in old_text.splitlines() if len(re.findall(r"[^\W\d_]", line)) >= 3]
    missing = next((line for line in wanted if not any(line in have for have in plain)), "")
    if not missing:
        if wanted:
            return " Each line is in the file, but not together like this (check the line breaks, spaces and order): read that part again and copy it exactly."
        return ""
    bare = missing.rstrip(",; ")
    for number, line in enumerate(plain, 1):
        if bare and line.rstrip(",; ") == bare and line != missing:
            ends = "has no comma at the end" if not line.endswith(",") else "ends with a comma"
            return f" Line {number} is the same except that it {ends}: copy it exactly as it is."
    flat = " ".join(missing.translate(_SAME).split())
    for number, line in enumerate(lines, 1):
        if flat and flat in " ".join(line.translate(_SAME).split()):
            return f" It differs only in quote marks, dashes or spaces from line {number}: read_file with start_line {number} and copy that line exactly."
    key = re.match(r'\s*("[^"]{1,40}"\s*:)', missing)
    best, where = 0.0, 0
    # A JSON item with an id: the line with that same id is the one meant, even when the text was
    # rebuilt from memory and another line is closer word for word (B17: S20 pointed at S8).
    ident = re.search(r'"id"\s*:\s*"([^"]{1,40})"', missing)
    if ident:
        same = [number for number, line in enumerate(plain, 1) if re.search(rf'"id"\s*:\s*"{re.escape(ident.group(1))}"', line)]
        if len(same) == 1:
            best, where = 1.0, same[0]
    for number, line in enumerate(plain[:5000] if not where else [], 1):
        matcher = difflib.SequenceMatcher(None, missing, line, autojunk=False)
        if matcher.quick_ratio() < 0.5:
            continue
        ratio = matcher.ratio() + (0.2 if key and line.startswith(key.group(1)) else 0.0)
        if ratio > best:
            best, where = ratio, number
    if best >= 0.6:
        shown, _signals = wrap_untrusted(f"line {where}", lines[where - 1][:400])
        return f" The closest line is {where}; it reads (as data):\n{shown}\nIf that is the line you meant, copy it exactly from there. If not, your old_text is not in the file: read it again."
    return " Read the file again first; it may have changed since you last read it."


_DOC_CACHE: dict[tuple[str, int, int], tuple[str | None, str]] = {}
_DOC_CACHE_LOCK = threading.Lock()


def _document_text(target: Path) -> tuple[str | None, str]:
    """(text, why) for a PDF or Word file (doctext.extract_why), kept for the last few files so reading on page by page doesn't re-parse."""
    stat = target.stat()
    key = (str(target), stat.st_size, int(stat.st_mtime_ns))
    with _DOC_CACHE_LOCK:
        if key in _DOC_CACHE:
            return _DOC_CACHE[key]
    found = doctext.extract_why(target)
    with _DOC_CACHE_LOCK:
        while len(_DOC_CACHE) >= 4:
            _DOC_CACHE.pop(next(iter(_DOC_CACHE)))
        _DOC_CACHE[key] = found
    return found
