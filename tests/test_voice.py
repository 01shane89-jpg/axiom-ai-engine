from __future__ import annotations

import http.client
import io
import json
import os
import stat
import sys
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from axiom_ai_engine.config import DEFAULT_SETTINGS, SettingsError, validate_settings
from axiom_ai_engine.server import AppServer, Services
from axiom_ai_engine.voice import (
    MAX_AUDIO_BYTES,
    SpeechToText,
    TextToSpeech,
    VoiceError,
    build_stt_args,
    clean_for_speech,
    float_samples_to_wav,
    inspect_wav,
    speech_chunks,
)


def make_wav(seconds: float = 1.0, rate: int = 16000, channels: int = 1, width: int = 2) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(width)
        writer.setframerate(rate)
        writer.writeframes(b"\x00" * int(seconds * rate) * channels * width)
    return buffer.getvalue()


# ---- what gets said -------------------------------------------------------------------


def test_speech_skips_code_links_and_markdown():
    text = "## Plan\n\n- **Fix** the `add` function\n- See [the docs](https://example.com/x)\n\n```python\nprint('hi')\n```\nDone at https://example.com/page"
    spoken = clean_for_speech(text)
    assert "print" not in spoken and "```" not in spoken and "**" not in spoken and "#" not in spoken
    assert "https" not in spoken and "the docs" in spoken
    assert "Fix the add function" in spoken
    assert "code on screen" in spoken and "a link on screen" in spoken


def test_speech_skips_tables_and_long_paths():
    spoken = clean_for_speech("| a | b |\n| --- | --- |\n| 1 | 2 |\nSaved to C:\\Users\\me\\project\\src\\app.py")
    assert "---" not in spoken and "a file path on screen" in spoken


def test_chunks_are_sentence_sized():
    text = " ".join(f"Sentence number {index} is here." for index in range(60))
    chunks = speech_chunks(text, max_chars=120)
    assert len(chunks) > 5 and all(len(chunk) <= 120 for chunk in chunks)
    assert " ".join(chunks) == clean_for_speech(text)
    long_word_run = "word " * 200
    assert all(len(chunk) <= 120 for chunk in speech_chunks(long_word_run, max_chars=120))
    assert speech_chunks("```\ncode only\n```") == ["I've put the code on screen."]
    assert speech_chunks("") == []


# ---- recordings -----------------------------------------------------------------------


def test_wav_checks():
    assert inspect_wav(make_wav(2.0))["seconds"] == 2.0
    with pytest.raises(VoiceError):
        inspect_wav(b"")
    with pytest.raises(VoiceError):
        inspect_wav(b"RIFF0000WAVE" + b"\x00" * 40)
    with pytest.raises(VoiceError):
        inspect_wav(b"ID3" + b"\x00" * 100)  # an mp3, not a wav
    with pytest.raises(VoiceError):
        inspect_wav(make_wav(0.5, width=1))  # 8-bit
    with pytest.raises(VoiceError):
        inspect_wav(b"\x00" * (MAX_AUDIO_BYTES + 1))


def test_float_samples_become_wav():
    data = float_samples_to_wav([0.0, 0.5, -0.5, 2.0], 24000)
    info = inspect_wav(data)
    assert info["rate"] == 24000 and info["channels"] == 1
    with wave.open(io.BytesIO(data)) as reader:
        assert reader.getnframes() == 4


# ---- settings -------------------------------------------------------------------------


def test_voice_settings_are_checked():
    good = validate_settings({**DEFAULT_SETTINGS, "voice_tts": "kokoro", "voice_kokoro_voice": "bf_emma", "voice_language": "JA", "voice_speed": "1.2"})
    assert good["voice_language"] == "ja" and good["voice_speed"] == 1.2
    for bad in ({"voice_tts": "cloud"}, {"voice_speed": 5}, {"voice_language": "english!"}, {"voice_kokoro_voice": "../x"}, {"voice_auto_send": "yes"}, {"voice_stt_path": "a\x00b"}):
        with pytest.raises(SettingsError):
            validate_settings({**DEFAULT_SETTINGS, **bad})


# ---- speech in ------------------------------------------------------------------------


