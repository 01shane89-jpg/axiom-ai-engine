"""Two computers, one vault: personal settings follow; machine settings never do."""
import json
from itertools import count

from axiom_ai_engine.config import SettingsStore
from axiom_ai_engine.prefsync import FILE_NAME, SHARED_KEYS, PrefSync

_tick = count()


def clock():
    return f"2026-12-22T05:{next(_tick):02d}:00+00:00"


def computer(tmp_path, name, vault, **extra):
    home = tmp_path / name
    home.mkdir()
    store = SettingsStore(home)
    store.update({"memory_vault": str(vault), "voice_kokoro_model": "k.onnx", "voice_kokoro_voices": "v.bin", **extra})
    events = []
    sync = PrefSync(home, store, lambda event, **f: events.append((event, f)), machine=name, clock=clock)
    return store, sync, events


def change(store, sync, **changes):
    before = store.load()
    after = store.update(changes)
    sync.publish(before, after)


def setup(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    rog = computer(tmp_path, "ROG", vault, remote_model_url="http://192.168.1.50:8080", gpu_layers=20)
    nitro = computer(tmp_path, "NITRO", vault)
    return vault, rog, nitro


def test_a_change_on_one_reaches_the_other(tmp_path):
    vault, (rs, rsync, _), (ns, nsync, nevents) = setup(tmp_path)
    rsync.pull()  # first computer starts the shared file
    nsync.pull()
    change(rs, rsync, voice_kokoro_voice="af_sky", voice_tts="kokoro", voice_speed=1.1)
    taken = nsync.pull()
    assert taken == {"voice_kokoro_voice": "af_sky", "voice_tts": "kokoro", "voice_speed": 1.1}
    assert ns.load()["voice_kokoro_voice"] == "af_sky"
    assert nevents[-1][0] == "preferences_synced" and nevents[-1][1]["source"] == "ROG"
    assert nsync.pull() == {}  # nothing new the second time


def test_machine_settings_never_travel(tmp_path):
    vault, (rs, rsync, _), (ns, nsync, _) = setup(tmp_path)
    rsync.pull()
    text = (vault / FILE_NAME).read_text(encoding="utf-8")
    for secret in ("remote_model_url", "192.168", "gpu_layers", "memory_vault", "model_key", "k.onnx", "avatar_face"):
        assert secret not in text
    assert set(json.loads(text)["values"]) <= set(SHARED_KEYS)
    nsync.pull()
    assert ns.load()["remote_model_url"] == "" and ns.load()["gpu_layers"] == -1


def test_newest_change_wins_per_setting(tmp_path):
    vault, (rs, rsync, _), (ns, nsync, _) = setup(tmp_path)
    rsync.pull(); nsync.pull()
    change(rs, rsync, voice_kokoro_voice="af_sky")
    change(ns, nsync, assistant_name="Samantha")  # NITRO hasn't pulled the voice yet
    nsync.pull(); rsync.pull()
    for store in (rs, ns):
        assert store.load()["voice_kokoro_voice"] == "af_sky"
        assert store.load()["assistant_name"] == "Samantha"


def test_a_voice_not_set_up_here_is_left_alone(tmp_path):
    vault, (rs, rsync, _), (ns, nsync, _) = setup(tmp_path)
    rsync.pull(); nsync.pull()
    change(rs, rsync, voice_tts="piper", voice_piper_model="id.onnx")
    nsync.pull()
    assert ns.load()["voice_tts"] != "piper"
    assert nsync._state()["last"]["skipped"] == ["voice_tts"]


def test_off_or_no_vault_does_nothing(tmp_path):
    vault, (rs, rsync, _), _ = setup(tmp_path)
    rs.update({"share_preferences": False})
    rsync.pull()
    assert not (vault / FILE_NAME).exists()
    assert rsync.status()["why_not"] == "off"
    rs.update({"share_preferences": True, "memory_vault": ""})
    assert "vault" in rsync.status()["why_not"]


def test_a_damaged_shared_file_is_ignored(tmp_path):
    vault, (rs, rsync, _), (ns, nsync, _) = setup(tmp_path)
    (vault / FILE_NAME).parent.mkdir(parents=True, exist_ok=True)
    (vault / FILE_NAME).write_text("{not json", encoding="utf-8")
    assert nsync.pull() == {}
    assert ns.load()["voice_kokoro_voice"] == "af_heart"
