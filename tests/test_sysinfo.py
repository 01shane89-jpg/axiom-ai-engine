from __future__ import annotations

import json

from axiom_ai_engine.agents import Run, run_turn
from axiom_ai_engine.sysinfo import SCRIPT, SystemInfo
from conftest import ScriptedClient, answer, make_team, tool_call

SNAPSHOT = {
    "maker": "ASUS", "model": "ROG Strix",
    "os": {"name": "Windows 11 Home", "version": "10.0.26100", "boot": "2026-12-22T00:00:00Z", "mem_total_kb": 33554432, "mem_free_kb": 16777216},
    "cpu": {"name": "Intel Core i9", "load": 12, "threads": 24},
    "disks": [{"drive": "C:", "size": 1000 * 1024**3, "free": 400 * 1024**3}],
    "processes": [
        {"pid": 10, "name": "chrome", "mem": 300 * 1024**2, "cpu": 50.0},
        {"pid": 11, "name": "chrome", "mem": 200 * 1024**2, "cpu": 5.0},
        {"pid": 20, "name": "llama-server", "mem": 900 * 1024**2, "cpu": 300.0},
        {"pid": 30, "name": "pythonw", "mem": 150 * 1024**2, "cpu": 20.0},
    ],
    "services": [
        {"name": "Tailscale", "display": "Tailscale", "status": "Running", "start": "Automatic"},
        {"name": "Spooler", "display": "Print Spooler", "status": "Stopped", "start": "Manual"},
    ],
    "ports": [
        {"address": "127.0.0.1", "port": 8081, "pid": 20},
        {"address": "0.0.0.0", "port": 8080, "pid": 20},
        {"address": "::", "port": 8080, "pid": 20},
    ],
}


def info() -> SystemInfo:
    return SystemInfo(lambda: json.dumps(SNAPSHOT))


def test_overview_and_grouped_processes():
    view = info().report("overview")
    assert view["computer"] == "ASUS ROG Strix" and view["memory_gb"] == {"total": 32.0, "used": 16.0}
    assert view["disks"] == [{"drive": "C:", "size_gb": 1000.0, "free_gb": 400.0}]
    assert view["biggest_memory_users"][0] == {"app": "llama-server.exe", "pid": 20, "memory_mb": 900}
    programs = info().report("processes")["programs"]
    chrome = next(p for p in programs if p["app"] == "chrome.exe")
    assert chrome["copies"] == 2 and chrome["memory_mb"] == 500 and chrome["pids"] == [10, 11]
    assert [p["app"] for p in info().report("processes", "llama")["programs"]] == ["llama-server.exe"]


def test_services_and_ports():
    running = info().report("services")["services"]
    assert [s["name"] for s in running] == ["Tailscale"]
    assert info().report("services", "spool")["services"][0]["status"] == "Stopped"
    ports = info().report("ports", "8080")["listening_ports"]
    assert len(ports) == 1 and ports[0]["app"] == "llama-server.exe" and "address" not in ports[0]
    assert ports[0]["reach"].startswith("other computers")
    assert info().report("ports", "8081")["listening_ports"][0]["reach"] == "this computer only"


def test_never_returns_command_lines_titles_or_users():
    # the fixed script asks Windows for none of them
    for word in ("CommandLine", "MainWindowTitle", "UserName", "RemoteAddress", "Path"):
        assert word not in SCRIPT
    assert "$" not in "".join(SystemInfo().report.__defaults__ or ())


def test_failure_is_reported_not_raised():
    def broken() -> str:
        raise OSError("no powershell")
    assert "error" in SystemInfo(broken).report("overview")
    assert SystemInfo(lambda: "").report("overview")["process_count"] == 0


def test_lead_tool_reads_the_computer(parts):
    client = ScriptedClient([tool_call("system_status", view="ports", filter="8081"), answer("llama-server holds port 8081.")])
    team = make_team(parts, client)
    team.system = info().report
    run = Run("c000000000000")
    run_turn(team, run, [], "what is on port 8081?", lambda *a: None)
    names = client.calls[0]["tools"]
    assert "system_status" in names
    tool_result = json.loads(next(m for m in client.calls[1]["messages"] if m.get("role") == "tool")["content"])
    assert tool_result["listening_ports"][0]["app"] == "llama-server.exe"
    step = next(e for e in run.events if e["type"] == "step")
    assert step["ok"] and "Checked this computer" in step["summary"]


def test_no_tool_without_the_checker(parts):
    client = ScriptedClient([answer("ok")])
    run_turn(make_team(parts, client), Run("c000000000000"), [], "hi", lambda *a: None)
    assert "system_status" not in client.calls[0]["tools"]
