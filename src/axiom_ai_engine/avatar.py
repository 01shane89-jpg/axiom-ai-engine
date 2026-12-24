"""The avatar pictures: images the user chose, kept in the app's data folder.

Slots: "picture" (her face, looking straight ahead), "fullbody" (all of her, shown when the
Sam panel is switched to full body), and "sitting" plus "sitting-work" (her cross-legged
picture looking at you, and the same picture looking down at her hands: the sitting pose is
drawn live from these, see sam.js makeSortingScene).

The picture is never part of the app's code (the repository is public), it stays on this
computer. Only PNG, JPEG and WebP files up to 8 MB are taken, checked by their first bytes,
not by their name.
"""
from __future__ import annotations

import base64
import json
import math
from pathlib import Path

MAX_PICTURE_BYTES = 8 * 1024 * 1024
KINDS = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}
SLOTS = ("picture", "fullbody", "sitting", "sitting-work")
# Full-body motion clips, made once on this computer: standing and sitting loops, a
# posture shuffle for each (played now and then while she waits), working at a
# holographic screen (while she looks things up: up to four different moves, picked at
# random so she doesn't repeat one), a
# general talking gesture (used for explaining when there is no "explain" clip), and one
# short gesture per kind of sentence (see face_live.GESTURES).
CLIPS = ("idle", "shift", "work", "work2", "work3", "work4", "sit", "sit-shift", "talk", "explain", "emphasis", "question", "concern", "warm", "count")
MAX_CLIP_BYTES = 64 * 1024 * 1024
MAX_AWAY_CLIP_BYTES = 12 * 1024 * 1024  # a phone takes the whole clip before it plays
MAX_MOUTHS_BYTES = 4 * 1024 * 1024


class AvatarError(Exception):
    """A picture that can't be used, with a reason a person can act on."""


def _is_mp4(data: bytes) -> bool:
    return len(data) > 12 and data[4:8] == b"ftyp"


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

    # ---- full-body clips ----------------------------------------------------------
    def _clip_path(self, name: str) -> Path:
        if name not in CLIPS:
            raise AvatarError("Unknown clip. Use one of: " + ", ".join(CLIPS) + ".")
        return self.folder / "clips" / f"{name}.mp4"

    def clips(self) -> list[str]:
        """The clips that are there, in the order idle, talk, sit."""
        return [name for name in CLIPS if self._clip_path(name).is_file()]

    def clip(self, name: str) -> bytes | None:
        path = self._clip_path(name)
        if not path.is_file() or path.stat().st_size > MAX_CLIP_BYTES:
            return None
        data = path.read_bytes()
        return data if _is_mp4(data) else None

    # ---- shown on a phone (door.py) -------------------------------------------------
    def away(self, pose: str) -> dict[str, object]:
        """What the owner's phone may show: the resting loop, its posture shuffle and, standing,
        the gestures. The working clips need the window's own drawing over them, so they stay."""
        wanted = ("sit", "sit-shift") if pose == "sit" else ("idle", "shift", *(name for name in CLIPS if name not in ("idle", "shift", "sit", "sit-shift") and not name.startswith("work")))
        clips = [name for name in wanted if (path := self._clip_path(name)).is_file() and path.stat().st_size <= MAX_AWAY_CLIP_BYTES]
        return {"clips": clips if wanted[0] in clips else [], "still": next((slot for slot in ("fullbody", "picture") if self._current(slot)), "")}

    def away_file(self, name: str) -> tuple[bytes, str]:
        if name in SLOTS:
            path = self._current(name)
            data = path.read_bytes() if path is not None and path.stat().st_size <= MAX_PICTURE_BYTES else b""
            kind = KINDS.get(_kind(data) or "", "")
        else:
            data = b"" if name.startswith("work") else self.clip(name) or b""
            kind = "video/mp4" if 0 < len(data) <= MAX_AWAY_CLIP_BYTES else ""
        if not kind:
            raise KeyError("That picture isn't there.")
        return data, kind

    def set_clip(self, name: str, source: str) -> None:
        target = self._clip_path(name)
        path = Path(str(source or "").strip().strip('"'))
        if not str(path) or not path.is_file():
            raise AvatarError("Pick an MP4 video file.")
        if path.stat().st_size > MAX_CLIP_BYTES:
            raise AvatarError("That video is bigger than 64 MB. Use a shorter one.")
        data = path.read_bytes()
        if not _is_mp4(data):
            raise AvatarError("That file is not an MP4 video.")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def remove_clip(self, name: str) -> None:
        self._clip_path(name).unlink(missing_ok=True)

    # ---- where her mouth is, so her live lips can be shown in full body ------------
    # mouths.json, made once on this computer when the clips are made:
    #   {"head": [cx, cy, w, angle],          her mouth on the live face's still (angle optional)
    #    "fullbody": [cx, cy, w, angle],      her mouth on the full-body picture
    #    "clips": {"idle": {"fps": 25, "frames": [[cx, cy, w, angle], ...]}, ...}}
    # A clip frame may add a 5th number: her nose's height above the mouth centre in mouth
    # widths, so the lip patch stops under her nose. A clip may add "gain": [r, g, b],
    # a colour match for the patch (each 0.5 to 2).
    # A working clip may add "taps": [{"frame": n, "x": px, "y": px}, ...], where her
    # fingertip touches the code cluster, so its ripples start under her finger.
    # Pixels of that picture or clip; angle in degrees (head roll). Checked strictly:
    # it is only numbers, and anything else makes it unused.
    def mouths(self) -> dict | None:
        path = self.folder / "mouths.json"
        if not path.is_file() or path.stat().st_size > MAX_MOUTHS_BYTES:
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return _checked_mouths(data)
        except (ValueError, TypeError, KeyError):
            return None


