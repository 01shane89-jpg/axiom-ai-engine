"""The model library: GGUF files the person has approved for the engine to load.

Files stay where they are (for example in LM Studio's models folder). The app records
each file's size, change time and SHA-256 when it is added, and refuses to load a file
that has changed since, until the person approves it again.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .fileio import atomic_write_json, sha256_file

GGUF_MAGIC = b"GGUF"


class ModelError(ValueError):
    pass


@dataclass
class ModelEntry:
    id: str
    path: str
    name: str
    bytes: int
    mtime: float
    sha256: str
    status: str  # "checking" | "ready" | "failed"
    added_at: str
    error: str = ""


def is_gguf(path: Path) -> bool:
    try:
        with path.open("rb") as stream:
            return stream.read(4) == GGUF_MAGIC
    except OSError:
        return False


_GGUF_SCALARS = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<?", 10: "<Q", 11: "<q", 12: "<d"}


def gguf_block_count(path: Path) -> int:
    """Read '<arch>.block_count' (number of layers) from a GGUF header. 0 if not found."""
    import struct

    def read(stream, fmt):
        size = struct.calcsize(fmt)
        data = stream.read(size)
        if len(data) != size:
            raise ValueError("short read")
        return struct.unpack(fmt, data)[0]

    def read_str(stream):
        length = read(stream, "<Q")
        if length > 1 << 20:
            raise ValueError("bad string")
        return stream.read(length).decode("utf-8", "replace")

    def skip(stream, kind):
        if kind == 8:
            read_str(stream)
        elif kind == 9:
            inner, count = read(stream, "<I"), read(stream, "<Q")
            if inner in _GGUF_SCALARS:
                stream.seek(struct.calcsize(_GGUF_SCALARS[inner]) * count, 1)
            else:
                for _ in range(count):
                    skip(stream, inner)
        elif kind in _GGUF_SCALARS:
            read(stream, _GGUF_SCALARS[kind])
        else:
            raise ValueError("unknown type")

    try:
        with path.open("rb") as stream:
            if stream.read(4) != GGUF_MAGIC:
                return 0
            read(stream, "<I")
            read(stream, "<Q")
            pairs = read(stream, "<Q")
            for _ in range(min(pairs, 10000)):
                key = read_str(stream)
                kind = read(stream, "<I")
                if key.endswith(".block_count") and kind in (4, 5, 10, 11):
                    return int(read(stream, _GGUF_SCALARS[kind]))
                skip(stream, kind)
    except (OSError, ValueError):
        return 0
    return 0


def default_search_folders() -> list[Path]:
    home = Path.home()
    return [path for path in (home / ".lmstudio" / "models", home / ".cache" / "lm-studio" / "models", home / "models") if path.is_dir()]


def find_llama_server(extra: list[Path] | None = None) -> str:
    """Look for llama-server in the usual places the engine's own setup puts it."""
    names = {"llama-server.exe", "llama-server"}
    roots = list(extra or []) + [Path("C:/AxiomAIEngine/llama"), Path.home() / "AxiomAIEngine" / "llama", Path.home() / "llama.cpp"]
    for root in roots:
        if not root.is_dir():
            continue
        for directory, folders, files in os.walk(root, followlinks=False):
            for name in files:
                if name.lower() in names:
                    return str(Path(directory) / name)
            if directory.count(os.sep) - str(root).count(os.sep) >= 3:
                folders[:] = []
    return ""


def find_gguf_files(folder: Path, limit: int = 500) -> list[dict]:
    found = []
    for directory, folders, files in os.walk(folder, followlinks=False):
        for name in files:
            if name.lower().endswith(".gguf") and "mmproj" not in name.lower():
                path = Path(directory) / name
                try:
                    found.append({"path": str(path), "name": name, "bytes": path.stat().st_size})
                except OSError:
                    continue
                if len(found) >= limit:
                    return found
    return sorted(found, key=lambda item: item["name"].lower())


class ModelLibrary:
    def __init__(self, home: Path) -> None:
        self.path = home / "models.json"
        self._lock = threading.Lock()

    def _load(self) -> list[ModelEntry]:
        if not self.path.exists():
            return []
        try:
            return [ModelEntry(**item) for item in json.loads(self.path.read_text(encoding="utf-8")).get("models", [])]
        except (OSError, json.JSONDecodeError, TypeError):
            return []

    def _save(self, entries: list[ModelEntry]) -> None:
        atomic_write_json(self.path, {"models": [asdict(entry) for entry in entries]})

    def list(self) -> list[ModelEntry]:
        with self._lock:
            return self._load()

    def get(self, model_id: str) -> ModelEntry:
        for entry in self.list():
            if entry.id == model_id:
                return entry
        raise ModelError("That model is not in the library.")

    def add(self, path: str, *, background: bool = True) -> ModelEntry:
        file = Path(str(path).strip().strip('"')).expanduser()
        if not file.is_absolute() or not file.is_file():
            raise ModelError("Give the full path of a .gguf model file.")
        if file.suffix.lower() != ".gguf" or not is_gguf(file):
            raise ModelError("That isn't a GGUF model file.")
        file = file.resolve()
        info = file.stat()
        entry = ModelEntry(
            id=f"m{uuid4().hex[:8]}", path=str(file), name=file.stem, bytes=info.st_size, mtime=info.st_mtime,
            sha256="", status="checking", added_at=datetime.now(timezone.utc).isoformat(),
        )
        with self._lock:
            entries = [item for item in self._load() if Path(item.path) != file]
            entries.append(entry)
            self._save(entries)
        if background:
            threading.Thread(target=self._hash, args=(entry.id,), daemon=True).start()
        else:
            self._hash(entry.id)
        return entry

    def _hash(self, model_id: str) -> None:
        entry = self.get(model_id)
        try:
            digest, error, status = sha256_file(Path(entry.path)), "", "ready"
        except OSError as failure:
            digest, error, status = "", str(failure), "failed"
        with self._lock:
            entries = self._load()
            for item in entries:
                if item.id == model_id:
                    item.sha256, item.error, item.status = digest, error, status
            self._save(entries)

    def remove(self, model_id: str) -> bool:
        with self._lock:
            entries = self._load()
            kept = [item for item in entries if item.id != model_id]
            self._save(kept)
            return len(kept) != len(entries)

    def verify_for_load(self, model_id: str) -> ModelEntry:
        entry = self.get(model_id)
        if entry.status != "ready":
            raise ModelError("That model is still being checked." if entry.status == "checking" else f"That model failed its check: {entry.error}")
        file = Path(entry.path)
        try:
            info = file.stat()
        except OSError as error:
            raise ModelError("The model file is no longer there.") from error
        if info.st_size != entry.bytes or abs(info.st_mtime - entry.mtime) > 2:
            raise ModelError("The model file changed since you added it. Remove it and add it again to approve the new file.")
        if not is_gguf(file):
            raise ModelError("The model file is no longer a GGUF file.")
        return entry
