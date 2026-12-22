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
