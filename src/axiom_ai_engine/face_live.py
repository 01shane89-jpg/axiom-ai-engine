"""Sam's live face: runs the face worker from a runtime folder on this computer and
keeps the frames it makes, so the window can show them in time with her voice.

The runtime (Ditto with TensorRT, her picture, the model files) lives only on this
computer, in the folder picked in Settings. Nothing of it is in this repository.
"""

from __future__ import annotations

import array
import io
import json
import re
import math
import os
import secrets
import struct
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Any, Callable

FPS = 25
MAX_FRAMES_KEPT = 750  # 30 s of frames per reply; older ones are dropped once shown
WORKER = Path(__file__).with_name("face_worker.py")


class FaceError(RuntimeError):
    pass


def runtime_python(folder: Path) -> Path:
    for candidate in (folder / ".venv" / "Scripts" / "python.exe", folder / ".venv" / "bin" / "python"):
        if candidate.is_file():
            return candidate
    raise FaceError(f"No Python found in {folder / '.venv'}. Pick the face runtime folder (for example C:\\AXIOM\\avatar-ditto).")


def check_runtime(folder_text: str) -> tuple[Path, Path]:
    if not folder_text:
        raise FaceError("Pick the face runtime folder in Settings > Avatar first.")
    folder = Path(folder_text).expanduser()
    if not folder.is_dir():
        raise FaceError(f"The face runtime folder {folder} does not exist.")
    live = folder / "live"
    if not (live / "face.py").is_file():
        raise FaceError(f"{live / 'face.py'} is missing. This folder does not look like Sam's face runtime.")
    return runtime_python(folder), live


# Her expression per piece of speech, from its words: a light smile when the news is
# good or she greets, a worried brow when it is bad, raised brows on a question. Words
# only (never sent anywhere); the runtime turns the label into small smile and brow offsets.
MOODS = ("neutral", "warm", "concerned", "question")
_CONCERNED = re.compile(r"\b(sorry|unfortunately|sadly|worr\w*|concern\w*|danger\w*|risk\w*|warn\w*|threat\w*|kill\w*|dead|death|died|injur\w*|attack\w*|fail\w*|error\w*|broke\w*|problem\w*|can't|cannot|unable|lost|loss|missing|crash\w*|urgent|alarm\w*|bad news)\b", re.I)
_WARM = re.compile(r"\b(hi|hello|hey|welcome|thanks|thank you|glad|great|good|nice|awesome|perfect|excellent|wonderful|fantastic|amazing|brilliant|lovely|congrat\w*|well done|happy|love|excited|passed|success\w*|won|safe|done|ready|fixed|works?|working|selamat)\b", re.I)
# "never works", "not good", "isn't ready": a no-word just before stops the smile.
_NOT_BEFORE = re.compile(r"\b(not|never|no|nothing|hardly|n't|isn't|wasn't|aren't|won't|doesn't|didn't|don't|can't|couldn't)\W+(?:\w+\W+){0,2}$", re.I)


def _warm(text: str) -> bool:
    return any(not _NOT_BEFORE.search(text[:match.start()]) for match in _WARM.finditer(text))


def mood_for(text: str) -> str:
    """Pick her mood for one spoken piece. Bad news beats a question beats good news."""

    text = str(text or "")
    if _CONCERNED.search(text):
        return "concerned"
    if text.rstrip().endswith("?"):
        return "question"
    if _warm(text):
        return "warm"
    return "neutral"


