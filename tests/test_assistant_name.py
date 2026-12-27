"""The assistant's name (Sam) and the app icon setting."""

from __future__ import annotations

import pytest

from axiom_ai_engine.app import set_window_icon, window_icon, window_title
from axiom_ai_engine.config import DEFAULT_SETTINGS, SettingsError, validate_settings
from conftest import ScriptedClient, make_team


def test_default_name_is_sam_and_the_lead_is_told():
    settings = validate_settings({})
    assert settings["assistant_name"] == "Sam"
    assert settings["assistant_full_name"] == "Axiom Synthetic Analyst Module"
    assert window_title(settings) == "Sam - Axiom AI Engine"


def test_lead_prompt_carries_the_name_helpers_do_not(parts):
    team = make_team(parts, ScriptedClient([]))
    lead = team.prompt("lead")
    assert lead.startswith("Your name is Sam, short for Axiom Synthetic Analyst Module.")
    assert "Your name is" not in team.prompt("explorer")
    team.settings["assistant_name"] = ""
    assert not team.prompt("lead").startswith("Your name is")


def test_name_and_icon_are_checked():
    assert validate_settings({"assistant_name": "  Nova  Ray "})["assistant_name"] == "Nova Ray"
    assert validate_settings({"assistant_name": ""})["assistant_name"] == ""
    for bad in ("x" * 41, "<script>", "123"):
        with pytest.raises(SettingsError):
            validate_settings({"assistant_name": bad})
    for bad in ("sam.png", "relative\\sam.ico"):
        with pytest.raises(SettingsError):
            validate_settings({"app_icon": bad})
    assert "app_icon" in DEFAULT_SETTINGS


def test_icon_is_a_no_op_without_a_file(tmp_path):
    assert set_window_icon("Sam - Axiom AI Engine", str(tmp_path / "missing.ico"), timeout=0.1) is False
    assert set_window_icon("Sam - Axiom AI Engine", "", timeout=0.1) is False


def test_the_engine_has_its_own_icon_unless_one_is_chosen(tmp_path):
    own = window_icon({"app_icon": ""})
    with open(own, "rb") as handle:
        kind = handle.read(6)
    assert kind[:4] == b"\x00\x00\x01\x00" and kind[4] >= 4  # a real .ico holding several sizes
    mine = tmp_path / "mine.ico"
    mine.write_bytes(b"x")
    assert window_icon({"app_icon": str(mine)}) == str(mine)
    assert window_icon({"app_icon": str(tmp_path / "gone.ico")}) == own
