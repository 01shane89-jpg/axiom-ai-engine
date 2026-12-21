"""Conversation mode needs the chat model: the app loads it at start (setting) and the
page starts it on demand instead of failing silently."""

from __future__ import annotations

from pathlib import Path

from axiom_ai_engine.app import autostart_engine
from axiom_ai_engine.config import validate_settings

UI = Path(__file__).resolve().parents[1] / "src" / "axiom_ai_engine" / "ui"


class FakeSettings:
    def __init__(self, values):
        self.values = values

    def load(self):
        return self.values


class FakeEngine:
    def __init__(self):
        self.started = []

    def start(self, settings):
        self.started.append(settings)
        return {"state": "starting"}


class FakeServices:
    def __init__(self, values):
        self.settings = FakeSettings(validate_settings(values))
        self.engine = FakeEngine()


def test_autostart_loads_the_model_when_one_is_set_up():
    services = FakeServices({"engine_path": "C:/llama/llama-server.exe", "active_model_id": "m1"})
    assert autostart_engine(services) is True
    assert len(services.engine.started) == 1


def test_autostart_skips_a_fresh_install_and_respects_the_switch():
    fresh = FakeServices({})
    assert autostart_engine(fresh) is False and fresh.engine.started == []
    off = FakeServices({"engine_path": "C:/llama/llama-server.exe", "active_model_id": "m1", "engine_autostart": False})
    assert autostart_engine(off) is False and off.engine.started == []


def test_conversation_mode_starts_the_model_and_speaks_problems():
    script = (UI / "app.js").read_text(encoding="utf-8")
    start = script[script.index("async function startConversation"):script.index("function stopConversation")]
    assert "ensureEngine()" in start
    heard = script[script.index("async function heardInConversation"):script.index("function convoProblem")]
    assert "ensureEngine()" in heard and "convoProblem(" in heard
    assert "alertInline(error.message);\n    resumeListening();" not in heard  # no silent hint-only failure
    assert 'id="convo-alert"' in (UI / "index.html").read_text(encoding="utf-8")
