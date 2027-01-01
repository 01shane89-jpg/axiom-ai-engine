import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest

from axiom_ai_engine import hardware, team_setup
from axiom_ai_engine.config import DEFAULT_SETTINGS, SettingsStore
from axiom_ai_engine.team_setup import ENGINE, HEARING, MARKER, MODEL_4B, MODEL_9B, Download, SetupError, check_not_set_up_by_hand, choose_asset, fetch, install_program, pick_model, write_settings


def quiet(_text):
    pass


def item(data: bytes, name: str = "thing.bin") -> Download:
    return Download("https://example.test/thing.bin", name, len(data), hashlib.sha256(data).hexdigest())


class Answer(io.BytesIO):
    def __init__(self, data: bytes, status: int = 200) -> None:
        super().__init__(data)
        self.status = status


@pytest.mark.parametrize("vram, ram, model", [(8.0, 16, MODEL_9B), (10.7, 16, MODEL_9B), (5.3, 8, MODEL_4B), (0, 16, MODEL_4B), (0, 6.9, MODEL_4B)])
def test_the_model_fits_the_computer(vram, ram, model):
    assert pick_model({"vram_gb": vram, "ram_gb": ram}) is model


def test_too_little_memory_is_refused():
    with pytest.raises(SetupError, match="At least 8 GB"):
        pick_model({"vram_gb": 0, "ram_gb": 4})


def test_a_mac_shares_its_memory_with_the_graphics(monkeypatch):
    monkeypatch.setattr(hardware.sys, "platform", "darwin")
    monkeypatch.setattr(hardware.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(hardware, "_run", lambda *_a, **_k: "Apple M3\n")
    assert hardware._apple_gpu(16.0) == [{"name": "Apple M3", "vram_gb": 10.7, "source": "shared memory"}]
    monkeypatch.setattr(hardware.platform, "machine", lambda: "x86_64")
    assert hardware._apple_gpu(16.0) == []


def test_a_broken_off_download_goes_on_where_it_stopped(tmp_path, monkeypatch):
    data, asked = b"0123456789" * 100, []

    def open_(url, headers=None, timeout=0):
        asked.append((headers or {}).get("Range"))
        return Answer(data[:400]) if len(asked) == 1 else Answer(data[400:], 206)

    monkeypatch.setattr(team_setup, "_open", open_)
    assert fetch(item(data), tmp_path, say=quiet, wait=0).read_bytes() == data
    assert asked == [None, "bytes=400-"]
    fetch(item(data), tmp_path, say=quiet)
    assert len(asked) == 2  # already here and right: not downloaded again


def test_a_server_that_starts_over_does_not_double_the_file(tmp_path, monkeypatch):
    data = b"abcdef" * 50
    (tmp_path / "thing.bin.part").write_bytes(data[:60])
    monkeypatch.setattr(team_setup, "_open", lambda *_a, **_k: Answer(data, 200))
    assert fetch(item(data), tmp_path, say=quiet).read_bytes() == data


def test_a_file_that_is_not_the_published_one_is_thrown_away(tmp_path, monkeypatch):
    monkeypatch.setattr(team_setup, "_open", lambda *_a, **_k: Answer(b"evil" * 10))
    with pytest.raises(SetupError, match="fingerprint"):
        fetch(item(b"good" * 10), tmp_path, say=quiet)
    assert list(tmp_path.iterdir()) == []


def test_a_release_file_needs_a_published_fingerprint():
    asset = {"name": "llama-b1-bin-win-vulkan-x64.zip", "size": 5, "browser_download_url": "https://github.com/x", "digest": "sha256:" + "a" * 64}
    others = [{**asset, "name": "llama-b1-bin-win-vulkan-arm64.zip"}, {**asset, "name": "cudart-llama-bin-win-cuda-x64.zip"}]
    assert choose_asset([*others, asset], ENGINE, "windows").sha256 == "a" * 64
    with pytest.raises(SetupError, match="no published fingerprint"):
        choose_asset([{**asset, "digest": None}], ENGINE, "windows")
    with pytest.raises(SetupError, match="no single file"):
        choose_asset(others, ENGINE, "windows")


def test_a_program_is_unpacked_and_an_old_version_goes(tmp_path, monkeypatch):
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as bundle:
        bundle.writestr("Release/whisper-server.exe", b"MZ")
    data = packed.getvalue()
    (tmp_path / "whisper-server-v0").mkdir()
    monkeypatch.setattr(team_setup, "release_file", lambda *_a: item(data, "whisper-bin-x64.zip"))
    monkeypatch.setattr(team_setup, "_open", lambda *_a, **_k: Answer(data))
    program = install_program(HEARING, "windows", tmp_path, say=quiet)
    assert program.read_bytes() == b"MZ"
    assert [path.name for path in tmp_path.iterdir()] == [f"whisper-server-{HEARING.tag}"]


def parts(folder: Path, names=("model", "engine", "kokoro_model", "kokoro_voices")) -> dict[str, Path]:
    folder.mkdir()
    made = {name: folder / (f"{name}.gguf" if name == "model" else name) for name in names}
    for path in made.values():
        path.write_bytes(b"GGUF" + path.name.encode())
    return made


def test_a_first_setup_switches_nothing_risky_on(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    assert check_not_set_up_by_hand(home) is False
    settings = write_settings(home, parts(tmp_path / "parts"), update=False)
    assert settings["active_model_id"] and settings["voice_tts"] == "kokoro"
    changed = {key for key, value in settings.items() if value != DEFAULT_SETTINGS[key]}
    assert changed == {"engine_path", "active_model_id", "voice_kokoro_model", "voice_kokoro_voices", "voice_tts", "voice_kokoro_voice", "voice_language"}
    for key in ("whole_computer", "network_scan", "wireshark", "other_computer", "web_lookup", "osap_map", "photo_places", "owner_model_on", "avatar_face", "self_check", "learn_lessons"):
        assert settings[key] is False
    assert settings["memory_vault"] == settings["remote_model_url"] == ""


def test_an_update_keeps_what_the_person_chose(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    first = parts(tmp_path / "one")
    write_settings(home, first, update=False)
    SettingsStore(home).update({"voice_kokoro_voice": "bf_emma", "context_size": 8192, "voice_kokoro_model": "C:\\mine.onnx"})
    second = parts(tmp_path / "two")
    assert check_not_set_up_by_hand(home) is True
    settings = write_settings(home, second, update=True)
    assert (settings["voice_kokoro_voice"], settings["context_size"], settings["voice_kokoro_model"]) == ("bf_emma", 8192, "C:\\mine.onnx")
    assert settings["engine_path"] == str(second["engine"])  # what the setup put there itself moves along


def test_a_computer_set_up_by_hand_is_left_alone(tmp_path):
    (tmp_path / "settings.json").write_text("{}", encoding="utf-8")
    with pytest.raises(SetupError, match="Nothing was changed"):
        check_not_set_up_by_hand(tmp_path)
    (tmp_path / MARKER).write_text(json.dumps({"set": {}}), encoding="utf-8")
    assert check_not_set_up_by_hand(tmp_path) is True


def test_the_installers_hold_nothing_private():
    root = Path(__file__).parents[1]
    text = "".join(path.read_text(encoding="utf-8") for path in [*(root / "team").iterdir(), Path(team_setup.__file__)]).lower()
    for word in ("c:\\users\\", "c:\\axiom", "onedrive", "model_key", "192.168.", "@axiom"):
        assert word not in text
    (root / "team" / "install-windows.ps1").read_bytes().decode("ascii")  # Windows PowerShell reads a file without a mark as ANSI
