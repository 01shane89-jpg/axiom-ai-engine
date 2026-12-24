"""The small moving Sam that stands beside a window while she works in it (see overlay.py).

The app window makes her once from the full-body clips the person chose (ui/companion.js): it
cuts the dark background away and hands the frames over ready to draw. They are kept in the
data folder and never leave this computer. A file holds one line of JSON, then each frame,
packed, with its length in front.
"""

from __future__ import annotations

import hashlib
import json
import struct
import zlib
from pathlib import Path
from typing import Any

SOURCES = ("idle", "work", "work2", "work3", "work4")
MAX_SIDE = 640
MAX_FRAMES = 64
MAX_UPLOAD = 40 * 1024 * 1024
VERSION = 1  # another number makes every computer cut her out again


class Clip:
    """Frames of blue, green, red, alpha, already multiplied by alpha; unpacked one at a time."""

    def __init__(self, width: int, height: int, fps: float, frames: list[bytes]) -> None:
        self.width, self.height, self.fps, self._frames = width, height, fps, frames

    def __len__(self) -> int:
        return len(self._frames)

    def frame(self, index: int) -> bytes:
        size = self.width * self.height * 4
        pixels = zlib.decompressobj().decompress(self._frames[index], size)
        if len(pixels) != size:
            raise ValueError("a frame is cut short")
        return pixels


class Companion:
    def __init__(self, avatar: Path) -> None:
        self._clips = avatar / "clips"
        self._folder = avatar / "companion"
        self._loaded: tuple[Any, dict[str, Clip]] = (None, {})

    def _key(self, name: str) -> str:
        """Changes when the clip does, so she is cut out again."""
        try:
            about = (self._clips / f"{name}.mp4").stat()
        except OSError:
            return ""
        return hashlib.sha256(f"{VERSION} {about.st_size} {about.st_mtime_ns}".encode()).hexdigest()[:16]

    def _header(self, name: str) -> dict[str, Any]:
        try:
            with (self._folder / f"{name}.bin").open("rb") as stream:
                found = json.loads(stream.readline(500))
            return found if isinstance(found, dict) else {}
        except (OSError, ValueError):
            return {}

    def missing(self, height: int) -> list[dict[str, str]]:
        """The clips that still have to be cut out, or were for a screen of another scale."""
        wanted = [(name, key) for name in SOURCES if (key := self._key(name))]
        return [{"clip": name, "key": key} for name, key in wanted if (self._header(name).get("key"), self._header(name).get("height")) != (key, height)]

    def save(self, name: str, key: str, width: int, height: int, fps: float, pixels: bytes) -> None:
        size = width * height * 4
        if name not in SOURCES or not key or key != self._key(name):
            raise ValueError("That clip isn't there any more.")
        if not (0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE and 1 <= fps <= 30) or not pixels or len(pixels) % size or len(pixels) // size > MAX_FRAMES:
            raise ValueError("Those frames don't fit.")
        self._folder.mkdir(parents=True, exist_ok=True)
        part = self._folder / f"{name}.part"
        with part.open("wb") as stream:
            stream.write(json.dumps({"key": key, "width": width, "height": height, "fps": fps}).encode() + b"\n")
            for at in range(0, len(pixels), size):
                packed = zlib.compress(pixels[at : at + size], 1)
                stream.write(struct.pack("<I", len(packed)) + packed)
        part.replace(self._folder / f"{name}.bin")

    def clips(self) -> dict[str, Clip]:
        """What can be shown now: clips the person still has, all of one size."""
        stamp = [(name, key) for name in SOURCES if (key := self._key(name)) and self._header(name).get("key") == key]
        stamp = [(name, key, self._header(name).get("height")) for name, key in stamp]
        if self._loaded[0] != stamp:
            found = {name: clip for name, _, _ in stamp if (clip := self._load(name))}
            first = next(iter(found.values()), None)
            self._loaded = (stamp, {name: clip for name, clip in found.items() if first and (clip.width, clip.height) == (first.width, first.height)})
        return self._loaded[1]

    def _load(self, name: str) -> Clip | None:
        try:
            data = (self._folder / f"{name}.bin").read_bytes()
            line, _, rest = data.partition(b"\n")
            about = json.loads(line)
            width, height, fps = int(about["width"]), int(about["height"]), float(about["fps"])
            if not (0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE and 1 <= fps <= 30):
                return None
            frames, at = [], 0
            while at < len(rest) and len(frames) < MAX_FRAMES:
                (size,) = struct.unpack_from("<I", rest, at)
                frames.append(rest[at + 4 : at + 4 + size])
                if len(frames[-1]) != size:
                    return None
                at += 4 + size
            clip = Clip(width, height, fps, frames)
            for index in range(len(clip)):
                clip.frame(index)
            return clip if frames else None
        except (OSError, ValueError, KeyError, TypeError, struct.error, zlib.error):
            return None
