"""Is the person really cutting in while she talks, or only saying "mm-hm"?

The old rule stops her on about a quarter second of loud sound, so a "yeah" or a cough can
cut her off while a softer interruption is missed. Euphon VAD-R (tetiai/euphon-vad-r,
Apache-2.0) hears the microphone and her own voice side by side and says how much it sounds
like someone taking the floor. It is a 10 MB ONNX file the person downloads and picks in
Settings > Voice; it runs on the processor and nothing leaves this computer.

It only ever gives an opinion. The window stops her (see TalkOver in ui/vad.js), and with no
model, no onnxruntime or any error it goes back to the old rule.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from .voice import VoiceError

RATE = 16000
FRAME = 320  # the model hears 20 ms at a time
MAX_TALK_BYTES = RATE * 4 * 4  # 4 seconds of two 16-bit channels
MAX_MODEL_BYTES = 64 * 1024 * 1024
# Measured on public phone chats (Open Yap 1K sample, English) at a normal microphone volume with
# faint speaker echo, on 126 clips not used to choose these numbers: the loudness rule stopped for
# 72% of "yeah"s and caught 88% of interruptions; this stops for 21% and catches 83%, in about a
# second. The model alone took her own echo for an interruption, so the sound must also be loud
# enough to be the person at the microphone: SURE must hold for HOLD frames, and the last half
# second must have LOUD_FRAMES frames over LOUD.
SURE = 0.9
HOLD = 15
TALKING = 0.35
LOUD = 0.05
LOUD_FRAMES = 3
RECENT = 25
# Its first moments are a cold start, and are often the end of the person's own sentence.
SETTLE = 30


class TalkOverDetector:
    """Loads the model once, and follows one stretch of her talking at a time."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session: Any = None
        self._signature: tuple[str, int, int] | None = None
        self._reset()

    def _reset(self) -> None:
        self._state: dict[str, Any] = {}
        self._left: Any = None
        self._heard = 0
        self._sure = 0
        self._levels: list[float] = []

    def _load(self, settings: dict[str, Any]) -> Any:
        chosen = str(settings.get("voice_talkover_model") or "")
        path = Path(chosen)
        if not chosen or not path.is_file() or path.suffix.lower() != ".onnx":
            raise VoiceError("Pick the talk-over model file (.onnx) in Settings > Voice first.")
        stat = path.stat()
        if stat.st_size > MAX_MODEL_BYTES:
            raise VoiceError("That file is too big to be the talk-over model.")
        signature = (str(path), stat.st_size, stat.st_mtime_ns)
        if self._session is not None and signature == self._signature:
            return self._session
        try:
            import numpy  # noqa: F401
            import onnxruntime
        except Exception as error:  # noqa: BLE001
            raise VoiceError("The talk-over model needs onnxruntime, which comes with the Kokoro voice (pip install kokoro-onnx).") from error
        options = onnxruntime.SessionOptions()
        # One thread: it is quick enough, and the voice and face need the rest.
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        try:
            session = onnxruntime.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
            shapes = {item.name: list(item.shape) for item in session.get_inputs()}
            outputs = {item.name for item in session.get_outputs()}
        except Exception as error:  # noqa: BLE001 - a damaged or wrong file
            raise VoiceError("That file could not be opened as the talk-over model.") from error
        if any(shapes.get(name, [])[-1:] != [FRAME] for name in ("user_chunk", "agent_chunk")) or not {"vad", "barge_in"} <= outputs:
            raise VoiceError("That is not the Euphon VAD-R model file.")
        self._session, self._signature = session, signature
        self._reset()
        return session

    def listen(self, sound: bytes, settings: dict[str, Any], *, start: bool = False) -> dict[str, Any]:
        """The next bit of sound: 16 kHz, 16-bit, the microphone and her voice side by side.

        "start" begins a new answer. Returns {"stop": bool, "chance": 0..1}."""

        with self._lock:
            session = self._load(settings)
            import numpy as np

            if start:
                self._reset()
            if len(sound) % 4:
                raise VoiceError("The talk-over check needs two channels of 16-bit sound.")
            pair = np.frombuffer(sound, dtype="<i2").reshape(-1, 2).astype(np.float32) / 32768.0
            if self._left is not None:
                pair = np.concatenate([self._left, pair])
            whole = len(pair) // FRAME * FRAME
            self._left = pair[whole:]
            inputs = [item for item in session.get_inputs() if item.name.startswith("in_")]
            if not self._state:
                self._state = {item.name: np.zeros(item.shape, dtype=np.float32) for item in inputs}
            names = [item.name for item in session.get_outputs()]
            stop, best = False, 0.0
            try:
                for at in range(0, whole, FRAME):
                    mic, hers = pair[at:at + FRAME, 0], pair[at:at + FRAME, 1]
                    out = dict(zip(names, session.run(None, {"user_chunk": mic[None], "agent_chunk": hers[None], **self._state})))
                    self._state = {item.name: out["out_" + item.name[3:]] for item in inputs}
                    chance, talking = float(np.ravel(out["barge_in"])[0]), float(np.ravel(out["vad"])[0])
                    self._heard += 1
                    self._levels = [*self._levels[1 - RECENT:], float(np.sqrt(np.mean(mic * mic)))]
                    self._sure = self._sure + 1 if chance >= SURE and talking >= TALKING and self._heard > SETTLE else 0
                    best = max(best, chance)
                    if self._sure >= HOLD and sum(level > LOUD for level in self._levels) >= LOUD_FRAMES:
                        stop = True
            except Exception as error:  # noqa: BLE001
                self._reset()
                raise VoiceError("The talk-over model could not judge that sound.") from error
        return {"stop": stop, "chance": round(best, 3)}
