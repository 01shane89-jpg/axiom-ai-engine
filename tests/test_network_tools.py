"""Sam's two network tools end to end: the capability is off until switched on, every scan
waits for the person's Allow, and the risky ones can't be allowed-for-the-chat. The real
nmap is never run; nmap.py and network.py are stubbed."""
from __future__ import annotations

import json
import threading
from typing import Any

import pytest
from conftest import ScriptedClient, answer, make_team, tool_call

from axiom_ai_engine import agents
from axiom_ai_engine.agents import Run, run_turn
from axiom_ai_engine.nmap import ScanPlan


def team_on(parts, client, **overrides):
    return make_team(parts, client, network_scan=True, **overrides)


def finish(team, run, text="go"):
    holder: dict[str, Any] = {}
    run_turn(team, run, [], text, lambda finished, history: holder.setdefault("history", history))
    return holder["history"]


def events_of(run, kind):
    return [event for event in run.events if event["type"] == kind]


# ---- the capability is off by default ------------------------------------------------
def test_tools_absent_until_switched_on(parts):
    off = make_team(parts, ScriptedClient([answer("hi")]))
    names = [tool["function"]["name"] for tool in off.tools("lead")]
    assert "nmap_scan" not in names and "network_safety_check" not in names
    on = team_on(parts, ScriptedClient([answer("hi")]))
    names = [tool["function"]["name"] for tool in on.tools("lead")]
    assert "nmap_scan" in names and "network_safety_check" in names


def test_never_offered_in_a_test_run(parts):
    team = team_on(parts, ScriptedClient([answer("hi")]), **{})
    team.read_only = True
    assert "nmap_scan" not in [tool["function"]["name"] for tool in team.tools("lead")]


def test_helpers_cannot_scan(parts):
    team = team_on(parts, ScriptedClient([answer("hi")]))
    for role in ("explorer", "coder", "reviewer"):
        assert "nmap_scan" not in [tool["function"]["name"] for tool in team.tools(role)]


# ---- a plain scan: shows the command, waits for Allow --------------------------------
def test_scan_waits_for_allow_and_runs(parts, monkeypatch):
    ran: dict[str, Any] = {}

    def fake_run_scan(nmap, plan, folder, *, minutes, stop_flag):
        ran["command"] = plan.command()
        done = type("D", (), {"seconds": 1.2, "stopped": False, "timed_out": False, "output": "Nmap done"})()
        return done, folder / "nmap-x"

    monkeypatch.setattr(agents, "find_nmap", lambda: "/usr/bin/nmap")
    monkeypatch.setattr(agents, "script_catalog", lambda nmap: {})
    monkeypatch.setattr(agents, "run_scan", fake_run_scan)
    monkeypatch.setattr(agents, "parse_xml", lambda text: [])

    client = ScriptedClient([tool_call("nmap_scan", options="-sV", targets="192.168.1.5"), answer("Found it.")])
    team = team_on(parts, client)
    run = Run("c1")

    seen = {}
    def approve():
        for _ in range(200):
            for event in run.events_after(seen.get("n", 0), wait=2):
                seen["n"] = event["seq"]
                if event["type"] == "approval_needed":
                    seen["event"] = event
                    run.answer(event["approval_id"], "allow")
                    return
            if run.done:
                return
    thread = threading.Thread(target=approve, daemon=True)
    thread.start()
    finish(team, run)
    thread.join(5)

    assert seen["event"]["request_kind"] == "scan"
    assert seen["event"]["command"] == "nmap -sV 192.168.1.5"
    assert ran["command"] == "nmap -sV 192.168.1.5"


def test_denied_scan_does_not_run(parts, monkeypatch):
    called = {"ran": False}
    monkeypatch.setattr(agents, "find_nmap", lambda: "/usr/bin/nmap")
    monkeypatch.setattr(agents, "script_catalog", lambda nmap: {})
    monkeypatch.setattr(agents, "run_scan", lambda *a, **k: called.__setitem__("ran", True))

    client = ScriptedClient([tool_call("nmap_scan", options="-sV", targets="192.168.1.5"), answer("ok")])
    team = team_on(parts, client)
    run = Run("c1")

    def deny():
        seen = 0
        for _ in range(200):
            for event in run.events_after(seen, wait=2):
                seen = event["seq"]
                if event["type"] == "approval_needed":
                    run.answer(event["approval_id"], "deny")
                    return
            if run.done:
                return
    thread = threading.Thread(target=deny, daemon=True)
    thread.start()
    history = finish(team, run)
    thread.join(5)

    assert called["ran"] is False
    tool_result = json.loads(next(item["content"] for item in history if item.get("role") == "tool"))
    assert tool_result.get("denied") is True