def test_whisper_runs_on_loopback_and_off_the_graphics_card_by_default():
    args = build_stt_args("whisper-server", "ggml.bin", 5000, {**DEFAULT_SETTINGS, "threads": 8})
    assert args[args.index("--host") + 1] == "127.0.0.1" and "--no-gpu" in args and args[args.index("--threads") + 1] == "8"
    assert "--no-gpu" not in build_stt_args("whisper-server", "ggml.bin", 5000, {**DEFAULT_SETTINGS, "voice_stt_gpu": True})


def test_speech_in_needs_the_right_program(home, tmp_path):
    stt = SpeechToText(home)
    with pytest.raises(VoiceError, match="whisper-server"):
        stt.transcribe(make_wav(), dict(DEFAULT_SETTINGS))
    wrong = tmp_path / "other.exe"
    wrong.write_bytes(b"x")
    model = tmp_path / "ggml.bin"
    model.write_bytes(b"x")
    with pytest.raises(VoiceError, match="must point to whisper-server"):
        stt.transcribe(make_wav(), {**DEFAULT_SETTINGS, "voice_stt_path": str(wrong), "voice_stt_model": str(model)})


class FakeWhisper(BaseHTTPRequestHandler):
    received: list[bytes] = []

    def log_message(self, *args):
        return

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        FakeWhisper.received.append(body)
        payload = json.dumps({"text": " Hello there. [BLANK_AUDIO] (wind blowing) "}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def test_transcribe_sends_the_recording_and_cleans_the_text(home, monkeypatch):
    fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeWhisper)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    try:
        stt = SpeechToText(home)
        monkeypatch.setattr(stt, "ensure_started", lambda settings: setattr(stt, "port", fake.server_address[1]))
        audio = make_wav(1.5)
        result = stt.transcribe(audio, dict(DEFAULT_SETTINGS))
        assert result["text"] == "Hello there." and result["seconds"] == 1.5
        body = FakeWhisper.received[-1]
        assert b'name="file"' in body and audio in body and b'name="response_format"' in body
        assert not list(home.glob("**/*.wav"))  # recordings are never written to disk
    finally:
        fake.shutdown()
        fake.server_close()


# ---- speech out -----------------------------------------------------------------------


def test_speech_out_modes(home):
    tts = TextToSpeech(home)
    with pytest.raises(VoiceError, match="system voice"):
        tts.synthesize("hi", {**DEFAULT_SETTINGS, "voice_tts": "system"})
    with pytest.raises(VoiceError, match="Nothing to say"):
        tts.synthesize("   ", {**DEFAULT_SETTINGS, "voice_tts": "piper"})
    with pytest.raises(VoiceError, match="too much"):
        tts.synthesize("a" * 5000, {**DEFAULT_SETTINGS, "voice_tts": "piper"})
    with pytest.raises(VoiceError, match="piper.exe"):
        tts.synthesize("hi", {**DEFAULT_SETTINGS, "voice_tts": "piper"})
    with pytest.raises(VoiceError, match="kokoro-v1.0.onnx"):
        tts.synthesize("hi", {**DEFAULT_SETTINGS, "voice_tts": "kokoro"})


@pytest.mark.skipif(os.name == "nt", reason="the fake piper is a POSIX script")
def test_piper_is_run_with_the_text_on_stdin(home, tmp_path):
    program = tmp_path / "piper"
    log = tmp_path / "said.txt"
    program.write_text(
        f"#!{sys.executable}\n"
        "import sys, wave\n"
        "args = sys.argv[1:]\n"
        "out = args[args.index('--output_file') + 1]\n"
        f"open({str(log)!r}, 'w').write(sys.stdin.read() + '|' + args[args.index('--length_scale') + 1])\n"
        "w = wave.open(out, 'wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(22050); w.writeframes(b'\\0\\0' * 2205); w.close()\n",
        encoding="utf-8",
    )
    program.chmod(program.stat().st_mode | stat.S_IEXEC)
    voice = tmp_path / "en_US-lessac-medium.onnx"
    voice.write_bytes(b"x")
    data = TextToSpeech(home).synthesize("Hello world", {**DEFAULT_SETTINGS, "voice_tts": "piper", "voice_piper_path": str(program), "voice_piper_model": str(voice), "voice_speed": 1.25})
    assert inspect_wav(data)["rate"] == 22050
    assert log.read_text() == "Hello world|0.800"


# ---- through the app's API ------------------------------------------------------------


