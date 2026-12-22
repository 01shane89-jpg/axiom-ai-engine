"""The avatar pictures: images the user chose, kept in the app's data folder.

Two slots: "picture" (her face, looking straight ahead) and "fullbody" (all of her, shown
when the Sam panel is switched to full body).

The picture is never part of the app's code (the repository is public), it stays on this
computer. Only PNG, JPEG and WebP files up to 8 MB are taken, checked by their first bytes,
not by their name.
"""
from __future__ import annotations

import base64
from pathlib import Path

MAX_PICTURE_BYTES = 8 * 1024 * 1024
KINDS = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}
SLOTS = ("picture", "fullbody")


class AvatarError(Exception):
    """A picture that can't be used, with a reason a person can act on."""


def _kind(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if len(data) > 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


class AvatarStore:
    def __init__(self, home: Path) -> None:
        self.folder = home / "avatar"

    @staticmethod
    def _slot(slot: str) -> str:
        if slot not in SLOTS:
            raise ValueError(f"unknown avatar slot {slot!r}")
        return slot

    def _current(self, slot: str = "picture") -> Path | None:
        for kind in KINDS:
            path = self.folder / f"{self._slot(slot)}.{kind}"
            if path.is_file():
                return path
        return None

    def load(self, slot: str = "picture") -> dict[str, str | None]:
        """The picture as a data: URL (the page only loads images from itself or data:)."""
        path = self._current(slot)
        if path is None:
            return {"picture": None}
        data = path.read_bytes()
        kind = _kind(data)
        if kind is None or len(data) > MAX_PICTURE_BYTES:
            return {"picture": None}
        return {"picture": f"data:{KINDS[kind]};base64,{base64.b64encode(data).decode('ascii')}"}

    def set_from(self, source: str, slot: str = "picture") -> str:
        """Copy the chosen file in. Returns its kind."""
        path = Path(str(source or "").strip().strip('"'))
        if not str(path) or not path.is_file():
            raise AvatarError("Pick a picture file (PNG, JPEG or WebP).")
        if path.stat().st_size > MAX_PICTURE_BYTES:
            raise AvatarError("That picture is bigger than 8 MB. Use a smaller one.")
        data = path.read_bytes()
        kind = _kind(data)
        if kind is None:
            raise AvatarError("That file is not a PNG, JPEG or WebP picture.")
        self.folder.mkdir(parents=True, exist_ok=True)
        self.remove(slot)
        (self.folder / f"{self._slot(slot)}.{kind}").write_bytes(data)
        return kind

    def remove(self, slot: str = "picture") -> None:
        for kind in KINDS:
            (self.folder / f"{self._slot(slot)}.{kind}").unlink(missing_ok=True)
