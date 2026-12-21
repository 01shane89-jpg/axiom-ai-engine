"""A small local speech server for a Qwen3-TTS voice (for example your own cloned voice).

It runs with the voice's OWN Python (the one that has torch and qwen-tts installed), not
the engine's. The engine starts it when that voice is picked, keeps it running so the
model loads only once, and asks it for speech over 127.0.0.1.

    <voice python> qwen_tts_server.py --folder C:\\VoiceA --port 8796 [--gpu]

The folder holds:
    model/          the Qwen3-TTS model (a fine-tuned custom-voice model, or a base model)
    ref/qwen-ref.wav + ref/qwen-ref.txt   a reference clip and its words (base model only)
    tts.py          optional: a speakable(text) function that respells years, names...
A fine-tuned custom-voice model speaks as a named speaker: pass --speaker NAME (or put
the name in speaker.txt). Without a speaker name, the reference clip is used instead.

Only the standard library is used here besides the voice's own packages, and only
127.0.0.1 is served. GET /health answers when the model is loaded. POST /speak with
{"text": "..."} answers with a 16-bit mono WAV.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MAX_CHARS = 1200


def to_wav(samples, rate: int) -> bytes:
    import numpy as np

    data = np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(int(rate))
        out.writeframes((data * 32767).astype("<i2").tobytes())
    return buffer.getvalue()


class Voice:
    def __init__(self, folder: Path, gpu: bool, speaker: str = "") -> None:
        os.environ.setdefault("HF_HOME", str(folder / ".hf"))
        import torch
        from qwen_tts import Qwen3TTSModel

        self.torch = torch
        device = "cuda:0" if gpu and torch.cuda.is_available() else "cpu"
        if device == "cpu":
            torch.set_num_threads(max(1, (os.cpu_count() or 4) - 2))
        model = folder / "model"
        if not model.is_dir():
            raise SystemExit(f"No model folder at {model}")
        self.model = Qwen3TTSModel.from_pretrained(str(model), device_map=device, dtype=torch.bfloat16 if device != "cpu" else torch.float32)
        speaker_file = folder / "speaker.txt"
        self.speaker = speaker or (speaker_file.read_text(encoding="utf-8").strip() if speaker_file.is_file() else "")
        self.prompt = None
        ref_wav, ref_txt = folder / "ref" / "qwen-ref.wav", folder / "ref" / "qwen-ref.txt"
        if not self.speaker and ref_wav.is_file() and ref_txt.is_file():
            self.prompt = self.model.create_voice_clone_prompt(ref_audio=str(ref_wav), ref_text=ref_txt.read_text(encoding="utf-8").strip())
        if not self.speaker and self.prompt is None:
            raise SystemExit("Give the speaker name (--speaker) or a ref/ folder with a reference clip.")
        self.speakable = lambda text: text
        if (folder / "tts.py").is_file():
            sys.path.insert(0, str(folder))
            try:
                from tts import speakable  # type: ignore[import-not-found]

                self.speakable = speakable
            except Exception as error:  # noqa: BLE001 - the voice still works without it
                print(f"tts.py could not be loaded ({error}); speaking text as written", flush=True)
        self.lock = threading.Lock()
        self.device = device

    def speak(self, text: str) -> bytes:
        import numpy as np

        line = re.sub(r"\s*\[(short pause|long pause|pause|beat)\]\s*", " ", self.speakable(text)).replace("*", "").strip()
        with self.lock:
            if self.prompt is None:
                wavs, rate = self.model.generate_custom_voice(text=line, language="English", speaker=self.speaker, max_new_tokens=2048)
            else:
                wavs, rate = self.model.generate_voice_clone(text=line, language="English", voice_clone_prompt=self.prompt)
        samples = np.asarray(wavs[0], dtype=np.float32)
        loud = np.nonzero(np.abs(samples) > 0.01 * (np.abs(samples).max() or 1))[0]
        if len(loud):
            samples = samples[max(0, loud[0] - int(0.04 * rate)): loud[-1] + int(0.12 * rate)]
        return to_wav(samples, rate)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--folder", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--gpu", action="store_true")
    parser.add_argument("--speaker", default="")
    args = parser.parse_args()
    state: dict = {"voice": None, "error": ""}

    def load() -> None:
        try:
            state["voice"] = Voice(Path(args.folder), args.gpu, args.speaker)
            print(f"voice ready on {state['voice'].device}", flush=True)
        except BaseException as error:  # noqa: BLE001 - reported on /health
            state["error"] = f"{error.__class__.__name__}: {error}"
            print(state["error"], flush=True)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *items) -> None:
            return

        def _send(self, status: int, data: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _json(self, status: int, value: dict) -> None:
            self._send(status, json.dumps(value).encode(), "application/json")

        def _local(self) -> bool:
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            return host in ("127.0.0.1", "localhost")

        def do_GET(self) -> None:
            if not self._local() or self.path != "/health":
                self._json(404, {"error": "not found"})
            elif state["error"]:
                self._json(500, {"error": state["error"]})
            else:
                self._json(200 if state["voice"] else 503, {"ready": bool(state["voice"])})

        def do_POST(self) -> None:
            if not self._local() or self.path != "/speak":
                self._json(404, {"error": "not found"})
                return
            if not state["voice"]:
                self._json(503, {"error": state["error"] or "The voice is still loading."})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length > 64 * 1024:
                    raise ValueError("too long")
                text = str(json.loads(self.rfile.read(length) or b"{}").get("text") or "").strip()
            except (ValueError, json.JSONDecodeError):
                self._json(400, {"error": "Send {\"text\": \"...\"}."})
                return
            if not text or len(text) > MAX_CHARS:
                self._json(400, {"error": "Nothing to say, or too much at once."})
                return
            try:
                self._send(200, state["voice"].speak(text), "audio/wav")
            except Exception as error:  # noqa: BLE001
                self._json(500, {"error": f"{error.__class__.__name__}: {error}"})

    threading.Thread(target=load, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
