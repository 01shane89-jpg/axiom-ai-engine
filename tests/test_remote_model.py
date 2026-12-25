"""Chat with a model on another of the person's own computers: off by default, one
private address, the key never shown or logged, quick fallback when it is away."""

from __future__ import annotations

import http.server
import json
import threading
import time

import pytest

from axiom_ai_engine import remote as remote_module
from axiom_ai_engine.config import SettingsError, validate_settings
from axiom_ai_engine.llm import ChatClient, LLMError
from axiom_ai_engine.remote import FallbackClient, ModelKey, RemoteModel, is_remote_model_url
from axiom_ai_engine.server import Services
from conftest import ScriptedClient, answer
from test_server import request
from axiom_ai_engine.server import AppServer

NITRO = "http://192.168.1.50:8080"
SECRET = "k3y-never-shown-0123456789"


@pytest.mark.parametrize("url, ok", [
    (NITRO, True), ("http://100.101.1.2:8080", True), ("http://10.0.0.5:80", True), ("http://172.16.1.1:9", True),
    ("http://8.8.8.8:80", False), ("http://nitro:8080", False), ("https://192.168.1.50:8080", False),
    ("http://192.168.1.50", False), ("http://127.0.0.1:80", False), ("http://u:p@192.168.0.2:8", False),
    ("http://192.168.1.50:8080/v1", False), ("http://169.254.1.1:80", False), ("http://172.32.0.1:80", False),
    ("http://192.0.2.1:80", False), ("http://[fd00::1]:80", False),
])
def test_only_a_numeric_private_address_with_a_port(url, ok):
    assert is_remote_model_url(url) is ok


def test_off_by_default_and_internet_addresses_are_refused():
    assert validate_settings({})["remote_model_url"] == ""
    assert validate_settings({"remote_model_url": NITRO + "/"})["remote_model_url"] == NITRO
    with pytest.raises(SettingsError):
        validate_settings({"remote_model_url": "http://example.com:8080"})
    with pytest.raises(SettingsError):
        validate_settings({"remote_model_url": "http://8.8.8.8:8080"})


def test_chat_client_needs_remote_on_purpose():
    with pytest.raises(LLMError):
        ChatClient(NITRO)  # a private address is not allowed by accident
    assert ChatClient(NITRO, remote=True).remote
    with pytest.raises(LLMError):
        ChatClient("http://8.8.8.8:8080", remote=True)


def test_an_away_computer_fails_in_seconds(monkeypatch):
    monkeypatch.setattr(remote_module, "reachable", lambda url, seconds=1.5: False)
    started = time.monotonic()
    with pytest.raises(LLMError, match="isn't reachable"):
        ChatClient(NITRO, remote=True, timeout=600).chat([{"role": "user", "content": "hi"}])
    assert time.monotonic() - started < 1


class _Server(http.server.BaseHTTPRequestHandler):
    seen: list[str] = []

    def log_message(self, *args):
        pass

    def _send(self, code, payload):
        data = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.seen.append(self.headers.get("Authorization") or "")
        self._send(200, {"data": [{"id": "qwen3.5-9b"}]})

    def do_POST(self):
        self.seen.append(self.headers.get("Authorization") or "")
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.headers.get("Authorization") != f"Bearer {SECRET}":
            self._send(401, {"error": "bad key"})
            return
        self._send(200, {"choices": [{"message": {"content": "hello"}, "finish_reason": "stop"}]})


@pytest.fixture
def keyed_server():
    _Server.seen = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_key_is_sent_as_bearer_for_a_shared_local_server(keyed_server):
    # The other laptop's own app shares the same llama-server over loopback, with the key.
    assert ChatClient(keyed_server, api_key=SECRET).chat([{"role": "user", "content": "hi"}])["content"] == "hello"
    with pytest.raises(LLMError, match="401"):
        ChatClient(keyed_server).chat([{"role": "user", "content": "hi"}])