# Her full-body gesture per spoken sentence, from its words, the same way as her mood.
# Most sentences get none: she stands still, as people do for much of what they say.
GESTURES = ("explain", "emphasis", "question", "concern", "warm", "count")
# A list: an ordinal that opens the sentence ("First, ...", not "First Aid Kit"), a
# numbered or bulleted line, or "three things".
_COUNT = re.compile(r"^\W*(first(ly)?|second(ly)?|third(ly)?|fourth|finally|lastly|next)\b\s*[,:]|\b(two|three|four|five) (things|points|reasons|ways|steps|options|issues|items|questions)\b|^\W*(\d+[.):]|[-*•])\s", re.I)
# Worry worth a gesture: bad news itself. Words like "risk", "threat" or "missing" are
# everyday in intelligence work ("reduces the risk", "threat intelligence") and are left
# to her face's mood, not her body.
_CONCERN_GESTURE = re.compile(r"\b(sorry|unfortunately|sadly|i'm afraid|bad news|worr(y|ied|ying)|danger(ous)?|killed|dead|death|died|injur(y|ies|ed)|failed|failure|crash(ed|es)?|urgent|lost)\b", re.I)
_EMPHASIS = re.compile(r"\b(really|very|must|important\w*|key|critical\w*|crucial|never|always|definitely|absolutely|exactly|especially|above all)\b", re.I)
_EXPLAIN = re.compile(r"\b(because|so that|which means|this means|that means|meaning|the reason|that's why|here's|basically|in short|in other words|for example|for instance|works by|how it|the idea)\b", re.I)
_GREETING = re.compile(r"^\W*(hi|hello|hey|morning|good (morning|afternoon|evening|night)|goodnight|night|bye|goodbye|see you|take care|thanks|thank you|welcome|you're welcome|you are welcome|my pleasure|any ?time|no problem|selamat)\b", re.I)
# Farewells and "you're welcome" are warm even without a warm word in them.
_FAREWELL = re.compile(r"^\W*(good ?night|night|bye|goodbye|see you|take care|you're welcome|you are welcome|my pleasure|any ?time|no problem)\b", re.I)


def gesture_cue(text: str) -> tuple[str, int]:
    """Pick her full-body gesture for one sentence, and where the words that call for it start.

    Order: worry, then a question, a greeting or thanks, a list, a stressed point, an
    explanation. Short asides and plain statements get no gesture ("").
    """

    raw = str(text or "")
    text = raw.strip()
    if not text:
        return "", 0
    ahead = len(raw) - len(raw.lstrip())
    worry = _CONCERN_GESTURE.search(text)
    if worry and not _FAREWELL.search(text):
        return "concern", ahead + worry.start()
    if text.endswith("?"):
        return "question", ahead
    if _FAREWELL.search(text) or (_GREETING.search(text) and _warm(text)):
        return "warm", ahead
    if len(text) < 25:
        return "", 0
    if match := _COUNT.search(text):
        return "count", ahead + match.start()
    if match := _EMPHASIS.search(text):
        return "emphasis", ahead + match.start()
    if text.endswith("!"):
        return "emphasis", ahead
    if match := _EXPLAIN.search(text):
        return "explain", ahead + match.start()
    return "", 0


def gesture_for(text: str) -> str:
    """The gesture alone (see gesture_cue)."""

    return gesture_cue(text)[0]


