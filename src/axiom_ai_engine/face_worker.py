"""Sam's live face worker. It runs inside the face runtime's own Python (the folder
picked in Settings, for example C:\\AXIOM\\avatar-ditto), never in the engine's.

The runtime folder supplies ``live/face.py`` with a ``Sam`` class (Ditto with
TensorRT on this computer's card). This file only speaks a small pipe protocol so
the engine stays plain Python:

stdin, from the engine: one byte kind, a little-endian u32 length, then the payload.
  B  json {"session": str}          start a new reply
  P  u32 sample rate + u32 frames + float32 mono   speech for that reply, in order,
                                     already padded to a whole number of frames
  F  (empty)                         the reply's audio is complete
  T  json {"t": seconds}             where playback is now
  C  (empty)                         stop the reply now
  Q  (empty)                         quit

stdout, to the engine, the same framing:
  R  json {"box": [x0, y0, x1, y1], "size": [w, h], "idle": n}   loaded
  S  jpeg                            her still picture, full size
  L  jpeg                            one idle frame (sent n times after R)
  I  u32 frame index + jpeg          one frame of the patch inside box
  E  json {"session": str, "frames": n, "stopped": bool}
  X  json {"error": str}
"""

from __future__ import annotations

import json
import os
import queue
import struct
import sys
import threading
import time
import traceback

AHEAD = 6.0  # seconds of video the face may render ahead of playback; past that it waits and leaves the card to the chat
FPS = 25
TAIL = 0.4  # seconds of quiet after the last word, so her mouth closes


class Pipe:
    def __init__(self) -> None:
        # Libraries print to stdout; keep the real stdout for frames only.
        self.out = os.fdopen(os.dup(1), "wb")
        os.dup2(2, 1)
        self.lock = threading.Lock()

    def send(self, kind: str, data: bytes = b"") -> None:
        with self.lock:
            self.out.write(kind.encode("ascii") + struct.pack("<I", len(data)) + data)
            self.out.flush()

    def js(self, kind: str, **value) -> None:
        self.send(kind, json.dumps(value).encode("utf-8"))


def read_message(stream) -> tuple[str, bytes] | None:
    head = stream.read(5)
    if len(head) < 5:
        return None
    size = struct.unpack("<I", head[1:])[0]
    data = stream.read(size) if size else b""
    return head[:1].decode("ascii"), data


def to_16k(samples, rate: int, frames: int):
    """Resample one piece of speech to 16 kHz with exactly 640 samples per video frame,
    so her mouth stays on the sound however long the reply runs."""
    import numpy as np

    want = frames * 640
    if rate != 16000:
        try:
            import soxr

            samples = soxr.resample(samples, rate, 16000)
        except ImportError:
            n = int(round(len(samples) * 16000 / rate))
            samples = np.interp(np.linspace(0, len(samples) - 1, n), np.arange(len(samples)), samples)
    samples = np.asarray(samples, np.float32)
    return np.pad(samples, (0, max(0, want - len(samples))))[:want]



# The runtime's queues between its stages, first to last (StreamSDK in stream_pipeline_online.py).
STAGE_QUEUES = ("audio2motion_queue", "motion_stitch_queue", "warp_f3d_queue", "decode_f3d_queue", "putback_queue", "writer_queue")


def stop_talking(sam) -> None:
    """Stop her reply, and keep emptying the runtime's queues until its stages have ended.

    The queues hold 100 items. In a long reply one fills up; on stop the stage that empties it
    quits first, and the stage filling it would wait forever in put(). sam.close() then never
    returns, and her face stays frozen while it still says it is ready. Runtimes without
    these queues or threads are only cancelled, as before."""
    sdk = getattr(sam, "sdk", None)
    # Taken now: the next reply gets new queues and threads, and those must be left alone.
    queues = [q for q in (getattr(sdk, name, None) for name in STAGE_QUEUES) if hasattr(q, "get_nowait")]
    stages = [t for t in (getattr(sdk, "thread_list", None) or []) if hasattr(t, "is_alive")]
    sam.cancel()
    if not queues or not stages:
        return

    def empty() -> None:
        while True:
            running = any(stage.is_alive() for stage in stages)
            for waiting in queues:
                try:
                    while True:
                        waiting.get_nowait()
                except queue.Empty:
                    pass
            if not running:  # emptied once more after the last stage ended
                return
            time.sleep(0.02)

    threading.Thread(target=empty, name="stop-talking", daemon=True).start()