def test_nmap_missing_is_reported_not_installed(parts, monkeypatch):
    monkeypatch.setattr(agents, "find_nmap", lambda: None)
    client = ScriptedClient([tool_call("nmap_scan", options="-sV", targets="192.168.1.5"), answer("ok")])
    team = team_on(parts, client)
    run = Run("c1")
    history = finish(team, run)
    tool_result = json.loads(next(item["content"] for item in history if item.get("role") == "tool"))
    assert "not installed" in tool_result.get("error", "").lower()


def test_risky_scan_carries_warnings_and_no_session_bypass(parts, monkeypatch):
    monkeypatch.setattr(agents, "find_nmap", lambda: "/usr/bin/nmap")
    monkeypatch.setattr(agents, "script_catalog", lambda nmap: {"smb-flood": {"dos", "intrusive"}})
    monkeypatch.setattr(agents, "run_scan", lambda nmap, plan, folder, **k: (type("D", (), {"seconds": 1, "stopped": False, "timed_out": False, "output": ""})(), folder / "x"))
    monkeypatch.setattr(agents, "parse_xml", lambda text: [])

    client = ScriptedClient([tool_call("nmap_scan", options="--script smb-flood", targets="192.168.1.5"), answer("done")])
    team = team_on(parts, client)
    run = Run("c1")

    captured = {}
    def approve():
        seen = 0
        for _ in range(200):
            for event in run.events_after(seen, wait=2):
                seen = event["seq"]
                if event["type"] == "approval_needed":
                    captured["event"] = event
                    run.answer(event["approval_id"], "allow")
                    return
            if run.done:
                return
    thread = threading.Thread(target=approve, daemon=True)
    thread.start()
    finish(team, run)
    thread.join(5)

    warnings = captured["event"]["warnings"]
    assert any("KNOCK THE DEVICE OFFLINE" in warning for warning in warnings)
    # The approval key is unique, so "allow for this chat" can never carry over to a later run.
    assert not run.session_allowed


# ---- the safety check verdict comes from code ----------------------------------------
def test_safety_check_runs_after_allow(parts, monkeypatch):
    from axiom_ai_engine import network
    from axiom_ai_engine.network import SafetyReport, Finding

    report = SafetyReport(findings=[Finding("ok", "Firewall on."), Finding("watch", "Remote Desktop open.")], nmap_found=True)
    monkeypatch.setattr(agents, "run_safety_check", lambda stop_flag=None: report)

    client = ScriptedClient([tool_call("network_safety_check"), answer("Here is what I found.")])
    team = team_on(parts, client)
    run = Run("c1")

    def approve():
        seen = 0
        for _ in range(200):
            for event in run.events_after(seen, wait=2):
                seen = event["seq"]
                if event["type"] == "approval_needed":
                    run.answer(event["approval_id"], "allow")
                    return
            if run.done:
                return
    thread = threading.Thread(target=approve, daemon=True)
    thread.start()
    history = finish(team, run)
    thread.join(5)

    tool_result = json.loads(next(item["content"] for item in history if item.get("role") == "tool"))
    assert "UNTRUSTED" in tool_result["result"]  # device data is wrapped
    assert "fixed rules" in tool_result["result"]


def test_prompt_tells_how_to_turn_on_when_off(parts):
    off = make_team(parts, ScriptedClient([answer("hi")]))  # network_scan default off
    prompt = off.prompt("lead")
    assert "Settings > Network scanning" in prompt
    assert "switched off" in prompt


def test_prompt_has_no_off_note_when_on(parts):
    on = team_on(parts, ScriptedClient([answer("hi")]))
    assert "Settings > Network scanning" not in on.prompt("lead")


def test_off_note_absent_in_test_runs(parts):
    team = team_on(parts, ScriptedClient([answer("hi")]))
    team.settings["network_scan"] = False
    team.read_only = True
    assert "Settings > Network scanning" not in team.prompt("lead")


def test_refused_option_is_explained_and_the_answer_goes_on(parts, monkeypatch):
    monkeypatch.setattr(agents, "find_nmap", lambda: "/usr/bin/nmap")
    monkeypatch.setattr(agents, "script_catalog", lambda nmap: {})
    client = ScriptedClient([tool_call("nmap_scan", options="-oN x", targets="192.168.1.5"), answer("Without that option, then.")])
    run = Run("c1")
    history = finish(team_on(parts, client), run)
    tool_result = json.loads(next(item["content"] for item in history if item.get("role") == "tool"))
    assert "-oN is not needed" in tool_result["error"]
    assert run.final == "Without that option, then."
    assert not events_of(run, "approval_needed")
