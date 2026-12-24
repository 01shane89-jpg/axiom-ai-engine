"""Has the person finished talking? A small model that listens to how the words end.

Conversation mode used to know only one thing: how long it has been quiet. Smart Turn
(pipecat-ai/smart-turn, BSD-2-Clause) hears whether a sentence sounds finished, so a clear
ending can be answered sooner while a pause for thought is still waited out. It is an 8 MB
ONNX file the person downloads and picks in Settings > Voice; it runs on the processor and
nothing leaves this computer.

It only ever gives an opinion. The window decides (see TurnWatch in ui/vad.js), and with
no model, no onnxruntime or any error it falls back to the ordinary pause.
"""

from __future__ import annotations

import io
import threading
import wave
from pathlib import Path
from typing import Any

from .voice import VoiceError, inspect_wav

RATE = 16000
SECONDS = 8  # the model hears at most the last 8 seconds
SAMPLES = RATE * SECONDS
N_FFT = 400
HOP = 160
MELS = 80
FRAMES = SAMPLES // HOP
MAX_TURN_BYTES = 2 * SAMPLES + 4096  # 8 seconds of 16-bit sound and the WAV header
MAX_MODEL_BYTES = 64 * 1024 * 1024
# How sure the model must be. On 1,556 English and 183 Indonesian clips of its own test set, with
# 0.3 s of quiet, 0.8 caught 93% and 95% of real endings and took 7% of unfinished ones for an
# ending; its default, 0.5, took 11% and 9%. Digit strings fool it far more often (about 4 in 10
# pauses between groups), which is why vad.js also looks at the words.
DONE_AT = 0.8


def turn_available() -> bool:
    try:
        import numpy  # noqa: F401
        import onnxruntime  # noqa: F401
    except Exception:  # noqa: BLE001 - any import problem means "not available"
        return False
    return True


def _mel_filters(np: Any) -> Any:
    """Whisper's 80 mel bands (Slaney scale, area-normalised)."""

    def to_hz(mel: Any) -> Any:
        return np.where(mel < 15.0, mel * 200.0 / 3, 1000.0 * np.exp((mel - 15.0) * np.log(6.4) / 27.0))

    top = 15.0 + np.log(RATE / 2 / 1000.0) * 27.0 / np.log(6.4)
    edges = to_hz(np.linspace(0.0, top, MELS + 2))
    bins = np.linspace(0, RATE / 2, N_FFT // 2 + 1)
    up = (bins[None, :] - edges[:-2, None]) / (edges[1:-1] - edges[:-2])[:, None]
    down = (edges[2:, None] - bins[None, :]) / (edges[2:] - edges[1:-1])[:, None]
    return np.maximum(0, np.minimum(up, down)) * (2.0 / (edges[2:] - edges[:-2]))[:, None]


def features(samples: Any, np: Any, filters: Any) -> Any:
    """The log-mel picture the model was trained on: the last 8 seconds, silence in front."""

    audio = np.asarray(samples, dtype=np.float64)[-SAMPLES:]
    audio = np.pad(audio, (SAMPLES - len(audio), 0))
    audio = (audio - audio.mean()) / np.sqrt(audio.var() + 1e-7)
    padded = np.pad(audio, N_FFT // 2, mode="reflect")
    window = np.hanning(N_FFT + 1)[:-1]
    frames = np.lib.stride_tricks.sliding_window_view(padded, N_FFT)[::HOP][:FRAMES]
    power = np.abs(np.fft.rfft(frames * window, axis=1)) ** 2
    log = np.log10(np.maximum(filters @ power.T, 1e-10))
    log = np.maximum(log, log.max() - 8.0)
    return ((log + 4.0) / 4.0).astype(np.float32)[None]


class TurnDetector:
    """Loads the model once and keeps it; one question at a time."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session: Any = None
        self._signature: tuple[str, int, int] | None = None
        self._filters: Any = None

    def _load(self, settings: dict[str, Any]) -> Any:
        chosen = str(settings.get("voice_turn_model") or "")
        path = Path(chosen)
        if not chosen or not path.is_file() or path.suffix.lower() != ".onnx":
            raise VoiceError("Pick the Smart Turn model file (.onnx) in Settings > Voice first.")
        stat = path.stat()
        if stat.st_size > MAX_MODEL_BYTES:
            raise VoiceError("That file is too big to be the Smart Turn model.")
        signature = (str(path), stat.st_size, stat.st_mtime_ns)
        if self._session is not None and signature == self._signature:
            return self._session
        try:
            import numpy as np
            import onnxruntime
        except Exception as error:  # noqa: BLE001
            raise VoiceError("Smart Turn needs onnxruntime, which comes with the Kokoro voice (pip install kokoro-onnx).") from error
        options = onnxruntime.SessionOptions()
        # One thread: it is quick enough, and the voice and face need the rest.
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        try:
            session = onnxruntime.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
            shape = list(session.get_inputs()[0].shape)
        except Exception as error:  # noqa: BLE001 - a damaged or wrong file
            raise VoiceError("That file could not be opened as the Smart Turn model.") from error
        if shape[1:] != [MELS, FRAMES]:
            raise VoiceError("That is not a Smart Turn v3 model file.")
        self._filters = _mel_filters(np)
        self._session, self._signature = session, signature
        return session

    def check(self, audio: bytes, settings: dict[str, Any]) -> dict[str, Any]:
        """How finished the recording sounds: {"done": bool, "chance": 0..1}."""

        inspect_wav(audio)
        with wave.open(io.BytesIO(bytes(audio)), "rb") as clip:
            if clip.getframerate() != RATE or clip.getnchannels() != 1 or clip.getsampwidth() != 2:
                raise VoiceError("Smart Turn needs 16 kHz, 16-bit, one-channel sound.")
            raw = clip.readframes(clip.getnframes())
        with self._lock:
            session = self._load(settings)
            import numpy as np

            samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
            try:
                result = session.run(None, {session.get_inputs()[0].name: features(samples, np, self._filters)})
                chance = float(np.ravel(result[0])[0])
            except Exception as error:  # noqa: BLE001
                raise VoiceError("Smart Turn could not judge that recording.") from error
        return {"done": chance >= DONE_AT, "chance": round(chance, 3)}