def _numbers(value: object, count: int) -> list[float]:
    if not isinstance(value, list) or len(value) != count:
        raise ValueError("bad mouth entry")
    numbers = [float(item) for item in value]
    if any(not math.isfinite(item) or abs(item) > 100000 for item in numbers):
        raise ValueError("bad mouth number")
    return numbers


def _frame(value: object) -> list[float]:
    """One clip frame: [cx, cy, w, angle], or with her nose height above the mouth
    centre (in mouth widths) as a 5th number."""
    numbers = _numbers(value, 5 if isinstance(value, list) and len(value) == 5 else 4)
    if len(numbers) == 5 and not 0 < numbers[4] <= 2:
        raise ValueError("bad nose height")
    return numbers


def _checked_mouths(data: object) -> dict:
    if not isinstance(data, dict):
        raise ValueError("not an object")
    head = data["head"]
    result: dict = {"head": _numbers(head, 4 if isinstance(head, list) and len(head) == 4 else 3), "clips": {}}
    if data.get("fullbody") is not None:
        result["fullbody"] = _numbers(data["fullbody"], 4)
    for name, track in (data.get("clips") or {}).items():
        if name not in CLIPS or not isinstance(track, dict):
            continue
        frames = track.get("frames")
        if not isinstance(frames, list) or not 0 < len(frames) <= 3000:
            continue
        fps = float(track.get("fps") or 25)
        if not 1 <= fps <= 120:
            continue
        result["clips"][name] = {"fps": fps, "frames": [_frame(frame) for frame in frames]}
        # Optional colour match for her live lips over this clip: red, green, blue gains.
        if track.get("gain") is not None:
            gain = _numbers(track["gain"], 3)
            if any(not 0.5 <= item <= 2 for item in gain):
                raise ValueError("bad gain")
            result["clips"][name]["gain"] = gain
        # Working clips: where her fingertip touches the code cluster ({frame, x, y} in clip pixels).
        taps = track.get("taps")
        if name.startswith("work") and isinstance(taps, list):
            checked = []
            for tap in taps[:200]:
                if not isinstance(tap, dict):
                    raise ValueError("bad tap")
                frame = int(_numbers([tap.get("frame")], 1)[0])
                x, y = _numbers([tap.get("x"), tap.get("y")], 2)
                if not 0 <= frame < len(frames):
                    raise ValueError("tap outside the clip")
                checked.append({"frame": frame, "x": x, "y": y})
            result["clips"][name]["taps"] = sorted(checked, key=lambda tap: tap["frame"])
    return result
