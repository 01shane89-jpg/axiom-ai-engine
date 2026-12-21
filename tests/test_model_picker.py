"""The engine runs local GGUF files with its own llama.cpp runner, no LM Studio needed."""

from __future__ import annotations

import os
import sys
import time

import pytest

from axiom_ai_engine import server as server_module
from axiom_ai_engine.models import find_llama_server
from axiom_ai_engine.server import ApiError, Services

FAKE_SERVER = '''import sys, http.server
port = int(sys.argv[sys.argv.index("--port") + 1])
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b'{"status":"ok","data":[]}')
    def log_message(self, *a): pass
http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
'''


def fake_llama(folder):
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "fake_llama.py"
    script.write_text(FAKE_SERVER)
    exe = folder / "llama-server"
    exe.write_text(f"#!/bin/sh\nexec {sys.executable} {script} \"$@\"\n")
    exe.chmod(0o755)
    return exe


def make_gguf(path, size=2048):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"GGUF" + b"\x00" * size)
    return path


def wait_switch(services, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if services.switching.get("state") != "working":
            return services.switching
        time.sleep(0.1)
    raise AssertionError("switch never finished")


@pytest.fixture
def lmstudio(tmp_path, monkeypatch):
    folder = tmp_path / "lmstudio-models"
    monkeypatch.setattr(server_module, "default_search_folders", lambda: [folder])
    return folder


def test_finds_llama_server_in_engine_folder(tmp_path):
    exe = fake_llama(tmp_path / "llama" / "build" / "bin")
    assert find_llama_server([tmp_path / "llama"]) == str(exe)
    assert find_llama_server([tmp_path / "nothing"]) in ("", find_llama_server([]))


def test_choices_list_files_found_on_disk_without_lm_studio_running(tmp_path, lmstudio):
    make_gguf(lmstudio / "qwen" / "Qwen3.5-9B-Q4_K_M.gguf")
    make_gguf(lmstudio / "qwen" / "mmproj-Qwen.gguf")  # vision helper, not a chat model
    services = Services(tmp_path / "home")
    try:
        names = [item["name"] for item in services.model_choices()["models"]]
        assert names == ["Qwen3.5-9B-Q4_K_M"]
    finally:
        services.jobs.stop()


@pytest.mark.skipif(os.name == "nt", reason="fake runner is a shell script")
def test_picking_a_found_file_checks_it_and_starts_the_own_runner(tmp_path, lmstudio):
    model = make_gguf(lmstudio / "Qwen3.5-9B-Q4_K_M.gguf")
    home = tmp_path / "home"
    fake_llama(home / "llama")
    services = Services(home)
    try:
        services.settings.update({"engine_mode": "external"})
        services.use_model(path=str(model))
        result = wait_switch(services)
        assert result["state"] == "done", result
        settings = services.settings.load()
        assert settings["engine_mode"] == "managed"
        assert settings["engine_path"].endswith("llama-server")
        assert services.engine.status()["state"] == "ready"
        assert services.engine.status()["model"] == "Qwen3.5-9B-Q4_K_M"
        entry = services.library.get(settings["active_model_id"])
        assert entry.status == "ready" and len(entry.sha256) == 64
        choices = services.model_choices()["models"]
        assert [c["active"] for c in choices] == [True]
    finally:
        services.engine.stop()
        services.jobs.stop()


def test_switch_reports_a_clear_error_without_llama_server(tmp_path, lmstudio, monkeypatch):
    monkeypatch.setattr(server_module, "find_llama_server", lambda extra=None: "")
    model = make_gguf(lmstudio / "m.gguf")
    services = Services(tmp_path / "home")
    try:
        services.use_model(path=str(model))
        result = wait_switch(services)
        assert result["state"] == "failed"
        assert "llama-server" in result["error"]
    finally:
        services.jobs.stop()


def test_switch_refuses_while_a_job_holds_the_card(tmp_path, lmstudio, monkeypatch):
    services = Services(tmp_path / "home")
    try:
        monkeypatch.setattr(services.engine, "status", lambda: {"state": "paused", "error": "", "model": "", "mode": "managed", "url": ""})
        with pytest.raises(ApiError) as caught:
            services.use_model(path=str(make_gguf(lmstudio / "m.gguf")))
        assert caught.value.status == 409
        with pytest.raises(ApiError):
            services.use_model()
    finally:
        services.jobs.stop()


def test_gguf_block_count_is_read_from_header(tmp_path):
    import struct

    def s(text):
        data = text.encode()
        return struct.pack("<Q", len(data)) + data

    header = b"GGUF" + struct.pack("<IQQ", 3, 0, 3)
    header += s("general.architecture") + struct.pack("<I", 8) + s("qwen3")
    header += s("tokenizer.ggml.scores") + struct.pack("<IIQ", 9, 6, 3) + struct.pack("<3f", 0, 1, 2)
    header += s("qwen3.block_count") + struct.pack("<II", 4, 64)
    path = tmp_path / "m.gguf"
    path.write_bytes(header)
    from axiom_ai_engine.models import gguf_block_count
    assert gguf_block_count(path) == 64
    path.write_bytes(b"GGUF" + b"\x00" * 10)
    assert gguf_block_count(path) == 0


def test_auto_gpu_split():
    from axiom_ai_engine.config import DEFAULT_SETTINGS
    from axiom_ai_engine.engine import build_args, estimate_gpu_layers

    gb = 1024**3
    assert estimate_gpu_layers(int(5.2 * gb), 32, 7.9) == 999  # 9B fits whole
    split = estimate_gpu_layers(int(15.7 * gb), 64, 7.9)  # 27B on an 8 GB card
    assert 15 <= split <= 30
    assert estimate_gpu_layers(int(15.7 * gb), 64, 0) == 0
    settings = {**DEFAULT_SETTINGS}
    assert settings["gpu_layers"] == -1
    assert build_args("llama-server", "m.gguf", 1, settings)[-2:] == ["--fit", "on"]
    assert build_args("llama-server", "m.gguf", 1, settings, auto_layers=22)[-2:] == ["--n-gpu-layers", "22"]
    assert build_args("llama-server", "m.gguf", 1, {**settings, "gpu_layers": 99}, auto_layers=22)[-2:] == ["--n-gpu-layers", "99"]


@pytest.mark.skipif(os.name == "nt", reason="fake runner is a shell script")
def test_picking_the_same_file_again_reuses_the_checked_entry(tmp_path, lmstudio):
    model = make_gguf(lmstudio / "Qwen3.5-9B-Q4_K_M.gguf")
    home = tmp_path / "home"
    fake_llama(home / "llama")
    services = Services(home)
    try:
        services.use_model(path=str(model))
        assert wait_switch(services)["state"] == "done"
        first = services.settings.load()["active_model_id"]
        services.use_model(path=str(model))
        assert wait_switch(services)["state"] == "done"
        assert services.settings.load()["active_model_id"] == first
        assert len(services.library.list()) == 1
    finally:
        services.engine.stop()
        services.jobs.stop()