def test_engine_external_mode_sends_the_key(home, keyed_server):
    from axiom_ai_engine.engine import EngineManager
    from axiom_ai_engine.models import ModelLibrary

    manager = EngineManager(home, ModelLibrary(home))
    manager.key = lambda: SECRET
    status = manager.start(validate_settings({"engine_mode": "external", "external_url": keyed_server}))
    assert status["state"] == "ready"
    assert _Server.seen[-1] == f"Bearer {SECRET}"


def test_model_key_file(home):
    key = ModelKey(home)
    assert not key.is_set()
    key.set(SECRET)
    assert key.get() == SECRET and (home / "model_key").is_file()
    with pytest.raises(ValueError):
        key.set("has space")
    key.set("")
    assert not key.is_set()


def test_watcher_up_down_and_refused_key(home, monkeypatch):
    settings = {"remote_model_url": NITRO, "remote_model_name": ""}
    answers = {"code": 200}
    seen = []

    def fake_get(url, timeout=3, headers=None):
        seen.append(headers)
        return answers["code"], {"data": [{"id": "qwen3.5-9b"}]}

    key = ModelKey(home)
    key.set(SECRET)
    watcher = RemoteModel(lambda: settings, key, get=fake_get)
    monkeypatch.setattr(remote_module, "reachable", lambda url, seconds=1.5: True)
    assert watcher.check() == "up" and watcher.model == "qwen3.5-9b"
    assert seen[-1] == {"Authorization": f"Bearer {SECRET}"}
    assert SECRET not in json.dumps(watcher.status())
    answers["code"] = 401
    assert watcher.check() == "down" and "key" in watcher.error
    answers["code"] = 200
    settings["remote_model_name"] = "other-model"
    assert watcher.check() == "down"
    settings["remote_model_name"] = ""
    monkeypatch.setattr(remote_module, "reachable", lambda url, seconds=1.5: False)
    assert watcher.check() == "down" and not watcher.up()
    settings["remote_model_url"] = ""
    assert watcher.check() == "off"


class _Broken:
    model = "remote"

    def __init__(self, stream_first=False):
        self.stream_first = stream_first

    def chat(self, messages, tools=None, on_text=None, **options):
        if self.stream_first and on_text:
            on_text("Hel")
        raise LLMError("connection reset")


def test_fallback_answers_here_when_the_other_computer_drops():
    downs = []
    local = ScriptedClient([answer("from this computer")])
    client = FallbackClient(_Broken(), lambda: local, downs.append)
    assert client.chat([{"role": "user", "content": "hi"}])["content"] == "from this computer"
    assert downs and client.used == "local"
    # Words already shown: no second answer stitched on, the error goes to the person.
    with pytest.raises(LLMError):
        FallbackClient(_Broken(stream_first=True), lambda: ScriptedClient([answer("x")]), downs.append).chat([{"role": "user", "content": "hi"}], on_text=lambda text: None)
    # This computer's model is not running either: the error goes to the person.
    with pytest.raises(LLMError):
        FallbackClient(_Broken(), lambda: None, downs.append).chat([{"role": "user", "content": "hi"}])


def test_private_text_never_reaches_the_other_computer():
    from axiom_ai_engine.safety import KEEP_HERE

    class Other(ScriptedClient):
        def prime(self, messages, tools=None): self.calls.append(messages)

    other, here = Other([answer("there")]), ScriptedClient([answer("here")])
    private = [{"role": "system", "content": ""}, {"role": "tool", "content": f"{KEEP_HERE} page"}]
    client = FallbackClient(other, lambda: here, lambda why: None)
    client.prime(private)
    assert client.chat(private)["content"] == "here" and not other.calls
    with pytest.raises(LLMError, match="stays on this computer"):
        FallbackClient(other, lambda: None, lambda why: None).chat(private)
    assert not other.calls


