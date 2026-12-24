"""Small, careful file helpers shared by the app."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import time
from pathlib import Path
from typing import Any
from uuid import uuid4


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _replace(source: Path, target: Path, attempts: int = 20) -> None:
    """os.replace, retried briefly on Windows: while another thread is reading the target,
    Windows refuses to replace it (Access is denied). Waiting a moment lets the read finish,
    so a saved chat turn is never lost to a reader that happened to be looking at it."""
    for attempt in range(attempts):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.025 * (attempt + 1))


def read_text(path: Path, attempts: int = 20) -> str:
    """Path.read_text, retried briefly on Windows: while another thread replaces the file (a chat
    turn being saved), opening it is refused (Errno 13) for a moment. Seen once on the Windows
    tests as a dropped request; waiting a moment lets the save finish."""
    for attempt in range(attempts):
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.025 * (attempt + 1))
    raise AssertionError("unreachable")


def atomic_write_json(path: Path, value: Any) -> None:
    atomic_write_bytes(path, json.dumps(value, indent=2, ensure_ascii=False).encode("utf-8"))


def sha256_file(path: Path, *, chunk: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            block = stream.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def is_link_or_junction(path: Path) -> bool:
    """True for symlinks and Windows junctions/reparse points, which could lead outside a folder."""

    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    attributes = getattr(info, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    # OneDrive marks its folders and files this way too (tags 0x9000?01A); those lead nowhere else.
    cloud = getattr(info, "st_reparse_tag", 0) & 0xFFFF0FFF == 0x9000001A
    return path.is_symlink() or (bool(attributes & reparse_flag) and not cloud)