@pytest.fixture
def app(home):
    services = Services(home)
    server = AppServer(services)
    server.start()
    yield server, services
    server.stop()


def call(server, method, path, payload=None, kind="application/json"):
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    headers = {"Host": f"127.0.0.1:{server.port}", "X-Axiom-Token": server.token}
    if payload is not None:
        headers["Content-Type"] = kind
    connection.request(method, path, body=payload, headers=headers)
    response = connection.getresponse()
    data = response.read()
    connection.close()
    return response.status, data, dict(response.getheaders())


def test_voice_api(app, monkeypatch):
    server, services = app
    status, data, _ = call(server, "GET", "/api/voice/status")
    assert status == 200 and json.loads(data)["speech_out"] == "system"

    status, data, _ = call(server, "POST", "/api/voice/script", json.dumps({"text": "**Hi.** ```x```"}))
    assert status == 200 and json.loads(data)["chunks"][0].startswith("Hi.")

    # A recording must come as audio/wav, not JSON.
    assert call(server, "POST", "/api/voice/transcribe", json.dumps({"audio": "x"}))[0] == 415
    status, data, _ = call(server, "POST", "/api/voice/transcribe", make_wav(), kind="audio/wav")
    assert status == 400 and "whisper-server" in json.loads(data)["error"]

    monkeypatch.setattr(services.stt, "transcribe", lambda audio, settings, **kw: {"text": "open the notes", "seconds": 1.0, "took": 0.1})
    status, data, _ = call(server, "POST", "/api/voice/transcribe", make_wav(), kind="audio/wav")
    assert status == 200 and json.loads(data)["text"] == "open the notes"
    log = (services.home / "audit.jsonl").read_text(encoding="utf-8")
    assert "voice_heard" in log and "open the notes" not in log  # sizes only, never the words

    monkeypatch.setattr(services.tts, "synthesize", lambda text, settings, language=None: make_wav(0.2))
    status, data, headers = call(server, "POST", "/api/voice/speak", json.dumps({"text": "hello"}))
    assert status == 200 and headers["Content-Type"] == "audio/wav" and data[:4] == b"RIFF"
    assert "media-src 'self' blob:" in headers["Content-Security-Policy"]


def test_voice_api_needs_token(app):
    server, _ = app
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    connection.request("POST", "/api/voice/transcribe", body=make_wav(), headers={"Host": f"127.0.0.1:{server.port}", "Content-Type": "audio/wav"})
    assert connection.getresponse().status == 403
    connection.close()


def test_heard_language_reads_whisper_verbose_json():
    from axiom_ai_engine.voice import heard_language
    assert heard_language({"language": "indonesian", "language_probabilities": {"id": 0.97, "ms": 0.02}}) == ("id", 0.97)
    assert heard_language({"detected_language": "english", "detected_language_probability": 0.5}) == ("en", 0.5)
    assert heard_language({}) == (None, None)


def test_a_short_unsure_clip_keeps_the_chat_language_and_a_clear_one_changes_it():
    from axiom_ai_engine.voice import settle_language
    # measured: Indonesian sentences of ~5 s heard at p 0.97; 1.4-2 s clips at p 0.46-0.57
    assert settle_language(None, "id", 0.97, 5.7) == ("id", False)
    assert settle_language("id", "en", 0.5, 1.45) == ("id", True)       # heard again in Indonesian
    assert settle_language("id", "en", 0.55, 3.1) == ("id", False)      # longer: kept as heard, no switch
    assert settle_language("id", "en", 0.9, 3.1) == ("en", False)       # clear English switches back


def test_indonesian_chat_gets_the_indonesian_voice_for_lines_the_word_check_misses():
    from axiom_ai_engine.voice import looks_english, looks_indonesian
    line = "Apa buktinya?"
    assert not looks_indonesian(line) and not looks_english(line)
    assert looks_english("You can open the map and pick a country.")
    # The line the OPI feedback form always ends with went to the Indonesian voice on the laptop.
    assert looks_english("Practice estimate: 1+ to 2. Practice estimate only, not an official rating.")
    assert not looks_english("Tesnya sudah cukup.") and not looks_english("Apa yang Anda lakukan di sana?")


