"""Talking over her: what the model must hear before she stops, and the old rule when it can't work."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from importlib import resources
from types import SimpleNamespace

import numpy as np
import pytest

from axiom_ai_engine import talkover
from axiom_ai_engine.config import DEFAULT_SETTINGS
from axiom_ai_engine.voice import VoiceError
from test_server import app  # noqa: F401  (fixture)
from test_voice import call


class FakeSession:
    chance = 0.95
    width = 320
    opened = 0

    def __init__(self, path, options, providers):
        assert providers == ["CPUExecutionProvider"]
        FakeSession.opened += 1

    def get_inputs(self):
        chunk = [1, FakeSession.width]
        return [SimpleNamespace(name="user_chunk", shape=chunk), SimpleNamespace(name="agent_chunk", shape=chunk), SimpleNamespace(name="in_count", shape=[1])]

    def get_outputs(self):
        return [SimpleNamespace(name=name) for name in ("vad", "barge_in", "out_count")]

    def run(self, _outputs, feeds):
        assert feeds["user_chunk"].shape == feeds["agent_chunk"].shape == (1, 320)
        FakeSession.count = feeds["in_count"] + 1
        return [np.array([0.9]), np.array([FakeSession.chance]), FakeSession.count]


@pytest.fixture
def ready(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "onnxruntime", SimpleNamespace(SessionOptions=SimpleNamespace, InferenceSession=FakeSession))
    monkeypatch.setattr(FakeSession, "opened", 0)
    model = tmp_path / "euphon.onnx"
    model.write_bytes(b"model")
    return {**DEFAULT_SETTINGS, "voice_smart_talkover": True, "voice_talkover_model": str(model)}


def sound(seconds: float, level: float) -> bytes:
    return np.full((round(16000 * seconds), 2), round(level * 32767), dtype="<i2").tobytes()


def test_stops_only_for_a_sure_loud_lasting_interruption(ready, monkeypatch):
    detector = talkover.TalkOverDetector()
    assert detector.listen(sound(0.6, 0.2), ready, start=True)["stop"] is False  # her first moments
    assert detector.listen(sound(0.28, 0.2), ready)["stop"] is False
    assert detector.listen(sound(0.02, 0.2), ready) == {"stop": True, "chance": 0.95}
    assert detector.listen(sound(2, 0.02), ready, start=True)["stop"] is False  # quiet, like her own echo
    monkeypatch.setattr(FakeSession, "chance", 0.7)  # fairly sure is not sure enough
    assert detector.listen(sound(2, 0.2), ready, start=True)["stop"] is False
    assert FakeSession.opened == 1


def test_carries_on_between_pieces_and_starts_afresh(ready):
    detector = talkover.TalkOverDetector()
    for _ in range(4):
        detector.listen(sound(0.128, 0.0), ready)  # 6.4 frames: the rest waits for the next piece
    assert FakeSession.count == 25
    detector.listen(sound(0.02, 0.0), ready, start=True)
    assert FakeSession.count == 1


def test_says_plainly_what_is_missing(ready, monkeypatch):
    detector = talkover.TalkOverDetector()
    with pytest.raises(VoiceError, match="Pick the talk-over model"):
        detector.listen(sound(0.1, 0), {**ready, "voice_talkover_model": ""})
    with pytest.raises(VoiceError, match="two channels"):
        detector.listen(b"\0\0", ready)
    monkeypatch.setattr(FakeSession, "width", 512)
    with pytest.raises(VoiceError, match="not the Euphon"):
        talkover.TalkOverDetector().listen(sound(0.1, 0), ready)
    monkeypatch.setitem(sys.modules, "onnxruntime", None)
    with pytest.raises(VoiceError, match="onnxruntime"):
        talkover.TalkOverDetector().listen(sound(0.1, 0), ready)


def test_route_answers_only_when_switched_on(app, ready):  # noqa: F811
    server, services, _ = app
    kind = "application/octet-stream"
    assert DEFAULT_SETTINGS["voice_smart_talkover"] is False
    assert call(server, "POST", "/api/voice/talkover", sound(0.1, 0), kind=kind)[0] == 409
    services.settings.update({"voice_smart_talkover": True, "voice_talkover_model": ready["voice_talkover_model"]})
    status, data, _ = call(server, "POST", "/api/voice/talkover?start=1", sound(1, 0.2), kind=kind)
    assert status == 200 and json.loads(data)["stop"] is True
    status, data, _ = call(server, "POST", "/api/voice/talkover?start=1", sound(0.5, 0.2), kind=kind)
    assert status == 200 and json.loads(data)["stop"] is False
    assert call(server, "POST", "/api/voice/talkover", sound(5, 0), kind=kind)[0] == 413
    # A missing model must not stop listening: the window is told and goes by loudness.
    services.settings.update({"voice_talkover_model": ""})
    services.stt = SimpleNamespace(ensure_started=lambda settings: None, transcribe=lambda *a, **k: {}, status=lambda: {"state": "ready"}, stop=lambda: None)
    status, data, _ = call(server, "POST", "/api/voice/warm", b"{}")
    assert status == 200 and "Pick the talk-over model" in json.loads(data)["talkover_error"]


WINDOW_CHECK = r"""
const assert = require("node:assert/strict");
const { TalkOver, HerVoice, isHoldOn, isListening } = require(process.argv[2]);
for (const text of ["Stop.", "Wait, wait!", "Sam, hold on", "Okay stop please", "Tunggu sebentar.", "That’s enough", "Berhenti", "Wait a second. Wait a second.", "Tunggu sebentar. Tunggu sebentar."]) assert.ok(isHoldOn(text), text);
for (const text of ["", "Sam", "Yeah.", "Mm-hm", "No.", "Stop the watch at nine", "I can't wait", "Tidak"]) assert.ok(!isHoldOn(text), text);
for (const text of ["Yeah.", "Mm-hmm.", "Oh begitu.", "Yes, exactly.", "Right. Right. Right. Right. Right. Right."]) assert.ok(isListening(text), text);
for (const text of ["", "Yes, but wait", "No.", "What time is it?", "Bukan itu"]) assert.ok(!isListening(text), text);
const rate = 16000, frame = (amp) => new Float32Array(640).fill(amp);  // 40 ms
const settle = () => new Promise((resolve) => setImmediate(resolve));
async function scene({ ask = async () => ({ stop: false }), text = "", hear, sounds }) {
  const log = { starts: [], sizes: [], stops: [], heard: 0 };
  let clock = 0;
  const over = new TalkOver({ rate, now: () => clock, downsample: (parts) => Float32Array.from(parts.flatMap((part) => [...part])),
    ask: async (blob, start) => { log.starts.push(start); log.sizes.push(blob.size); return ask(log.starts.length); },
    hear: async () => { log.heard += 1; return hear ? hear() : text; },
    stop: (frames, said) => { log.stops.push([frames.length, said]); over.end(); } });
  over.begin();
  for (const [amp, count] of sounds) for (let i = 0; i < count && over.working; i++) { over.push(frame(amp), 0.003); clock += 40; await settle(); }
  await settle();
  return { ...log, over };
}
(async () => {
  let log = await scene({ sounds: [[0.003, 12]] });
  assert.deepEqual([log.starts, log.sizes[0], log.stops, log.over.working], [[true, false, false, false], 3 * 640 * 4, [], true]);
  log = await scene({ ask: async (n) => ({ stop: n === 20 }), sounds: [[0.2, 200]] });   // hands on the last 1.6 s
  assert.deepEqual(log.stops, [[40, undefined]]);
  // The model mistakes a clear "okay" for an interruption: the word decides, unless it goes on.
  log = await scene({ ask: async (n) => ({ stop: n === 8 }), text: "Okay.", sounds: [[0.003, 20], [0.2, 10], [0.003, 20]] });
  assert.deepEqual([log.heard, log.stops], [1, []]);
  log = await scene({ ask: async (n) => ({ stop: n === 8 }), text: "Not that.", sounds: [[0.003, 20], [0.2, 10], [0.003, 20]] });
  assert.equal(log.stops.length, 1);
  log = await scene({ ask: async (n) => ({ stop: n === 8 }), text: "Okay.", sounds: [[0.003, 20], [0.2, 40]] });
  assert.deepEqual([log.heard, log.stops.length], [0, 1]);
  // Speech recognition down: a real interruption still gets through.
  log = await scene({ ask: async (n) => ({ stop: n === 8 }), hear: async () => { throw new Error("no whisper"); }, sounds: [[0.003, 20], [0.2, 10], [0.003, 20]] });
  assert.equal(log.stops.length, 1);
  log = await scene({ ask: async (n) => ({ stop: n === 8 }), hear: () => new Promise(() => {}), sounds: [[0.003, 20], [0.2, 10], [0.003, 50]] });
  assert.equal(log.stops.length, 1);
  log = await scene({ text: "Wait.", sounds: [[0.003, 20], [0.2, 8], [0.003, 10]] });
  assert.deepEqual([log.heard, log.stops], [1, [[0, "Wait."]]]);
  log = await scene({ text: "Yeah.", sounds: [[0.003, 20], [0.2, 8], [0.003, 10]] });
  assert.deepEqual([log.heard, log.stops, log.over.working], [1, [], true]);
  log = await scene({ text: "Wait.", sounds: [[0.003, 2], [0.2, 6], [0.003, 10]] });     // her first moments
  assert.equal(log.heard, 0);
  log = await scene({ text: "stop", sounds: [[0.003, 20], [0.2, 80], [0.003, 10]] });    // a long sentence is not a word
  assert.equal(log.heard, 0);
  log = await scene({ ask: async () => { throw new Error("no model"); }, sounds: [[0.2, 20]] });
  assert.deepEqual([log.over.working, log.stops], [false, []]);
  log = await scene({ ask: () => new Promise(() => {}), sounds: [[0.2, 40]] });          // too slow: loudness again
  assert.equal(log.over.working, false);
  log.over.begin();
  assert.equal(log.over.working, true);

  const hers = new HerVoice(), sound = Float32Array.from({ length: 16000 }, (_, i) => i);
  const player = { paused: false, currentTime: 0.04 };
  await hers.follow({ arrayBuffer: async () => null }, player, { decodeAudioData: async () => ({ sampleRate: rate, getChannelData: () => sound }) });
  assert.equal(hers.take(640)[0], 0);
  player.currentTime = 0.07;                       // a little early: no gap and no repeat
  assert.equal(hers.take(640)[0], 640);
  player.currentTime = 0.5;                        // jumped
  assert.equal(hers.take(640)[0], 8000 - 640);
  player.paused = true;
  assert.ok(hers.take(640).every((value) => value === 0));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
def test_window_stops_her_and_falls_back(tmp_path):
    script = tmp_path / "check.js"
    script.write_text(WINDOW_CHECK, encoding="utf-8")
    vad = tmp_path / "vad.js"
    vad.write_bytes(resources.files("axiom_ai_engine").joinpath("ui", "vad.js").read_bytes())
    result = subprocess.run(["node", str(script), str(vad)], capture_output=True, text=True, timeout=60, encoding="utf-8")
    assert result.returncode == 0, result.stderr
