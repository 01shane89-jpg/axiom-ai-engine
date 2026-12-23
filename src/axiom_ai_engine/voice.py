"""Talk to the engine and hear it answer, all on this computer.

Speech in: whisper.cpp's ``whisper-server``, started by the app on 127.0.0.1 and fed
16 kHz WAV recorded in the window. Speech out, one of:

* ``system``: the voices already in Windows, spoken by the window itself (no setup).
* ``piper``: Piper's ``piper.exe`` with a ``.onnx`` voice.
* ``kokoro``: Kokoro (``pip install kokoro-onnx``) with ``kokoro-v1.0.onnx`` and
  ``voices-v1.0.bin``. Natural, fast, about fifty voices in several languages.
* ``voicea``: your own Qwen3-TTS voice (for example a clone of your voice), run by
  ``qwen_tts_server.py`` with that voice's own Python. Slow on a processor.

Nothing is downloaded and nothing leaves the computer. Recordings are held in memory
only for the moment it takes to turn them into text; they are never written to disk.
"""

from __future__ import annotations

import io
import json
import re
import unicodedata
import secrets
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path
from typing import Any

from .engine import free_port

MAX_AUDIO_BYTES = 8 * 1024 * 1024  # about 4 minutes of 16 kHz mono speech
MAX_RECORDING_SECONDS = 240
MAX_SPEAK_CHARS = 1200  # per request; the window sends a long answer in pieces
STT_START_TIMEOUT_SECONDS = 120
STT_REQUEST_TIMEOUT_SECONDS = 180
TTS_TIMEOUT_SECONDS = 120


class VoiceError(RuntimeError):
    pass


# ---- what to say ----------------------------------------------------------------------

_CODE_BLOCK = re.compile(r"```.*?(```|$)", re.DOTALL)
_INLINE_CODE = re.compile(r"`([^`]*)`")
_LINK = re.compile(r"\[([^\]]+)\]\((?:[^)]+)\)")
_URL = re.compile(r"https?://\S+")
_PATHLIKE = re.compile(r"(?:[A-Za-z]:)?(?:[\\/][\w.\-]+){3,}")


_ARROWS = re.compile(r"\s*(?:->|=>|<-|[\u2190-\u21ff\u27f0-\u27ff\u2900-\u297f\u2b00-\u2bff])\s*")
_INVISIBLE = re.compile(r"[\u200b-\u200f\u2060\ufe00-\ufe0f\u20e3]|[\U000e0020-\U000e007f]|[\U0001f3fb-\U0001f3ff]")
_WORD_SLASH = re.compile(r"(?<=[A-Za-z])\s*/\s*(?=[A-Za-z])")
_READ_ALOUD = re.compile(r"[*#^_\\`|{}<>\[\]]")
_KEEP_SYMBOLS = {"\u00b0"}  # degrees reads well; currency signs are not symbols here


def _drop_symbols(text: str) -> str:
    """Drop emoji and stray symbols the voices would otherwise read out ("smiling face with
    smiling eyes", "asterisk", "slash", "hash", "tilde")."""

    text = _INVISIBLE.sub("", text)
    text = _ARROWS.sub(", ", text)
    text = "".join(" " if unicodedata.category(ch) in ("So", "Sk", "Cs", "Co") and ch not in _KEEP_SYMBOLS else ch for ch in text)
    text = re.sub(r"\band\s*/\s*or\b", "and or", text, flags=re.IGNORECASE)
    text = _WORD_SLASH.sub(" or ", text)
    text = re.sub(r"~\s*(?=\d)", "about ", text)
    text = text.replace("~", " ")
    text = _READ_ALOUD.sub(" ", text)
    text = re.sub(r"(?<!\w)'+|'+(?!\w)", "", text)  # stray single quotes, not it's/don't
    text = re.sub(r"\s+-{2,}\s+", ", ", text)
    text = re.sub(r"\s*(?:\u2026|\.{3,})\s*", ", ", text)  # a trailing-off pause, not a full stop
    text = re.sub(r"(?<!\d)/|/(?!\d)", " ", text)  # a slash left over, unless in 24/7 or 1/2
    text = re.sub(r"[\u2022\u00b7\u25aa\u25e6\u2023\u2043]", " ", text)  # bullets
    text = re.sub(r"([!?.,;:])\1+", r"\1", text)  # "!!" -> one mark
    text = re.sub(r"[ \t]*,(?:[ \t]*,)+", ",", text)
    text = re.sub(r",\s*([.!?])", r"\1", text)
    return re.sub(r"[ \t]{2,}", " ", text)