@pytest.fixture
def remote_app(home):
    urls = []
    remote_client = ScriptedClient([answer("answered by the other computer")])
    local_client = ScriptedClient([answer("answered here")])

    def factory(url, model, settings):
        urls.append(url)
        return remote_client if url == NITRO else local_client

    services = Services(home, client_factory=factory)
    server = AppServer(services)
    server.start()
    yield server, services, urls
    server.stop()
    services.remote.stop()


def wait_final(server, run_id):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        data = json.loads(request(server, "GET", f"/api/runs/{run_id}/events?after=0&wait=1")[1])
        if data["done"]:
            return [event for event in data["events"] if event["type"] == "final"][-1]["text"]
    raise AssertionError("run did not finish")


def test_chat_uses_the_other_computer_when_up_even_with_this_engine_stopped(remote_app, monkeypatch):
    server, services, urls = remote_app
    assert request(server, "POST", "/api/settings", {**services.settings.load(), "remote_model_url": NITRO})[0] == 200
    status, data, _ = request(server, "POST", "/api/model-key", {"key": SECRET})
    assert status == 200 and json.loads(data) == {"model_key_set": True}
    services.remote.stop()
    services.remote.url, services.remote.model, services.remote.state = NITRO, "qwen3.5-9b", "up"
    assert services.engine.status()["state"] != "ready"
    chat = json.loads(request(server, "POST", "/api/conversations", {})[1])
    status, data, _ = request(server, "POST", f"/api/conversations/{chat['id']}/messages", {"text": "hello"})
    assert status == 200, data
    assert wait_final(server, json.loads(data)["run_id"]) == "answered by the other computer"
    assert NITRO in urls
    state = request(server, "GET", "/api/state")[1].decode()
    assert SECRET not in state and json.loads(state)["remote_model"]["state"] == "up"
    assert SECRET not in (services.home / "audit.jsonl").read_text(encoding="utf-8")
    assert SECRET not in (services.home / "settings.json").read_text(encoding="utf-8")


def test_away_computer_means_this_computer_or_a_plain_message(remote_app):
    server, services, urls = remote_app
    services.remote.stop()
    services.remote.url, services.remote.state = NITRO, "down"
    chat = json.loads(request(server, "POST", "/api/conversations", {})[1])
    status, data, _ = request(server, "POST", f"/api/conversations/{chat['id']}/messages", {"text": "hello"})
    assert status == 409  # this computer's engine is stopped too: the normal message
    services.engine.state = "ready"
    status, data, _ = request(server, "POST", f"/api/conversations/{chat['id']}/messages", {"text": "hello"})
    assert status == 200
    assert wait_final(server, json.loads(data)["run_id"]) == "answered here"
    assert NITRO not in urls


def test_model_key_route_is_owner_only_in_safe_mode(remote_app):
    server, services, urls = remote_app
    services.guard.turn_on("4821")
    services.guard.lock()
    assert request(server, "POST", "/api/model-key", {"key": SECRET})[0] == 423
    state = json.loads(request(server, "GET", "/api/state")[1])
    assert state["remote_model"]["url"] == "" and "model_key_set" not in state


def test_this_computers_model_is_unloaded_while_the_other_answers_and_reloaded_after(home):
    services = Services(home, client_factory=lambda url, model, settings: ScriptedClient([answer("x")]))
    services.remote.stop()
    calls = []
    services.engine.mode, services.engine.state = "managed", "ready"
    services.engine.stop = lambda: (calls.append("stop"), setattr(services.engine, "state", "stopped"))  # type: ignore[method-assign]

    def fake_start(settings, wait=False):
        calls.append("start")
        services.engine.state = "ready"
        return services.engine.status()

    services.engine.start = fake_start  # type: ignore[method-assign]
    services.remote.url, services.remote.model = NITRO, "qwen3.5-9b"
    services.remote._set("up", "")
    assert calls == ["stop"] and services.parked_for_remote
    services.remote._set("up", "")  # still up: nothing more happens
    assert calls == ["stop"]
    services.remote._set("down", "away")
    assert calls == ["stop", "start"] and not services.parked_for_remote
    assert services.engine.state == "ready"