def main(live_dir: str) -> int:
    pipe = Pipe()
    sys.path.insert(0, live_dir)
    try:
        import numpy as np
        import face  # the runtime's own module (live/face.py)

        sam = face.Sam()
        idle: list[bytes] = []
        sam.begin(lambda i, jpg: idle.append(jpg))
        sam.feed(np.zeros(16000 * 6, np.float32))
        sam.finish()
        sam.prepare()
    except Exception as error:  # noqa: BLE001 - the engine shows the reason
        traceback.print_exc()
        pipe.js("X", error=f"Sam's face could not load: {type(error).__name__}")
        return 1

    idle = idle[:140]
    pipe.js("R", box=[int(v) for v in sam.box], size=[int(v) for v in sam.size], idle=len(idle))
    pipe.send("S", sam.still)
    for jpg in idle:
        pipe.send("L", jpg)

    work: queue.Queue = queue.Queue()
    state = {"session": "", "clock": 0.0, "cancel": threading.Event(), "frames": 0}

    def on_frame(index: int, jpg: bytes, cancel: threading.Event) -> None:
        # Render at most AHEAD seconds past what is playing, then wait: that leaves the card to the chat.
        while not cancel.is_set() and index / FPS > state["clock"] + AHEAD:
            time.sleep(0.02)
        if cancel.is_set():
            return
        state["frames"] = index + 1
        pipe.send("I", struct.pack("<I", index) + jpg)

    def reset() -> None:
        try:
            if sam.open:
                stop_talking(sam)
                sam.close()
            sam.prepare()
        except Exception:  # noqa: BLE001
            traceback.print_exc()

    def worker() -> None:
        session, cancel = "", threading.Event()
        while True:
            kind, data = work.get()
            if kind == "Q":
                return
            try:
                if kind == "B":
                    session, cancel = data["session"], data["cancel"]
                    if cancel.is_set():
                        continue
                    sam.begin(lambda i, jpg, c=cancel: on_frame(i, jpg, c))
                elif kind == "M":
                    # Her mood for the next piece. Older runtimes have no set_mood: ignore.
                    if not cancel.is_set() and sam.open and hasattr(sam, "set_mood"):
                        mood = json.loads(data or b"{}")
                        sam.set_mood(str(mood.get("mood", "neutral")), float(mood.get("strength", 0)), int(mood.get("start", 0)), int(mood.get("frames", 0)))
                elif kind == "P":
                    if cancel.is_set() or not sam.open:
                        continue
                    rate, frames = struct.unpack("<II", data[:8])
                    samples = np.frombuffer(data[8:], dtype="<f4")
                    sam.feed(to_16k(samples, rate, frames))
                elif kind == "F":
                    if not cancel.is_set() and sam.open:
                        sam.feed(np.zeros(int(TAIL * FPS) * 640, np.float32))
                        sam.finish()  # returns once every frame is out
                    stopped = cancel.is_set()
                    pipe.js("E", session=session, frames=state["frames"], stopped=stopped)
                    reset()
            except Exception as error:  # noqa: BLE001
                traceback.print_exc()
                pipe.js("X", error=f"Sam's face stopped: {type(error).__name__}")
                pipe.js("E", session=session, frames=state["frames"], stopped=True)
                reset()

    threading.Thread(target=worker, daemon=True).start()
    stdin = sys.stdin.buffer
    while True:
        message = read_message(stdin)
        if message is None or message[0] == "Q":
            state["cancel"].set()
            try:
                sam.cancel()
            except Exception:  # noqa: BLE001
                pass
            work.put(("Q", b""))
            return 0
        kind, data = message
        if kind == "B":
            state["cancel"].set()
            cancel = threading.Event()
            state["cancel"], state["clock"], state["frames"] = cancel, 0.0, 0
            work.put(("B", {"session": json.loads(data or b"{}").get("session", ""), "cancel": cancel}))
        elif kind == "T":
            state["clock"] = float(json.loads(data or b"{}").get("t", 0))
        elif kind == "C":
            if not state["cancel"].is_set():
                state["cancel"].set()
                try:
                    if sam.open:
                        stop_talking(sam)
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
                work.put(("F", b""))
        elif kind in ("M", "P", "F"):
            work.put((kind, data))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