def clean_for_speech(text: str) -> str:
    """Turn an answer into something worth hearing: no code, links, markdown, emoji or
    symbols that would be read out as words."""

    text = str(text or "")
    text = _CODE_BLOCK.sub(" I've put the code on screen. ", text)
    text = _LINK.sub(r"\1", text)
    text = _URL.sub(" a link on screen ", text)
    text = _PATHLIKE.sub(" a file path on screen ", text)
    text = _INLINE_CODE.sub(lambda match: match.group(1) if len(match.group(1)) <= 40 else "some code on screen", text)
    lines = []
    for line in text.splitlines():
        line = re.sub(r"^\s{0,3}#{1,6}\s*", "", line)  # headings
        line = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", line)  # list markers
        line = re.sub(r"^\s*>\s?", "", line)  # quotes
        if re.fullmatch(r"\s*\|?[\s:|-]+\|?\s*", line) and "-" in line:
            continue  # table divider rows
        line = line.replace("|", ", ")
        line = re.sub(r"(\*\*|__|\*|_|~~)(?=\S)(.+?)(?<=\S)\1", r"\2", line)
        line = _drop_symbols(line).strip(" ,")
        if line:
            line = line[0].upper() + line[1:]
            if not re.search(r"[.!?:;,]$", line):
                line += "."
            lines.append(line)
    spoken = " ".join(lines)
    spoken = re.sub(r"\s+([.,!?;:])", r"\1", spoken)
    spoken = re.sub(r"([.!?])\.+", r"\1", spoken)
    return re.sub(r"\s{2,}", " ", spoken).strip()


def speech_chunks(text: str, max_chars: int = 400) -> list[str]:
    """Split cleaned text into sentence-sized pieces, so speech starts quickly."""

    spoken = clean_for_speech(text)
    if not spoken:
        return []
    sentences = re.split(r"(?<=[.!?])\s+", spoken)
    chunks: list[str] = []
    current = ""
    for sentence in sentences:
        while len(sentence) > max_chars:
            cut = sentence.rfind(" ", 0, max_chars)
            cut = cut if cut > max_chars // 2 else max_chars
            piece, sentence = sentence[:cut].strip(), sentence[cut:].strip()
            if current:
                chunks.append(current)
                current = ""
            chunks.append(piece)
        if not sentence:
            continue
        if current and len(current) + 1 + len(sentence) > max_chars:
            chunks.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        chunks.append(current)
    return chunks


# ---- recordings -----------------------------------------------------------------------


def inspect_wav(data: bytes) -> dict[str, Any]:
    """Check a recording is a small, plain PCM WAV before it goes anywhere."""

    if not isinstance(data, (bytes, bytearray)) or len(data) < 44:
        raise VoiceError("That recording is empty.")
    if len(data) > MAX_AUDIO_BYTES:
        raise VoiceError("That recording is too long. Keep it under four minutes.")
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise VoiceError("The recording is not a WAV file.")
    try:
        with wave.open(io.BytesIO(bytes(data)), "rb") as reader:
            channels = reader.getnchannels()
            rate = reader.getframerate()
            width = reader.getsampwidth()
            frames = reader.getnframes()
    except (wave.Error, EOFError, struct.error) as error:
        raise VoiceError(f"The recording could not be read: {error}") from error
    if width != 2 or channels not in (1, 2) or not 8000 <= rate <= 48000:
        raise VoiceError("The recording must be 16-bit PCM, mono or stereo, 8 to 48 kHz.")
    seconds = frames / float(rate)
    if seconds > MAX_RECORDING_SECONDS:
        raise VoiceError("That recording is too long. Keep it under four minutes.")
    return {"channels": channels, "rate": rate, "seconds": round(seconds, 2)}