def pad_wav_to_frames(data: bytes) -> tuple[bytes, int, int, bytes]:
    """Pad 16-bit PCM WAV audio with silence to a whole number of video frames.

    Returns (padded wav, sample rate, frame count, float32 samples for the worker).
    """

    with wave.open(io.BytesIO(data)) as reader:
        channels, width, rate = reader.getnchannels(), reader.getsampwidth(), reader.getframerate()
        raw = reader.readframes(reader.getnframes())
    if width != 2:
        raise FaceError("Sam's face needs 16-bit audio.")
    samples = array.array("h")
    samples.frombytes(raw)
    if sys.byteorder == "big":
        samples.byteswap()
    if channels > 1:
        samples = array.array("h", samples[::channels])
    frames = max(1, math.ceil(len(samples) * FPS / rate))
    target = round(frames * rate / FPS)
    samples.extend([0] * (target - len(samples)))
    out = io.BytesIO()
    with wave.open(out, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        pcm = array.array("h", samples)
        if sys.byteorder == "big":
            pcm.byteswap()
        writer.writeframes(pcm.tobytes())
    floats = array.array("f", (value / 32768.0 for value in samples))
    if sys.byteorder == "big":
        floats.byteswap()
    return out.getvalue(), rate, frames, floats.tobytes()


class Session:
    def __init__(self) -> None:
        self.id = "f" + secrets.token_hex(8)
        self.next_seq = 0
        self.next_frame = 0  # where the next piece of speech starts on the reply's timeline
        self.frames: dict[int, bytes] = {}
        self.done = False
        self.ended = False
        self.stopped = False
        self.total = 0


class LiveFace:
    def __init__(self, home: Path) -> None:
        self.home = home
        self.lock = threading.Condition()
        self.send_lock = threading.Lock()
        self.process: subprocess.Popen | None = None
        self.state = "off"  # off | loading | ready | error
        self.error = ""
        self.folder = ""
        self.box: list[int] = []
        self.size: list[int] = []
        self.still = b""
        self.idle: list[bytes] = []
        self.idle_expected = 0
        self.session: Session | None = None
        self.on_ready: Callable[[], None] = lambda: None  # called each time the face has loaded

    # ---- worker process -------------------------------------------------
    def status(self) -> dict[str, Any]:
        with self.lock:
            return {"state": self.state, "error": self.error, "box": self.box, "size": self.size,
                    "idle": len(self.idle), "folder": self.folder}

    def start(self, settings: dict[str, Any]) -> dict[str, Any]:
        folder_text = str(settings.get("avatar_face_runtime") or "").strip()
        with self.lock:
            if self.state in ("loading", "ready") and self.folder == folder_text and self.process and self.process.poll() is None:
                return self.status_locked()
        self.stop()
        try:
            python, live = check_runtime(folder_text)
        except FaceError as error:
            with self.lock:
                self.state, self.error = "error", str(error)
            raise
        log = open(self.home / "face-worker.log", "wb")  # noqa: SIM115 - kept open for the process's life
        flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
        process = subprocess.Popen(
            [str(python), "-X", "utf8", "-B", "-W", "ignore", str(WORKER), str(live)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, cwd=str(live), creationflags=flags,
        )
        with self.lock:
            self.process, self.folder = process, folder_text
            self.state, self.error = "loading", ""
            self.box, self.size, self.still, self.idle, self.idle_expected = [], [], b"", [], 0
        threading.Thread(target=self._read, args=(process,), daemon=True).start()
        return self.status()

    def status_locked(self) -> dict[str, Any]:
        return {"state": self.state, "error": self.error, "box": self.box, "size": self.size,
                "idle": len(self.idle), "folder": self.folder}

    def _read(self, process: subprocess.Popen) -> None:
        stream = process.stdout
        assert stream is not None
        while True:
            head = stream.read(5)
            if len(head) < 5:
                break
            size = struct.unpack("<I", head[1:])[0]
            data = stream.read(size) if size else b""
            kind = head[:1].decode("ascii", errors="replace")
            with self.lock:
                if process is not self.process:
                    return
                before = self.state
                self._handle(kind, data)
                ready = self.state == "ready" and before != "ready"
                self.lock.notify_all()
            if ready:
                self.on_ready()
        with self.lock:
            if process is self.process and self.state != "off":
                self.state = "error"
                self.error = self.error or "Sam's face stopped. See face-worker.log in the data folder."
                if self.session:
                    self.session.done = True
                self.lock.notify_all()

    def _handle(self, kind: str, data: bytes) -> None:
        if kind == "R":
            info = json.loads(data)
            self.box, self.size, self.idle_expected = info["box"], info["size"], int(info.get("idle", 0))
        elif kind == "S":
            self.still = data
        elif kind == "L":
            self.idle.append(data)
            if len(self.idle) >= self.idle_expected:
                self.state = "ready"
        elif kind == "I":
            session = self.session
            if session and not session.stopped:
                index = struct.unpack("<I", data[:4])[0]
                session.frames[index] = data[4:]
                if len(session.frames) > MAX_FRAMES_KEPT:
                    for old in sorted(session.frames)[: len(session.frames) - MAX_FRAMES_KEPT]:
                        del session.frames[old]
        elif kind == "E":
            info = json.loads(data)
            session = self.session
            if session and info.get("session") == session.id:
                session.done = True
                session.total = int(info.get("frames", 0))
        elif kind == "X":
            self.error = json.loads(data).get("error", "Sam's face failed.")
            if self.state == "loading":
                self.state = "error"
            if self.session:
                self.session.done = True
        if self.state == "loading" and self.box and self.still and self.idle_expected == 0:
            self.state = "ready"

    def _send(self, kind: str, data: bytes = b"") -> None:
        process = self.process
        if not process or process.poll() is not None or process.stdin is None:
            raise FaceError("Sam's face is not running.")
        with self.send_lock:
            process.stdin.write(kind.encode("ascii") + struct.pack("<I", len(data)) + data)
            process.stdin.flush()

    def stop(self) -> None:
        with self.lock:
            process, self.process = self.process, None
            self.state, self.session = "off", None
            self.lock.notify_all()
        if process and process.poll() is None:
            try:
                with self.send_lock:
                    process.stdin.write(b"Q\x00\x00\x00\x00")
                    process.stdin.flush()
                process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                process.kill()

    def log_sync(self, session_id: str, values: dict[str, int]) -> None:
        path = self.home / "face-sync.log"
        try:
            if path.exists() and path.stat().st_size > 512 * 1024:
                path.replace(path.with_suffix(".old.log"))
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
            with path.open("a", encoding="utf-8") as log:
                log.write(json.dumps({"at": stamp, "session": session_id, **values}) + "\n")
        except OSError:
            pass

    # ---- one reply ------------------------------------------------------
    def begin(self) -> str:
        with self.lock:
            if self.state != "ready":
                raise FaceError("Sam's face is not ready yet.")
            old = self.session
            if old and not old.ended:
                old.stopped = True
                self._send("C")
            session = self.session = Session()
        self._send("B", json.dumps({"session": session.id}).encode())
        return session.id

    def _current(self, session_id: str) -> Session:
        session = self.session
        if not session or session.id != session_id:
            raise FaceError("That face session is over.")
        return session

    def feed(self, session_id: str, seq: int, wav_bytes: bytes, timeout: float = 60.0, mood: str = "", strength: float = 0.0) -> tuple[bytes, int, int]:
        """Add one piece of speech to the reply, in order. Returns the padded audio, the
        first frame index of this piece on the reply's timeline, and its frame count.
        ``mood`` (see mood_for) and ``strength`` 0-1 tint her expression for this piece; a
        runtime without moods ignores them."""

        padded, rate, frames, floats = pad_wav_to_frames(wav_bytes)
        deadline = time.monotonic() + timeout
        with self.lock:
            session = self._current(session_id)
            while session.next_seq != seq:
                if session.stopped or session.ended or self.session is not session:
                    raise FaceError("That face session is over.")
                left = deadline - time.monotonic()
                if left <= 0:
                    raise FaceError("An earlier piece of speech never arrived.")
                self.lock.wait(left)
            if session.stopped or session.ended:
                raise FaceError("That face session is over.")
            start = session.next_frame
            session.next_frame += frames
            session.next_seq += 1
            if mood and strength > 0:
                self._send("M", json.dumps({"mood": mood, "strength": round(float(strength), 3), "start": start, "frames": frames}).encode())
            self._send("P", struct.pack("<II", rate, frames) + floats)
            self.lock.notify_all()
        return padded, start, frames

    def skip(self, session_id: str, seq: int) -> None:
        """A piece of speech failed to synthesize: let later pieces through."""
        with self.lock:
            session = self.session
            if session and session.id == session_id and session.next_seq == seq:
                session.next_seq += 1
                self.lock.notify_all()

    def end(self, session_id: str, pieces: int | None = None, timeout: float = 60.0) -> None:
        """The reply's sound is all handed over: let her finish. The face holds back about
        3 s of video until it knows nothing follows, so this must come as soon as the last
        piece is sent, not after it has played. ``pieces`` waits for pieces still on their way."""
        deadline = time.monotonic() + timeout
        with self.lock:
            session = self._current(session_id)
            while pieces is not None and session.next_seq < pieces and not (session.stopped or session.ended):
                left = deadline - time.monotonic()
                if left <= 0 or self.session is not session:
                    break
                self.lock.wait(left)
            if session.ended or session.stopped or self.session is not session:
                return
            session.ended = True
            self._send("F")

    def cancel(self, session_id: str = "") -> None:
        with self.lock:
            session = self.session
            if not session or (session_id and session.id != session_id) or session.stopped:
                return
            session.stopped = True
            if not session.done:
                self._send("C")
            self.lock.notify_all()

    def clock(self, session_id: str, seconds: float) -> None:
        with self.lock:
            session = self.session
            if not session or session.id != session_id or session.stopped:
                return
            # Drop frames already shown, so a long reply doesn't pile up.
            shown = int(seconds * FPS) - 50
            for old in [index for index in session.frames if index < shown]:
                del session.frames[old]
        self._send("T", json.dumps({"t": max(0.0, float(seconds))}).encode())

    def frames(self, session_id: str, after: int, limit_bytes: int = 4 * 1024 * 1024) -> tuple[bytes, dict[str, Any]]:
        """Frames with an index above ``after``, packed as u32 index + u32 length + jpeg."""
        with self.lock:
            session = self._current(session_id)
            out, size = [], 0
            for index in sorted(i for i in session.frames if i > after):
                jpg = session.frames[index]
                if size + len(jpg) > limit_bytes and out:
                    break
                out.append(struct.pack("<II", index, len(jpg)) + jpg)
                size += len(jpg) + 8
            return b"".join(out), {"done": session.done, "total": session.total, "planned": session.next_frame}
