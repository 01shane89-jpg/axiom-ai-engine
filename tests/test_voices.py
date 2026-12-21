"""Picking voices: the Kokoro list, trying a voice before picking it, and your own
voice run by a separate local speech server."""

from __future__ import annotations

import io
import json
import sys
import wave

import pytest

from axiom_ai_engine.config import DEFAULT_SETTINGS, SettingsError, validate_settings
from axiom_ai_engine.voice import LocalVoiceServer, VoiceError, describe_kokoro_voice
from test_server import app, request  # noqa: F401  (fixture)

FAKE_VOICE_SERVER = r'''
import argparse, io, json, wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
p = argparse.ArgumentParser(); p.add_argument("--folder"); p.add_argument("--port", type=int); p.add_argument("--speaker", default=""); p.add_argument("--gpu", action="store_true")
a = p.parse_args()
def wav():
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000); w.writeframes(b"\0\0" * 2400)
    return b.getvalue()
class H(BaseHTTPRequestHandler):
    def log_message(self, *x): pass
    def do_GET(self):
        d = json.dumps({"ready": True, "speaker": a.speaker}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(d))); self.end_headers(); self.wfile.write(d)
    def do_POST(self):
        text = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["text"]
        if text == "fail":
            d = b'{"error": "boom"}'; self.send_response(500)
        else:
            d = wav(); self.send_response(200)
        self.send_header("Content-Length", str(len(d))); self.end_headers(); self.wfile.write(d)
ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()
'''


def test_kokoro_names_are_described():
    assert describe_kokoro_voice("af_heart") == {"name": "af_heart", "label": "Heart", "language": "American English", "lang": "en-us", "gender": "woman"}
    assert describe_kokoro_voice("bm_george")["language"] == "British English"
    assert describe_kokoro_voice("jf_alpha")["lang"] == "ja"
    assert describe_kokoro_voice("zm_yunxi")["gender"] == "man"


def test_voice_list_without_setup(app):  # noqa: F811
    server, *_ = app
    data = json.loads(request(server, "GET", "/api/voice/voices")[1])
    assert data["kokoro"] == {"ready": False, "voices": []}
    assert data["voicea"]["configured"] is False and data["current"]["voice_tts"] == "system"


def test_trying_a_voice_is_checked(app):  # noqa: F811
    server, *_ = app
    assert request(server, "POST", "/api/voice/speak", {"text": "hi", "try": {"voice_tts": "system"}})[0] == 400
    assert request(server, "POST", "/api/voice/speak", {"text": "hi", "try": {"voice_tts": "kokoro", "voice_kokoro_voice": "../x"}})[0] == 400
    assert request(server, "POST", "/api/voice/speak", {"text": "hi", "try": "kokoro"})[0] == 400
    # Not set up: a clear error, and nothing was saved.
    status, data, _ = request(server, "POST", "/api/voice/speak", {"text": "hi", "try": {"voice_tts": "kokoro", "voice_kokoro_voice": "bf_emma"}})
    assert status == 400 and b"Kokoro" in data
    assert json.loads(request(server, "GET", "/api/state")[1])["settings"]["voice_kokoro_voice"] == "af_heart"


def test_own_voice_settings_are_checked():
    good = validate_settings({**DEFAULT_SETTINGS, "voice_tts": "voicea", "voice_voicea_speaker": "me_1"})
    assert good["voice_tts"] == "voicea"
    for bad in ({"voice_voicea_speaker": "a b"}, {"voice_voicea_speaker": "x" * 41}, {"voice_voicea_gpu": "yes"}, {"voice_voicea_folder": "a\x00b"}):
        with pytest.raises(SettingsError):
            validate_settings({**DEFAULT_SETTINGS, **bad})


def _own_voice(tmp_path):
    folder = tmp_path / "voice"
    (folder / "model").mkdir(parents=True)
    script = tmp_path / "fake_voice_server.py"
    script.write_text(FAKE_VOICE_SERVER, encoding="utf-8")
    server = LocalVoiceServer(tmp_path)
    server.script = script
    settings = {**DEFAULT_SETTINGS, "voice_tts": "voicea", "voice_voicea_python": sys.executable, "voice_voicea_folder": str(folder), "voice_voicea_speaker": "me"}
    return server, settings


def test_own_voice_starts_once_speaks_and_stops(tmp_path):
    server, settings = _own_voice(tmp_path)
    try:
        audio = server.speak("Hello there.", settings)
        with wave.open(io.BytesIO(audio)) as reader:
            assert reader.getframerate() == 24000
        first = server._process.pid
        server.speak("Again.", settings)
        assert server._process.pid == first and server.status()["state"] == "ready"
        with pytest.raises(VoiceError, match="boom"):
            server.speak("fail", settings)
    finally:
        server.stop()
    assert server.status()["state"] == "stopped"


def test_own_voice_needs_its_python_and_folder(tmp_path):
    server, settings = _own_voice(tmp_path)
    with pytest.raises(VoiceError, match="Python"):
        server.speak("hi", {**settings, "voice_voicea_python": str(tmp_path / "nothing.exe")})
    with pytest.raises(VoiceError, match="folder"):
        server.speak("hi", {**settings, "voice_voicea_folder": str(tmp_path)})


def test_own_voice_that_cannot_load_says_why(tmp_path):
    server, settings = _own_voice(tmp_path)
    server.script = tmp_path / "broken.py"
    server.script.write_text("import sys; sys.exit(3)\n", encoding="utf-8")
    with pytest.raises(VoiceError, match="stopped while loading"):
        server.speak("hi", settings)
