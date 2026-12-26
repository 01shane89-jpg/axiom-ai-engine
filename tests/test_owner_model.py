"""The owner's own model (settings owner_model_*): only the owner's own ordinary chats on
this computer use it; kids' safe mode, private chats and the phone page keep the usual one."""
from __future__ import annotations

import pytest

from axiom_ai_engine.config import SettingsError, validate_settings
from axiom_ai_engine.server import AppServer, Services
from conftest import ScriptedClient
from test_remote_model import NITRO, wait_final

OWNER = "http://127.0.0.1:47001"
HERE = "http://127.0.0.1:47000"


@pytest.fixture
def setup(home, monkeypatch):
    used = []

    class Client(ScriptedClient):
        def __init__(self, url):
            super().__init__([])
            self.url = url

        def chat(self, messages, tools=None, on_text=None, must_call=False, no_calls=False):
            used.append(self.url)
            return super().chat(messages, tools, on_text, must_call, no_calls)

    services = Services(home, client_factory=lambda url, model, settings: Client(url))
    server = AppServer(services)
    server.start()
    state = {"owner": "stopped", "started": []}
    monkeypatch.setattr(services.remote, "up", lambda: True)
    services.remote.url = NITRO
    monkeypatch.setattr(services.engine, "start", lambda settings, **kw: None)
    monkeypatch.setattr(services.engine, "status", lambda: {"state": "stopped", "error": ""})

    def start(settings, **kw):
        state["started"].append(settings["active_model_id"])
        state["owner"] = state.get("loads", "ready")
    monkeypatch.setattr(services.owner_engine, "start", start)
    monkeypatch.setattr(services.owner_engine, "stop", lambda: state.update(owner="stopped"))
    monkeypatch.setattr(services.owner_engine, "status", lambda: {"state": state["owner"], "error": "too big" if state["owner"] == "failed" else ""})
    monkeypatch.setattr(type(services.owner_engine), "base_url", property(lambda self: OWNER if self is services.owner_engine else HERE))
    yield services, server, used, state
    server.stop()
    services.remote.stop()


def _chat(services, server, used, **create):
    chat = services.conversations.create(**create)["id"]
    used.clear()
    run = services.start_chat(chat, "hello")
    wait_final(server, run.id)
    return set(used)


def test_off_means_the_usual_model(setup):
    services, server, used, state = setup
    assert _chat(services, server, used) == {NITRO}
    assert state["started"] == []


def test_on_only_the_owners_ordinary_chats_use_it(setup):
    services, server, used, state = setup
    services.settings.update({"owner_model_id": "m-owner", "owner_model_on": True})
    assert _chat(services, server, used) == {OWNER}
    assert state["started"] == ["m-owner"]
    # Kids' safe mode keeps the usual model, which also does its second check.
    assert _chat(services, server, used, safe=True) == {NITRO}
    # Switched off: back to the usual model at once, and the owner's model is put away.
    services.settings.update({"owner_model_on": False})
    assert _chat(services, server, used) == {NITRO}
    assert state["owner"] == "stopped"


def test_the_phone_page_and_a_failed_load_keep_the_usual_model(setup, monkeypatch):
    services, server, used, state = setup
    services.settings.update({"owner_model_id": "m-owner", "owner_model_on": True})
    chat = services.conversations.create()["id"]
    used.clear()
    wait_final(server, services.start_chat(chat, "hi", away=True).id)
    assert set(used) == {NITRO} and state["started"] == []
    state["loads"] = "failed"
    assert _chat(services, server, used) == {NITRO}
    assert any(entry["event"] == "owner_model_unavailable" for entry in services.audit.tail())


def test_not_while_this_computers_card_is_in_use(setup, monkeypatch):
    services, server, used, state = setup
    services.settings.update({"owner_model_id": "m-owner", "owner_model_on": True})
    monkeypatch.setattr(services.remote, "up", lambda: False)
    monkeypatch.setattr(services.engine, "status", lambda: {"state": "ready", "error": ""})
    assert _chat(services, server, used) == {HERE}
    assert state["started"] == []


def test_settings_check_the_owner_model_fields(home):
    from axiom_ai_engine.config import DEFAULT_SETTINGS
    base = dict(DEFAULT_SETTINGS)
    assert validate_settings({**base, "owner_model_on": True, "owner_model_id": "abc"})["owner_model_on"] is True
    with pytest.raises(SettingsError):
        validate_settings({**base, "owner_model_on": "yes"})