def silent_wav(seconds: float, rate: int = 16000) -> bytes:
    """A short, quiet 16 kHz WAV, used to warm up speech recognition."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(b"\x00\x00" * int(seconds * rate))
    return buffer.getvalue()


def float_samples_to_wav(samples: Any, rate: int) -> bytes:
    """Write float samples (-1..1, any iterable or numpy array) as 16-bit mono WAV."""

    try:
        import numpy  # available whenever Kokoro is installed

        array = numpy.clip(numpy.asarray(samples, dtype="float32").reshape(-1), -1.0, 1.0)
        pcm = (array * 32767.0).astype("<i2").tobytes()
    except ImportError:
        values = [max(-1.0, min(1.0, float(value))) for value in samples]
        pcm = struct.pack(f"<{len(values)}h", *(int(value * 32767.0) for value in values))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(int(rate))
        writer.writeframes(pcm)
    return buffer.getvalue()


def _multipart(fields: dict[str, str], files: dict[str, tuple[str, bytes, str]]) -> tuple[bytes, str]:
    boundary = "axiom" + secrets.token_hex(16)
    parts: list[bytes] = []
    for name, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode("utf-8"))
    for name, (filename, payload, kind) in files.items():
        head = f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\nContent-Type: {kind}\r\n\r\n'
        parts.append(head.encode("utf-8") + payload + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ---- speech in ------------------------------------------------------------------------


def build_stt_args(server_path: str, model_path: str, port: int, settings: dict[str, Any]) -> list[str]:
    args = [server_path, "--model", model_path, "--host", "127.0.0.1", "--port", str(port), "--language", settings.get("voice_language") or "auto"]
    if not settings.get("voice_stt_gpu"):
        # The chat model usually needs the whole graphics card; speech runs well on the processor.
        args.append("--no-gpu")
    threads = int(settings.get("threads") or 0)
    if threads > 0:
        args += ["--threads", str(threads)]
    return args


# Whisper always works on a 30-second window (1,500 "audio context" steps). For a short
# sentence most of that window is silence, and telling whisper to look at less of it is
# much faster: on an RTX 5060 a 3-second sentence took 0.28 s at full size and 0.14 s
# at 512 (measured 21 Dec 2026). Only a few fixed sizes are used, because each new size
# costs about a second the first time; the warm-up prepares them.
FAST_CONTEXTS = ((8.0, 512), (13.0, 768))


def audio_context(seconds: float, fast: bool) -> int:
    """Audio context for a recording this long; 0 means whisper's full 30-second window."""
    if not fast:
        return 0
    for limit, context in FAST_CONTEXTS:
        if seconds <= limit:
            return context
    return 0


# Loops measured 23 Dec 2026 with large-v3-turbo and the short window: "Get your house. Get your
# house." for 1.07 s of sound (5.6 words a second). People talk at about 2 to 4.
FASTEST_WORDS_PER_SECOND = 4


