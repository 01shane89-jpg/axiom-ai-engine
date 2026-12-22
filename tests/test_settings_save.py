"""The Settings window saves the way people expect: Save stays in view, Enter saves, and the
other-computer button saves the address as well as the key."""
from pathlib import Path

UI = Path(__file__).resolve().parents[1] / "src" / "axiom_ai_engine" / "ui"


def test_save_button_says_it_saves_the_address_too():
    html = (UI / "index.html").read_text(encoding="utf-8")
    assert "Save address and key" in html
    assert 'id="settings-saved"' in html


def test_enter_saves_instead_of_closing():
    js = (UI / "app.js").read_text(encoding="utf-8")
    assert '$("settings-form").addEventListener("keydown"' in js
    assert 'field.id.startsWith("guard")' in js  # PIN boxes never trigger a Settings save


def test_address_button_saves_settings_first():
    js = (UI / "app.js").read_text(encoding="utf-8")
    start = js.index('$("model-key-save").addEventListener')
    assert "saveSettings()" in js[start:start + 300]


def test_save_bar_is_sticky():
    css = (UI / "style.css").read_text(encoding="utf-8")
    assert "#settings-dialog .dialog-actions { position: sticky" in css


def test_address_added_without_settings_window_is_picked_up(tmp_path, monkeypatch):
    """The watcher runs from the start, so an address written straight into settings.json works."""
    import json
    from axiom_ai_engine import remote as remote_module
    from axiom_ai_engine.server import Services
    services = Services(tmp_path)
    try:
        assert services.remote._thread is not None and services.remote._thread.is_alive()
        assert services.remote.state == "off" or services.remote.check() == "off"
        settings = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8")) if (tmp_path / "settings.json").exists() else {}
        services.settings.update({**settings, "remote_model_url": "http://192.168.1.50:8080"})
        monkeypatch.setattr(remote_module, "reachable", lambda url: False)
        assert services.remote.check() == "down"  # it now looks for the other computer
    finally:
        services.remote.stop()