def test_not_unloaded_mid_answer_or_when_switched_off(home):
    services = Services(home, client_factory=lambda url, model, settings: ScriptedClient([answer("x")]))
    services.remote.stop()
    calls = []
    services.engine.mode, services.engine.state = "managed", "ready"
    services.engine.stop = lambda: calls.append("stop")  # type: ignore[method-assign]
    from axiom_ai_engine.agents import Run

    busy = Run("c1")
    services.runs[busy.id] = busy
    services.remote._set("up", "")
    assert calls == []  # an answer is being written with this computer's model
    busy.done = True
    services.settings.update({**services.settings.load(), "remote_frees_gpu": False})
    services.remote._set("up", "")
    assert calls == []
    services.settings.update({**services.settings.load(), "remote_frees_gpu": True})
    services.remote._set("up", "")
    assert calls == ["stop"]


def test_a_drop_mid_call_waits_for_this_computer_to_reload(home):
    from axiom_ai_engine.llm import LLMError

    class Dropping:
        model = "remote"

        def chat(self, messages, tools=None, on_text=None):
            raise LLMError("reset")

    local = ScriptedClient([answer("answered here after the reload")])
    services = Services(home, client_factory=lambda url, model, settings: Dropping() if url == NITRO else local)
    services.remote.stop()
    services.engine.mode, services.engine.state = "managed", "stopped"
    services.parked_for_remote = True
    services.remote.url, services.remote.model, services.remote.state = NITRO, "m", "up"

    def fake_start(settings, wait=False):
        services.engine.state = "starting"
        threading.Timer(0.3, lambda: setattr(services.engine, "state", "ready")).start()
        return services.engine.status()

    services.engine.start = fake_start  # type: ignore[method-assign]
    services.engine.status = lambda: {"state": services.engine.state, "error": "", "mode": "managed", "model": "", "url": ""}  # type: ignore[method-assign]
    client = services.model_client(services.settings.load())
    assert client.chat([{"role": "user", "content": "hi"}])["content"] == "answered here after the reload"


def _watcher(url, home):
    return RemoteModel(lambda: {"remote_model_url": url}, ModelKey(home))


def test_link_check_says_connected_when_the_model_answers(keyed_server, home):
    result = _watcher(keyed_server, home).diagnose(cable=lambda host: None)
    assert result["connected"] and "qwen3.5-9b" in result["summary"]
    assert [step["step"] for step in result["steps"]] == ["route", "cable", "port", "model"]


def test_link_check_tells_a_stopped_server_from_an_away_computer(home, monkeypatch):
    # Today's case: the Nitro was on the cable but its model server had stopped, so the port gave no answer at all.
    watcher = _watcher(NITRO, home)
    monkeypatch.setattr(remote_module, "own_address_for", lambda host: "192.168.77.1")
    monkeypatch.setattr(remote_module, "connect", lambda host, port, seconds=1.5: ("timeout", 1500))
    there = watcher.diagnose(cable=lambda host: True)
    assert not there["connected"] and "model server has stopped" in there["summary"] and watcher.state == "down"
    away = watcher.diagnose(cable=lambda host: False)
    assert "asleep, off, or the cable is out" in away["summary"]
    monkeypatch.setattr(remote_module, "connect", lambda host, port, seconds=1.5: ("refused", 3))
    assert "not running" in watcher.diagnose(cable=lambda host: True)["summary"]
    monkeypatch.setattr(remote_module, "own_address_for", lambda host: "")
    assert "No network route" in watcher.diagnose(cable=lambda host: True)["summary"]


def test_link_check_when_nothing_is_set_up(home):
    result = RemoteModel(lambda: {}, ModelKey(home)).diagnose()
    assert not result["connected"] and "No other computer" in result["summary"]