def said_once(text: str, seconds: float) -> str:
    """On a short sound whisper can loop: "Right. Right. Right. ..." ten times over. Words that
    repeat faster than people talk are kept once; "stop, stop, stop" at a human speed stays."""
    words = text.split()
    if len(words) <= FASTEST_WORDS_PER_SECOND * max(seconds, 0.5):
        return text
    plain = [re.sub(r"\W+", "", word).lower() for word in words]
    for size in range(1, len(words) // 2 + 1):
        if all(word == plain[at % size] for at, word in enumerate(plain)):
            return " ".join(words[:size])
    return text


def speech_hint(memory: str, limit: int = 600) -> str:
    """Remembered facts as a hint for speech recognition. Whisper copies the spelling of
    words it sees in its prompt, so names come out the way the person wrote them. Only
    the newest facts fit; whisper reads about 220 tokens of prompt."""
    lines = [line.lstrip("- ").strip() for line in str(memory or "").splitlines() if line.strip()]
    text = ""
    for line in reversed(lines):
        candidate = f"{line} {text}".strip()
        if len(candidate) > limit:
            break
        text = candidate
    return text


WHISPER_NAMES = {"english": "en", "indonesian": "id", "malay": "ms", "japanese": "ja", "thai": "th", "tagalog": "tl",
                 "spanish": "es", "french": "fr", "german": "de", "chinese": "zh", "korean": "ko", "vietnamese": "vi"}


def heard_language(payload: dict[str, Any]) -> tuple[str | None, float | None]:
    """The language code whisper heard and its probability (None when the server didn't say)."""
    probs = payload.get("language_probabilities")
    if isinstance(probs, dict) and probs:
        code, sure = max(probs.items(), key=lambda item: float(item[1] or 0))
        return str(code), round(float(sure or 0), 3)
    name = str(payload.get("detected_language") or payload.get("language") or "").lower()
    if not name or name == "unknown":
        return None, None
    sure = payload.get("detected_language_probability")
    return WHISPER_NAMES.get(name, name if len(name) <= 3 else None), (round(float(sure), 3) if sure is not None else None)


# A clip this short or this unsure isn't trusted to change the chat's language (measured: 1.4-2 s English
# clips came back at p 0.46-0.57, Indonesian sentences of ~5 s at p 0.97).
SURE_LANGUAGE, SHORT_CLIP_SECONDS, UNSURE_LANGUAGE = 0.8, 2.0, 0.6


def settle_language(held: str | None, heard: str | None, sure: float | None, seconds: float) -> tuple[str | None, bool]:
    """(language to keep for the chat, whether to hear this clip again in the held language)."""
    if heard and (sure is None or sure >= SURE_LANGUAGE):
        return heard, False
    if held and heard and heard != held and seconds < SHORT_CLIP_SECONDS and (sure or 0) < UNSURE_LANGUAGE:
        return held, True
    return held, False


class SpeechToText:
    """Runs whisper-server on demand and turns recordings into text."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self._log = None
        self._signature: tuple[Any, ...] = ()
        self.port = 0
        self.state = "stopped"  # stopped | starting | ready | failed
        self.error = ""

    def status(self) -> dict[str, Any]:
        if self.state == "ready" and self._process is not None and self._process.poll() is not None:
            self.state, self.error = "failed", f"Speech recognition stopped unexpectedly (code {self._process.returncode}). See voice.log."
        return {"state": self.state, "error": self.error}

    def _check_paths(self, settings: dict[str, Any]) -> tuple[Path, Path]:
        server = Path(str(settings.get("voice_stt_path") or ""))
        model = Path(str(settings.get("voice_stt_model") or ""))
        if not settings.get("voice_stt_path") or not server.is_file():
            raise VoiceError("Set the path to whisper-server.exe in Settings > Voice first.")
        if server.stem.lower() != "whisper-server":
            raise VoiceError("The speech path must point to whisper-server (from whisper.cpp).")
        if not settings.get("voice_stt_model") or not model.is_file():
            raise VoiceError("Pick a whisper model file (ggml-...bin) in Settings > Voice first.")
        return server, model

    def ensure_started(self, settings: dict[str, Any]) -> None:
        with self._lock:
            server, model = self._check_paths(settings)
            signature = (str(server), str(model), settings.get("voice_language"), bool(settings.get("voice_stt_gpu")), int(settings.get("threads") or 0))
            if self._process is not None and self._process.poll() is None and signature == self._signature and self.state in ("starting", "ready"):
                pass
            else:
                self._stop_locked()
                self.port = free_port()
                self._log = (self.home / "voice.log").open("ab")
                kwargs: dict[str, Any] = {"stdout": self._log, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL, "cwd": str(server.parent)}
                if sys.platform == "win32":
                    kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                try:
                    self._process = subprocess.Popen(build_stt_args(str(server), str(model), self.port, settings), **kwargs)
                except OSError as error:
                    self.state, self.error = "failed", f"Could not start speech recognition: {error}"
                    raise VoiceError(self.error) from error
                self._signature = signature
                self.state, self.error = "starting", ""
            process, port = self._process, self.port
        deadline = time.monotonic() + STT_START_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if self.state == "ready":
                return
            if process.poll() is not None:
                self.state, self.error = "failed", f"Speech recognition closed while loading (code {process.returncode}). See voice.log."
                raise VoiceError(self.error)
            for path in ("/health", "/"):
                try:
                    with _OPENER.open(f"http://127.0.0.1:{port}{path}", timeout=2) as response:
                        if response.status == 200:
                            self.state = "ready"
                            return
                except (urllib.error.URLError, OSError, TimeoutError):
                    pass
            time.sleep(0.4)
        self.state, self.error = "failed", "Speech recognition took too long to start."
        raise VoiceError(self.error)

    def transcribe(self, audio: bytes, settings: dict[str, Any], *, prompt: str = "", audio_ctx: int | None = None, language: str | None = None) -> dict[str, Any]:
        """language: hear the clip in this language instead of whisper guessing (used for a short, unsure
        clip in a chat already being spoken in that language)."""
        info = inspect_wav(audio)
        self.ensure_started(settings)
        # verbose_json carries the language whisper heard and how sure it was.
        fields = {"response_format": "verbose_json", "temperature": "0.0", "no_timestamps": "true"}
        if language:
            fields["language"] = language
        context = audio_context(info["seconds"], bool(settings.get("voice_fast_stt", True))) if audio_ctx is None else audio_ctx
        if context:
            fields["audio_ctx"] = str(context)
        hint = speech_hint(prompt)
        if hint:
            fields["prompt"] = hint
        body, kind = _multipart(fields, {"file": ("speech.wav", bytes(audio), "audio/wav")})
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}/inference", data=body, method="POST", headers={"Content-Type": kind})
        started = time.monotonic()
        try:
            with _OPENER.open(request, timeout=STT_REQUEST_TIMEOUT_SECONDS) as response:
                payload = json.loads(response.read().decode("utf-8", errors="replace") or "{}")
        except urllib.error.HTTPError as error:
            raise VoiceError(f"Speech recognition refused the recording (HTTP {error.code}).") from error
        except (urllib.error.URLError, OSError, TimeoutError, json.JSONDecodeError) as error:
            raise VoiceError(f"Speech recognition did not answer: {error}") from error
        if isinstance(payload, dict) and payload.get("error"):
            raise VoiceError(f"Speech recognition failed: {payload['error']}")
        text = str((payload or {}).get("text") or "") if isinstance(payload, dict) else ""
        # whisper marks silence and noise like "[BLANK_AUDIO]" or "(wind blowing)".
        text = re.sub(r"\[[A-Z_ ]+\]|\((?:[a-z ]+)\)", " ", text)
        text = said_once(re.sub(r"\s+", " ", text).strip(), info["seconds"])
        heard, sure = heard_language(payload if isinstance(payload, dict) else {})
        return {"text": text, "seconds": info["seconds"], "took": round(time.monotonic() - started, 2), "language": language or heard, "language_p": None if language else sure}

    def _stop_locked(self) -> None:
        process, self._process = self._process, None
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
        if self._log is not None:
            self._log.close()
            self._log = None
        self.state, self.error = "stopped", ""

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()


# ---- speech out -----------------------------------------------------------------------


def kokoro_available() -> bool:
    try:
        import kokoro_onnx  # noqa: F401
    except Exception:  # noqa: BLE001 - any import problem means "not available"
        return False
    return True


# Kokoro voice names start with a language letter and f (woman) or m (man): af_heart is
# an American English woman's voice.
KOKORO_LANGUAGES = {
    "a": ("en-us", "American English"), "b": ("en-gb", "British English"), "e": ("es", "Spanish"),
    "f": ("fr-fr", "French"), "h": ("hi", "Hindi"), "i": ("it", "Italian"), "j": ("ja", "Japanese"),
    "p": ("pt-br", "Brazilian Portuguese"), "z": ("cmn", "Mandarin Chinese"),
}
KOKORO_NAME = re.compile(r"^[a-z]{2}_[a-z0-9]{1,24}$")


def describe_kokoro_voice(name: str) -> dict[str, str]:
    language = KOKORO_LANGUAGES.get(name[:1], ("en-us", "Other"))
    gender = {"f": "woman", "m": "man"}.get(name[1:2], "")
    return {"name": name, "label": name.split("_", 1)[-1].replace("_", " ").title(), "language": language[1], "lang": language[0], "gender": gender}


VOICEA_START_TIMEOUT_SECONDS = 600  # loading a 1.7B model on a processor takes a while
VOICEA_REQUEST_TIMEOUT_SECONDS = 300


class LocalVoiceServer:
    """Runs qwen_tts_server.py with the voice's own Python and keeps it loaded."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self._lock = threading.Lock()
        self._process: subprocess.Popen[bytes] | None = None
        self._signature: tuple[str, ...] = ()
        self.port = 0
        self.state = "stopped"
        self.detail = ""
        self.script = Path(__file__).with_name("qwen_tts_server.py")

    def status(self) -> dict[str, Any]:
        return {"state": self.state, "detail": self.detail}

    def _check(self, settings: dict[str, Any]) -> tuple[Path, Path]:
        python = Path(str(settings.get("voice_voicea_python") or ""))
        folder = Path(str(settings.get("voice_voicea_folder") or ""))
        if not settings.get("voice_voicea_python") or not python.is_file() or not python.name.lower().startswith("python"):
            raise VoiceError("Set the Python that has your voice installed (python.exe in its .venv) in Settings > Voice.")
        if not settings.get("voice_voicea_folder") or not (folder / "model").is_dir():
            raise VoiceError("Set your voice's folder (the one with model\\ in it) in Settings > Voice.")
        return python, folder

    def _health(self, timeout: float = 2.0) -> tuple[int, dict[str, Any]]:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(f"http://127.0.0.1:{self.port}/health", timeout=timeout) as response:
                return response.status, json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as error:
            try:
                return error.code, json.loads(error.read() or b"{}")
            except json.JSONDecodeError:
                return error.code, {}
        except (urllib.error.URLError, OSError, json.JSONDecodeError):
            return 0, {}

    def ensure_started(self, settings: dict[str, Any]) -> None:
        with self._lock:
            python, folder = self._check(settings)
            speaker = str(settings.get("voice_voicea_speaker") or "")
            signature = (str(python), str(folder), speaker, str(bool(settings.get("voice_voicea_gpu"))))
            running = self._process is not None and self._process.poll() is None
            if running and signature == self._signature and self.state == "ready":
                return
            if not running or signature != self._signature:
                self._stop_locked()
                self.port = free_port()
                args = [str(python), str(self.script), "--folder", str(folder), "--port", str(self.port)]
                if speaker:
                    args += ["--speaker", speaker]
                if settings.get("voice_voicea_gpu"):
                    args.append("--gpu")
                log = (self.home / "voice-a.log").open("ab")
                kwargs: dict[str, Any] = {"stdout": log, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL, "cwd": str(folder)}
                if sys.platform == "win32":
                    kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                try:
                    self._process = subprocess.Popen(args, **kwargs)
                except OSError as error:
                    raise VoiceError(f"Could not start your voice: {error}") from error
                finally:
                    log.close()
                self._signature = signature
                self.state = "starting"
                self.detail = ""
            deadline = time.monotonic() + VOICEA_START_TIMEOUT_SECONDS
            while time.monotonic() < deadline:
                if self._process is None or self._process.poll() is not None:
                    self.state = "failed"
                    self.detail = "Your voice stopped while loading. See voice-a.log in the app's data folder."
                    raise VoiceError(self.detail)
                code, body = self._health()
                if code == 200:
                    self.state = "ready"
                    return
                if code == 500:
                    self.state = "failed"
                    self.detail = str(body.get("error") or "Your voice could not load.")[:300]
                    self._stop_locked()
                    raise VoiceError(f"Your voice could not load: {self.detail}")
                time.sleep(0.5)
            self.state = "failed"
            self.detail = "Your voice took too long to load."
            raise VoiceError(self.detail)

    def speak(self, text: str, settings: dict[str, Any]) -> bytes:
        self.ensure_started(settings)
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/speak", data=json.dumps({"text": text}).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=VOICEA_REQUEST_TIMEOUT_SECONDS) as response:
                data = response.read(MAX_AUDIO_BYTES + 1)
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")[:300]
            raise VoiceError(f"Your voice could not speak that: {detail}") from error
        except (urllib.error.URLError, OSError) as error:
            raise VoiceError(f"Could not reach your voice ({error}).") from error
        inspect_wav(data)
        return data

    def _stop_locked(self) -> None:
        if self._process is not None and self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._process.kill()
        self._process = None
        self.state = "stopped"

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()


# Common Indonesian words that are rare in English. Enough of them in a sentence means
# it is Indonesian, and an Indonesian voice reads it (Kokoro has none).
INDONESIAN_WORDS = set(
    "yang dan ini itu dengan untuk tidak ada saya anda kamu akan dari pada juga sudah bisa apa kami kita "
    "mereka karena atau tetapi tapi sangat lebih harus belum sedang terima kasih selamat pagi siang sore malam "
    "bagaimana berapa siapa mengapa kenapa dia aku adalah oleh dalam seperti hari bukan sekarang nanti boleh "
    "mau ingin sini sana tahu baik banyak sedikit semua jadi lagi saja hanya masih punya buat sama "
    "bagus betul benar salam lanjut coba silakan maaf tolong cerita ceritakan jelaskan sekali hebat pintar".split()
)


def piper_phoneme_ids(phonemes: str, config: dict[str, Any]) -> list[int]:
    """Piper's id sequence: ^ _ p1 _ p2 _ ... $. Newer voices (Piper 1.5) also have
    two-letter sounds like "aɪ"; those are matched first, longest first."""
    id_map: dict[str, list[int]] = config.get("phoneme_id_map") or {}
    multi = sorted((key for key in id_map if len(key) > 1), key=len, reverse=True)
    pad = id_map.get("_", [0])
    ids: list[int] = list(id_map.get("^", [1])) + list(pad)
    index = 0
    while index < len(phonemes):
        token = next((key for key in multi if phonemes.startswith(key, index)), phonemes[index])
        index += len(token)
        if token in id_map:
            ids.extend(id_map[token])
            ids.extend(pad)
    ids.extend(id_map.get("$", [2]))
    return ids


class PiperOnnx:
    """Runs a Piper .onnx voice in Python (onnxruntime + espeak-ng, both already
    installed with Kokoro). Needed for voices made with Piper 1.5, which the 2023
    piper.exe cannot load ("aɪ is not a single codepoint")."""

    def __init__(self, model: Path) -> None:
        try:
            import numpy
            import onnxruntime
            from kokoro_onnx.tokenizer import Tokenizer
        except ImportError as error:
            raise VoiceError("This voice needs Kokoro's parts installed. Run: pip install kokoro-onnx") from error
        config_path = Path(str(model) + ".json")
        try:
            self.config = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise VoiceError(f"The voice's settings file is missing: {config_path.name}") from error
        Tokenizer()  # points phonemizer at the espeak-ng that ships with Kokoro
        self.numpy = numpy
        self.session = onnxruntime.InferenceSession(str(model), providers=["CPUExecutionProvider"])
        self.inputs = {item.name for item in self.session.get_inputs()}
        self.lock = threading.Lock()

    def phonemize(self, text: str) -> str:
        import phonemizer
        from kokoro_onnx.tokenizer import _espeak_lock

        language = (self.config.get("espeak") or {}).get("voice") or "en-us"
        with _espeak_lock:
            return phonemizer.phonemize(text, language, preserve_punctuation=True, with_stress=True).strip()

    def speak(self, text: str, speed: float = 1.0) -> bytes:
        numpy = self.numpy
        inference = self.config.get("inference") or {}
        ids = piper_phoneme_ids(self.phonemize(text), self.config)
        feed: dict[str, Any] = {
            "input": numpy.array([ids], dtype=numpy.int64),
            "input_lengths": numpy.array([len(ids)], dtype=numpy.int64),
            "scales": numpy.array([inference.get("noise_scale", 0.667), float(inference.get("length_scale", 1.0)) / max(0.25, speed), inference.get("noise_w", 0.8)], dtype=numpy.float32),
        }
        if "sid" in self.inputs:
            feed["sid"] = numpy.array([int(self.config.get("default_speaker_id") or 0)], dtype=numpy.int64)
        with self.lock:
            try:
                audio = self.session.run(None, feed)[0]
            except Exception as error:  # noqa: BLE001
                raise VoiceError(f"The voice could not speak that: {error}") from error
        return float_samples_to_wav(audio, int((self.config.get("audio") or {}).get("sample_rate", 22050)))


_ENGLISH = frozenset(
    "the and you your is are to of it that this can with what how for only not an was were be have has had "
    "my me we they on in at from by but or if so all more than as do does did will would should very about "
    "there their our who when which".split()
)


def looks_english(text: str) -> bool:
    """Two or more common English words, and more of them than Indonesian ones (none are in both lists)."""
    words = re.findall(r"[a-zA-Z]+", str(text or "").lower())
    english = sum(1 for word in words if word in _ENGLISH)
    return english >= 2 and english > sum(1 for word in words if word in INDONESIAN_WORDS)


def looks_indonesian(text: str) -> bool:
    words = re.findall(r"[a-zA-Z]+", str(text or "").lower())
    if not words:
        return False
    hits = sum(1 for word in words if word in INDONESIAN_WORDS)
    return hits >= 2 and hits / len(words) >= 0.2 or (len(words) <= 3 and hits >= 1 and hits == len(words))


def speak_indonesian(text: str, language: str | None = None) -> bool:
    """Whether the Indonesian voice reads this line. In an Indonesian chat a line needs at least one
    Indonesian word and must not read as English: labels like "**Held:**", "1." or "Practice
    estimate: 1+ to 2." went to the Indonesian voice on the laptop. Markdown marks are not words."""
    plain = re.sub(r"[*_#>`~]+", " ", str(text or ""))
    if looks_indonesian(plain):
        return True
    if language != "id" or looks_english(plain):
        return False
    words = re.findall(r"[a-zA-Z]+", plain.lower())
    return any(word in INDONESIAN_WORDS for word in words)


class TextToSpeech:
    """Makes WAV audio from text with Piper, Kokoro or your own voice. "system" voices
    play in the window."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self._lock = threading.Lock()
        self._kokoro = None
        self._kokoro_files: tuple[str, str] = ("", "")
        self._onnx_voices: dict[str, Any] = {}
        self.voicea = LocalVoiceServer(home)

    def _kokoro_engine(self, settings: dict[str, Any]) -> Any:
        model = str(settings.get("voice_kokoro_model") or "")
        voices = str(settings.get("voice_kokoro_voices") or "")
        if not model or not Path(model).is_file():
            raise VoiceError("Pick the Kokoro model file (kokoro-v1.0.onnx) in Settings > Voice.")
        if not voices or not Path(voices).is_file():
            raise VoiceError("Pick the Kokoro voices file (voices-v1.0.bin) in Settings > Voice.")
        if self._kokoro is None or self._kokoro_files != (model, voices):
            try:
                from kokoro_onnx import Kokoro
            except Exception as error:  # noqa: BLE001
                raise VoiceError("Kokoro is not installed. Run: pip install kokoro-onnx") from error
            try:
                self._kokoro = Kokoro(model, voices)
            except Exception as error:  # noqa: BLE001 - surface the library's own message
                raise VoiceError(f"Kokoro could not load its files: {error}") from error
            self._kokoro_files = (model, voices)
        return self._kokoro

    def kokoro_voices(self, settings: dict[str, Any]) -> list[str]:
        try:
            with self._lock:
                engine = self._kokoro_engine(settings)
                return sorted(str(name) for name in engine.get_voices())
        except (VoiceError, AttributeError):
            return []

    def synthesize(self, text: str, settings: dict[str, Any], language: str | None = None) -> bytes:
        """language: the language the chat is being spoken in, when known. A short Indonesian line that
        looks_indonesian() misses ("Apa buktinya?") still gets the Indonesian voice in an Indonesian chat."""
        text = re.sub(r"\s+", " ", str(text or "")).strip()
        if not text:
            raise VoiceError("Nothing to say.")
        if len(text) > MAX_SPEAK_CHARS:
            raise VoiceError("That is too much text to speak at once.")
        mode = settings.get("voice_tts")
        speed = float(settings.get("voice_speed") or 1.0)
        indonesian = str(settings.get("voice_indonesian_model") or "")
        if indonesian and mode != "off" and speak_indonesian(text, language):
            # Indonesian is read by its own Piper voice, whatever the main voice is. It runs
            # in Python, so no piper.exe is needed (and Piper 1.5 voices work).
            return self._piper_onnx(Path(indonesian), text, speed)
        if mode == "kokoro":
            with self._lock:
                engine = self._kokoro_engine(settings)
                voice = str(settings.get("voice_kokoro_voice") or "af_heart")
                lang = describe_kokoro_voice(voice)["lang"]
                try:
                    samples, rate = engine.create(text, voice=voice, speed=speed, lang=lang)
                except Exception as error:  # noqa: BLE001
                    raise VoiceError(f"Kokoro could not speak that: {error}") from error
            return float_samples_to_wav(samples, int(rate))
        if mode == "piper":
            return self._piper(text, settings, speed)
        if mode == "voicea":
            return self.voicea.speak(text, settings)
        raise VoiceError("Spoken replies use the system voice, which plays in the window.")

    def _piper_onnx(self, model: Path, text: str, speed: float) -> bytes:
        if not model.is_file() or model.suffix.lower() != ".onnx":
            raise VoiceError("Pick the Indonesian voice (.onnx) in Settings > Voice.")
        with self._lock:
            if self._onnx_voices.get(str(model)) is None:
                self._onnx_voices = {str(model): PiperOnnx(model)}  # keep one loaded
            engine = self._onnx_voices[str(model)]
        return engine.speak(text, speed)

    def _piper(self, text: str, settings: dict[str, Any], speed: float) -> bytes:
        program = Path(str(settings.get("voice_piper_path") or ""))
        voice = Path(str(settings.get("voice_piper_model") or ""))
        if not settings.get("voice_piper_path") or not program.is_file() or program.stem.lower() != "piper":
            raise VoiceError("Set the path to piper.exe in Settings > Voice.")
        if not settings.get("voice_piper_model") or not voice.is_file() or voice.suffix.lower() != ".onnx":
            raise VoiceError("Pick a Piper voice (.onnx) in Settings > Voice.")
        with tempfile.TemporaryDirectory(prefix="axiom-voice-") as folder:
            output = Path(folder) / "speech.wav"
            # Piper's length scale is the inverse of speed: 0.8 speaks faster.
            args = [str(program), "--model", str(voice), "--output_file", str(output), "--length_scale", f"{1.0 / speed:.3f}"]
            kwargs: dict[str, Any] = {"input": text.encode("utf-8"), "stdout": subprocess.DEVNULL, "stderr": subprocess.PIPE, "timeout": TTS_TIMEOUT_SECONDS, "cwd": str(program.parent)}
            if sys.platform == "win32":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                result = subprocess.run(args, **kwargs, check=False)
            except subprocess.TimeoutExpired as error:
                raise VoiceError("Piper took too long to speak.") from error
            except OSError as error:
                raise VoiceError(f"Could not start Piper: {error}") from error
            if result.returncode != 0 or not output.is_file():
                detail = result.stderr.decode("utf-8", errors="replace").strip().splitlines()[-1:] or [""]
                raise VoiceError(f"Piper could not speak that (code {result.returncode}). {detail[0]}".strip())
            data = output.read_bytes()
        inspect_wav(data)
        return data