def test_spoken_turn_note_names_the_language_heard():
    from axiom_ai_engine.agents import VOICE_NOTE, voice_note
    assert "reply in Indonesian" in voice_note("id")
    assert voice_note(None) == VOICE_NOTE and voice_note("xx") == VOICE_NOTE


def test_transcribe_route_hears_a_short_unsure_clip_in_the_chats_language(app, monkeypatch):
    server, services = app
    asked = []

    def fake(audio, settings, **kw):
        asked.append(kw.get("language"))
        if kw.get("language"):
            return {"text": "Ya!", "seconds": 1.4, "took": 0.1, "language": kw["language"], "language_p": None}
        clear = len(asked) == 1
        return {"text": "Hari ini Anda bisa membantu saya." if clear else "Yeah!", "seconds": 5.0 if clear else 1.4,
                "took": 0.1, "language": "id" if clear else "en", "language_p": 0.97 if clear else 0.5}

    monkeypatch.setattr(services.stt, "transcribe", fake)
    call(server, "POST", "/api/voice/transcribe?conversation=c1", make_wav(), kind="audio/wav")
    assert services.spoken_language["c1"] == "id" and services.turn_language["c1"] == "id"
    status, data, _ = call(server, "POST", "/api/voice/transcribe?conversation=c1", make_wav(), kind="audio/wav")
    assert json.loads(data)["text"] == "Ya!" and asked == [None, None, "id"] and services.turn_language["c1"] == "id"
    # A word said over her is heard the same way, but changes nothing about the chat.
    services.spoken_language["c1"], services.turn_language["c1"] = "id", "en"
    status, data, _ = call(server, "POST", "/api/voice/transcribe?conversation=c1&aside=1", make_wav(), kind="audio/wav")
    assert json.loads(data)["text"] == "Ya!" and services.spoken_language["c1"] == "id" and services.turn_language["c1"] == "en"


def test_a_short_sound_whisper_loops_on_is_written_once():
    from axiom_ai_engine.voice import said_once

    assert said_once("Right. Right. Right. Right. Right. Right. Right. Right. Right. Right.", 0.9) == "Right."
    assert said_once("Wait a second. Wait a second. Wait a second. Wait a second.", 1.2) == "Wait a second."
    assert said_once("Get your house. Get your house.", 1.07) == "Get your house."
    assert said_once("Stop, stop, stop.", 1.2) == "Stop, stop, stop."
    assert said_once("No, no, no, no, no.", 2.0) == "No, no, no, no, no."
    assert said_once("Open the map and show me the ships near Taiwan.", 1.0) == "Open the map and show me the ships near Taiwan."
    assert said_once("", 0.0) == ""


def test_feedback_labels_keep_the_main_voice_in_an_indonesian_chat():
    from axiom_ai_engine.voice import speak_indonesian

    for line in ["**Practice Estimate:** 1+ to 2.", "**Held:**", "**Broke down:**", "1.", "- You said:", "The mock test is over."]:
        assert not speak_indonesian(line, "id"), line
    for line in ["Apa buktinya?", "Bagus!", "Baik, terima kasih.", "Silakan coba dalam bahasa Indonesia.", "Tesnya sudah cukup."]:
        assert speak_indonesian(line, "id"), line
    assert not speak_indonesian("Held:", None) and speak_indonesian("Saya pergi ke pantai dengan teman saya.", None)

def test_clean_for_speech_drops_emoji_and_symbols_read_aloud():
    # Shane, 22 Dec: "sam reads emojies and also punchtuation". Kokoro/espeak read these as
    # words ("smiling face with smiling eyes", "white heavy check mark", "asterisk", "slash").
    spoken = clean_for_speech("Hello 😊 there! 👍🏽 Done ✅. Next → step *really* #tag yes/no ~5 km Wow!!! Hmm…")
    assert spoken == "Hello there! Done. Next, step really tag yes or no about 5 km Wow! Hmm."
    assert clean_for_speech("• item one\n• item two") == "Item one. Item two."
    # Kept: contractions, real quotes, numbers with a slash, degrees, currency, percent.
    kept = clean_for_speech("It's 24/7, 30°C, $5 and 50%. She said \"go\".")
    assert kept == "It's 24/7, 30°C, $5 and 50%. She said \"go\"."
    # Indonesian goes through the same cleaning.
    assert clean_for_speech("Selamat pagi 🙂, apa kabar?") == "Selamat pagi, apa kabar?"
