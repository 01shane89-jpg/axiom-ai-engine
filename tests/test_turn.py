"""Smart Turn: the sound picture it is given, and staying out of the way when it can't work."""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from axiom_ai_engine import turn
from axiom_ai_engine.config import DEFAULT_SETTINGS
from axiom_ai_engine.voice import VoiceError, float_samples_to_wav, silent_wav
from test_server import app  # noqa: F401  (fixture)
from test_voice import call


EXPECTED = [-0.1103, 1.8897, 1.7451, -0.1103, -0.1103]


class FakeSession:
    chance = 0.95
    shape = ["batch", 80, 800]
    opened = 0

    def __init__(self, path, options, providers):
        assert providers == ["CPUExecutionProvider"]
        FakeSession.opened += 1

    def get_inputs(self):
        return [SimpleNamespace(name="input_features", shape=FakeSession.shape)]

    def run(self, _outputs, feeds):
        picture = feeds["input_features"]
        assert picture.shape == (1, 80, 800) and picture.dtype == np.float32
        return [np.array([[FakeSession.chance]], dtype=np.float32)]


@pytest.fixture
def ready(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "onnxruntime", SimpleNamespace(SessionOptions=SimpleNamespace, InferenceSession=FakeSession))
    monkeypatch.setattr(FakeSession, "opened", 0)
    model = tmp_path / "smart-turn.onnx"
    model.write_bytes(b"model")
    return {**DEFAULT_SETTINGS, "voice_smart_turn": True, "voice_turn_model": str(model)}


def test_sound_picture_matches_whispers():
    # Values from transformers' WhisperFeatureExtractor(chunk_length=8) for this same tone.
    time = np.arange(16000) / 16000
    tone = (0.3 * np.sin(2 * np.pi * 440 * time)).astype(np.float32)
    picture = turn.features(tone, np, turn._mel_filters(np))
    assert picture.shape == (1, 80, 800)
    assert np.allclose(picture[0, [0, 11, 12, 40, 79], 750], EXPECTED, atol=1e-3)
    assert np.allclose(picture[0, :, :690], picture.min())  # silence goes in front, the words at the end


def test_judges_and_keeps_the_model_loaded(ready, monkeypatch):
    detector = turn.TurnDetector()
    assert detector.check(silent_wav(1), ready) == {"done": True, "chance": 0.95}
    monkeypatch.setattr(FakeSession, "chance", 0.7)  # fairly sure is not sure enough
    assert detector.check(silent_wav(12), ready)["done"] is False
    assert FakeSession.opened == 1


def test_says_plainly_what_is_missing(ready, monkeypatch, tmp_path):
    detector = turn.TurnDetector()
    with pytest.raises(VoiceError, match="Pick the Smart Turn model"):
        detector.check(silent_wav(1), {**ready, "voice_turn_model": ""})
    with pytest.raises(VoiceError, match="16 kHz"):
        detector.check(float_samples_to_wav([0.0] * 24000, 24000), ready)
    monkeypatch.setattr(FakeSession, "shape", ["batch", 128, 3000])
    with pytest.raises(VoiceError, match="not a Smart Turn"):
        detector.check(silent_wav(1), ready)
    monkeypatch.setitem(sys.modules, "onnxruntime", None)
    with pytest.raises(VoiceError, match="onnxruntime"):
        turn.TurnDetector().check(silent_wav(1), ready)


def test_route_answers_only_when_switched_on(app, ready):  # noqa: F811
    server, services, _ = app
    assert DEFAULT_SETTINGS["voice_smart_turn"] is False
    assert call(server, "POST", "/api/voice/turn", silent_wav(1), kind="audio/wav")[0] == 409
    services.settings.update({"voice_smart_turn": True, "voice_turn_model": ready["voice_turn_model"]})
    status, data, _ = call(server, "POST", "/api/voice/turn", silent_wav(1), kind="audio/wav")
    assert status == 200 and json.loads(data) == {"done": True, "chance": 0.95}
    # A missing model must not stop listening: the window is told and waits the usual pause.
    services.settings.update({"voice_turn_model": ""})
    services.stt = SimpleNamespace(ensure_started=lambda settings: None, transcribe=lambda *a, **k: {}, status=lambda: {"state": "ready"}, stop=lambda: None)
    status, data, _ = call(server, "POST", "/api/voice/warm", b"{}")
    assert status == 200 and "Pick the Smart Turn model" in json.loads(data)["turn_error"]