def test_sam_can_run_the_link_check(home, keyed_server):
    services = Services(home)
    services.settings.load = lambda: {**services.settings.__class__.load(services.settings), "remote_model_url": keyed_server}
    report = services.system_report("other_computer")
    assert "summary" in report and "steps" in report
    team = services.make_team(ScriptedClient([answer("ok")]), services.settings.load(), None)
    assert team.system is not None


def test_nothing_of_a_private_chat_goes_to_the_other_computer(home, monkeypatch):
    """Every way the app has of sending a saved chat to a model: the microphone's warm-up,
    a typed message, a spoken one."""
    seen = {"there": [], "here": []}

    class Client(ScriptedClient):
        def __init__(self, where):
            super().__init__([])
            self.where = where

        def prime(self, messages, tools=None): seen[self.where].append(json.dumps(messages))

        def chat(self, messages, tools=None, on_text=None, must_call=False):
            seen[self.where].append(json.dumps(messages))
            return super().chat(messages, tools, on_text, must_call)

    services = Services(home, client_factory=lambda url, model, settings: Client("there" if url == NITRO else "here"))
    server = AppServer(services)
    server.start()
    try:
        monkeypatch.setattr(services.remote, "up", lambda: True)
        services.remote.url = NITRO
        monkeypatch.setattr(services.engine, "start", lambda settings: None)
        monkeypatch.setattr(services.engine, "status", lambda: {"state": "ready", "error": ""})
        chats = {}
        for private in (True, False):
            chats[private] = services.conversations.create()["id"]
            services.conversations.save_turn(chats[private], {"user": "hi"}, [{"role": "user", "content": "hi"}, {"role": "assistant", "content": f"page words {private}"}], private=private)
        for private, chat in chats.items():
            services.prime_chat(chat).join(10)
            for voice in (False, True):
                run = services.start_chat(chat, "and now?", voice=voice, assist=voice)
                wait_final(server, run.id)
                while "and now?" not in json.dumps(services.conversations.get(chat)["turns"][-1]) or len(services.conversations.get(chat)["turns"]) < (3 if voice else 2):
                    time.sleep(0.02)
        assert len(seen["here"]) == 3 and all("page words True" in text for text in seen["here"])
        assert len(seen["there"]) == 3 and not any("page words True" in text for text in seen["there"])
        # Flight records: one per turn of the ordinary chat, none for the private one.
        records = lambda: [entry for entry in services.audit.tail() if entry["event"] == "turn_record"]
        deadline = time.time() + 5
        while len(records()) < 2 and time.time() < deadline:
            time.sleep(0.02)
        assert [entry["conversation_id"] for entry in records()] == [chats[False], chats[False]]
        assert all(entry["outcome"] == "answered" and "page words" not in json.dumps(entry) for entry in records())
    finally:
        server.stop()
        services.remote.stop()


def test_the_watcher_learns_how_big_a_window_the_other_computer_serves(home, monkeypatch):
    props = {"default_generation_settings": {"n_ctx": 32768}}

    def fake_get(url, timeout=3, headers=None):
        return 200, props if url.endswith("/props") else {"data": [{"id": "qwen3.5-9b"}]}

    key = ModelKey(home)
    watcher = RemoteModel(lambda: {"remote_model_url": NITRO}, key, get=fake_get)
    monkeypatch.setattr(remote_module, "reachable", lambda url, seconds=1.5: True)
    assert watcher.check() == "up" and watcher.context == 32768
    props["default_generation_settings"]["n_ctx"] = "nonsense"
    assert watcher.check() == "up" and watcher.context == 0  # unknown: the setting is used


def test_after_falling_back_the_window_is_this_computers_own_again():
    remote_side = _Broken()
    remote_side.context_size = 32768
    client = FallbackClient(remote_side, lambda: ScriptedClient([answer("here")]), lambda why: None)
    assert client.context_size == 32768
    client.chat([{"role": "user", "content": "hi"}])
    assert client.used == "local" and client.context_size == 0
