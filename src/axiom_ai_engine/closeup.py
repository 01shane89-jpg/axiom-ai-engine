"""The assistant's close-up for the owner's phone (door.py): shoulders up, as in the app's window.

The window's face is drawn live by the graphics card, too much to send to a phone. So whenever
that face is running, a copy of how it looks is kept in the data folder: the still picture, its
quiet loop, and once a short stretch of it talking. The phone plays these. Its lips move while
there is sound but don't match the words, and it costs neither time nor the graphics card.

The talking stretch is made from one fixed sentence below, never from a conversation, and only
while nobody is using the assistant. No sound is kept.
"""

from __future__ import annotations

import hashlib
import json
import struct
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .face_live import FPS, FaceError, LiveFace

LINE = ("Here is how I would go about it, one step after another, so that nothing important gets lost along the way "
        "and we both know where we stand, what is already done, and what we should look at next.")
LONGEST = 12 * FPS
MAX_BYTES = 12 * 1024 * 1024  # the phone takes the whole loop before it plays
FILES = {"closeup-still": ("still.jpg", "image/jpeg"), "closeup-idle": ("idle.bin", "application/octet-stream"), "closeup-talk": ("talk.bin", "application/octet-stream")}
LOOK_AGAIN = 5.0
TRIES = 3


def pack(frames: list[bytes]) -> bytes:
    """Frames as u32 length + jpeg each."""
    return b"".join(struct.pack("<I", len(frame)) + frame for frame in frames)


class Closeup:
    def __init__(self, home: Path, face: LiveFace, *, say: Callable[[str], bytes], quiet: Callable[[], bool], record: Callable[..., None]) -> None:
        self.folder = home / "avatar" / "closeup"
        self.face, self._say, self._quiet, self._record = face, say, quiet, record
        self._lock = threading.Lock()
        face.on_ready = self.start

    # ---- what the phone gets ----------------------------------------------------------
    def info(self) -> dict[str, Any] | None:
        """Where the moving part sits on the still picture, or None when there is no close-up yet."""
        try:
            value = json.loads((self.folder / "closeup.json").read_text(encoding="utf-8"))
            box, size = [[int(number) for number in value[name]] for name in ("box", "size")]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if len(box) != 4 or len(size) != 2 or not all((self.folder / FILES[name][0]).is_file() for name in ("closeup-still", "closeup-idle")):
            return None
        return {"box": box, "size": size, "talk": (self.folder / "talk.bin").is_file()}

    def file(self, name: str) -> tuple[bytes, str]:
        file, kind = FILES[name]
        path = self.folder / file
        if self.info() is None or not path.is_file():
            raise KeyError("That picture isn't there.")
        return path.read_bytes(), kind

    # ---- keeping it -----------------------------------------------------------------------
    def start(self) -> None:
        threading.Thread(target=self.keep, name="closeup", daemon=True).start()

    def keep(self) -> None:
        """Runs beside the face that just became ready."""
        if not self._lock.acquire(blocking=False):
            return
        try:
            process = self.face.process
            if self._keep_still() or (self.folder / "talk.bin").is_file():
                return
            for _ in range(TRIES):
                while not self._quiet():
                    if self.face.process is not process or self.face.state != "ready":
                        return
                    time.sleep(LOOK_AGAIN)
                try:
                    frames = self._talk()
                except FaceError:  # someone started talking with it: that always goes first
                    continue
                self._write("talk.bin", pack(frames))
                self._record("closeup_kept", frames=len(frames))
                return
        except Exception as error:  # noqa: BLE001  - the phone then shows what it had
            self._record("closeup_failed", kind=type(error).__name__)
        finally:
            self._lock.release()

    def _keep_still(self) -> bool:
        """Copy the still and the quiet loop when they changed. True when they can't be used."""
        with self.face.lock:
            still, idle, box, size = self.face.still, list(self.face.idle), list(self.face.box), list(self.face.size)
        packed = pack(idle)
        if not still or not idle or len(packed) > MAX_BYTES or len(still) > MAX_BYTES:
            return True
        look = hashlib.sha256(still + packed[:200_000]).hexdigest()
        try:
            same = json.loads((self.folder / "closeup.json").read_text(encoding="utf-8")).get("look") == look and self.info() is not None
        except (OSError, ValueError, AttributeError):
            same = False
        if not same:
            self.folder.mkdir(parents=True, exist_ok=True)
            for name in ("closeup.json", "talk.bin"):  # of the old look
                (self.folder / name).unlink(missing_ok=True)
            self._write("still.jpg", still)
            self._write("idle.bin", packed)
            self._write("closeup.json", json.dumps({"box": box, "size": size, "look": look}).encode("utf-8"))
        return False

    def _write(self, name: str, data: bytes) -> None:
        fresh = self.folder / f"{name}.new"
        fresh.write_bytes(data)
        fresh.replace(self.folder / name)

    def _talk(self) -> list[bytes]:
        sound = self._say(LINE)
        if not self._quiet():
            raise FaceError("In use.")
        session = self.face.begin()
        try:
            self.face.feed(session, 0, sound)
            self.face.end(session, 1)
            frames: dict[int, bytes] = {}
            until = time.monotonic() + 90
            while time.monotonic() < until:
                data, state = self.face.frames(session, max(frames, default=-1))
                at = 0
                while at < len(data):
                    index, length = struct.unpack_from("<II", data, at)
                    frames[index] = data[at + 8:at + 8 + length]
                    at += 8 + length
                if state["done"] and not data:
                    break
                self.face.clock(session, max(frames, default=0) / FPS)  # it waits for whoever is watching
                time.sleep(0.05)
            else:
                raise FaceError("The face took too long.")
        finally:
            self.face.cancel(session)
        if self.face.session is None or self.face.session.id != session:
            raise FaceError("In use.")
        # Without the mouth opening at the start and closing at the end.
        kept = [frames[index] for index in sorted(frames)][FPS // 4:-FPS][:LONGEST]
        while kept and sum(map(len, kept)) > MAX_BYTES - 4 * len(kept):
            kept.pop()
        if len(kept) < 2 * FPS:
            raise ValueError("too few frames")
        return kept
