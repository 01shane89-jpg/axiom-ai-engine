from __future__ import annotations

import os

import pytest

from axiom_ai_engine.config import DEFAULT_SETTINGS
from axiom_ai_engine.engine import EngineManager, build_args
from axiom_ai_engine.hardware import suggest
from axiom_ai_engine.models import ModelError, ModelLibrary


def make_gguf(path, size=1024):
    path.write_bytes(b"GGUF" + b"\x00" * size)
    return path


def test_library_checks_magic_and_hash(home, tmp_path):
    library = ModelLibrary(home)
    with pytest.raises(ModelError):
        library.add(str(tmp_path / "missing.gguf"), background=False)
    fake = tmp_path / "fake.gguf"
    fake.write_bytes(b"NOPE" * 10)
    with pytest.raises(ModelError):
        library.add(str(fake), background=False)
    entry = library.add(str(make_gguf(tmp_path / "real.gguf")), background=False)
    ready = library.verify_for_load(entry.id)
    assert ready.status == "ready" and len(ready.sha256) == 64


def test_changed_model_file_is_refused(home, tmp_path):
    library = ModelLibrary(home)
    model = make_gguf(tmp_path / "m.gguf")
    entry = library.add(str(model), background=False)
    model.write_bytes(b"GGUF" + b"\x01" * 4096)
    with pytest.raises(ModelError):
        library.verify_for_load(entry.id)


def test_engine_args_bind_loopback_only():
    args = build_args("llama-server", "m.gguf", 5555, {**DEFAULT_SETTINGS, "parallel_agents": 2, "threads": 8})
    assert args[args.index("--host") + 1] == "127.0.0.1"
    assert args[args.index("--ctx-size") + 1] == str(DEFAULT_SETTINGS["context_size"] * 2)
    assert "--jinja" in args and args[args.index("--threads") + 1] == "8"


def test_engine_refuses_wrong_program_and_missing_model(home, tmp_path):
    engine = EngineManager(home, ModelLibrary(home))
    status = engine.start({**DEFAULT_SETTINGS, "engine_path": ""})
    assert status["state"] == "failed"
    other = tmp_path / "notepad.exe"
    other.write_bytes(b"x")
    assert engine.start({**DEFAULT_SETTINGS, "engine_path": str(other)})["state"] == "failed"
    server = tmp_path / ("llama-server.exe" if os.name == "nt" else "llama-server")
    server.write_bytes(b"x")
    status = engine.start({**DEFAULT_SETTINGS, "engine_path": str(server), "active_model_id": ""})
    assert status["state"] == "failed" and "model" in status["error"].lower()


def test_suggestions_by_hardware():
    assert suggest(24, 32)["name"].startswith("Qwen3 Coder 30B")
    assert "split" in suggest(8, 64)["name"] and suggest(8, 64)["cpu_moe_layers"] == 48
    assert suggest(16, 16)["name"].startswith("gpt-oss-20b")
    assert suggest(8, 16)["name"].startswith("Qwen3 8B")
    assert suggest(0, 8)["name"].startswith("Qwen3 4B")


def test_external_server_model_can_be_chosen(home, monkeypatch):
    from axiom_ai_engine import engine as engine_module
    from axiom_ai_engine.engine import EngineManager, external_model_ids
    from axiom_ai_engine.models import ModelLibrary

    payload = {"data": [{"id": "text-embedding-nomic"}, {"id": "qwen3.5-9b"}, {"id": "qwen3.8-27b"}]}
    assert external_model_ids(payload) == ["qwen3.5-9b", "qwen3.8-27b"]
    monkeypatch.setattr(engine_module, "_get", lambda url, timeout=3: (200, payload))
    settings = {**DEFAULT_SETTINGS, "engine_mode": "external"}
    manager = EngineManager(home, ModelLibrary(home))
    assert manager.start(settings)["model"] == "qwen3.5-9b"
    manager.stop()
    assert manager.start({**settings, "external_model": "qwen3.8-27b"})["model"] == "qwen3.8-27b"
    manager.stop()
    status = manager.start({**settings, "external_model": "missing"})
    assert status["state"] == "failed" and "qwen3.8-27b" in status["error"]
