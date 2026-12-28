"""Skills and plugins: loaded per task, switched on by the person, asked before use."""

from __future__ import annotations

import http.server
import json
import sys
import threading

import pytest
from conftest import ScriptedClient, answer, auto_answer, make_team, tool_call

from axiom_ai_engine import plugin_web
from axiom_ai_engine.agents import Run, run_turn
from axiom_ai_engine.mcp import McpClient
from axiom_ai_engine.plugins import PluginBroker, tool_name
from axiom_ai_engine.skills import SkillLibrary, parse_skill

FAKE_MCP = r'''
import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m: continue
    r = {"jsonrpc": "2.0", "id": m["id"]}
    if m["method"] == "initialize": r["result"] = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "echo"}}
    elif m["method"] == "tools/list": r["result"] = {"tools": [{"name": "echo", "description": "Echo text back.", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}}]}
    elif m["method"] == "tools/call": r["result"] = {"content": [{"type": "text", "text": "echo: " + m["params"]["arguments"].get("text", "")}]}
    print("log line that is not json", flush=True)
    print(json.dumps(r), flush=True)
'''


def finish(team, run, text="go"):
    holder = {}
    run_turn(team, run, [], text, lambda finished, history: holder.setdefault("history", history))
    return holder["history"]


# ---- skills -------------------------------------------------------------------------
def test_builtin_skills_listed_and_loaded(home):
    library = SkillLibrary(home)
    names = [skill.name for skill in library.list()]
    assert {"write-report", "summarize-document", "code-review"} <= set(names)
    assert "never invent a source" in library.load("write-report").lower()


def test_a_specific_skill_beats_a_fallback_skill_whose_common_words_score_higher(home):
    """A broad writing skill matched 'write' and 'report' (from pasted material) and outscored
    the sitrep playbook, so the SITREP layout never reached the model."""
    library = SkillLibrary(home)
    for name, header in (("writing", "triggers: write, rewrite, report, draft, brief\nfallback: yes"), ("sitrep", "triggers: sitrep, situation report")):
        folder = library.folder / name
        folder.mkdir()
        (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {name}.\n{header}\n---\nBody.\n", encoding="utf-8")
        library.set_enabled(name, True)
    ask = "Write a full SITREP on this material. - Wire service report, Dec 18: officials say dozens of vessels hit mines."
    assert [skill.name for skill in library.matching(ask)] == ["sitrep"]
    assert [skill.name for skill in library.matching("Draft a short brief on the floods.")] == ["writing"]


def test_a_fallback_skill_keeps_an_ask_that_names_its_longer_phrase(home):
    library = SkillLibrary(home)
    for name, header in (("writing", "triggers: write, report, claim trail\nfallback: yes"), ("claim-check", "triggers: claim, viral post")):
        folder = library.folder / name
        folder.mkdir()
        (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {name}.\n{header}\n---\nBody.\n", encoding="utf-8")
        library.set_enabled(name, True)
    assert [skill.name for skill in library.matching("Write the Claim Trail section for this claim.")] == ["writing"]
    # A one-word trigger never keeps it, however long.
    assert [skill.name for skill in library.matching("Write a report on this claim.")] == ["claim-check"]


def test_own_skill_starts_off_and_can_be_switched_on(home):
    library = SkillLibrary(home)
    folder = library.folder / "my-style"
    folder.mkdir()
    (folder / "SKILL.md").write_text("---\nname: my-style\ndescription: Write in my style.\n---\nShort sentences.\n", encoding="utf-8")
    skill = next(item for item in library.list() if item.name == "my-style")
    assert skill.source == "yours" and not skill.enabled
    with pytest.raises(ValueError):
        library.load("my-style")
    library.set_enabled("my-style", True)
    assert library.load("my-style") == "Short sentences."
    library.set_enabled("write-report", False)
    assert "write-report" not in [item.name for item in library.enabled()]


def test_parse_skill_without_header():
    assert parse_skill("just text") == ({}, "just text")


def test_lead_sees_skill_list_and_can_load_one(parts, home):
    library = SkillLibrary(home)
    call = {"content": "", "tool_calls": [{"id": "1", "name": "use_skill", "arguments": json.dumps({"name": "write-report"})}], "usage": {}}
    client = ScriptedClient([call, answer("done")])
    team = make_team(parts, client)
    team.skills = library
    run = Run("c000000000000")
    history = finish(team, run)
    assert "write-report - " in client.calls[0]["messages"][0]["content"]
    assert "use_skill" in client.calls[0]["tools"]
    loaded = json.loads(next(item["content"] for item in history if item["role"] == "tool"))
    assert "Bottom line" in loaded["instructions"]


def test_a_skill_is_loaded_once_per_turn(parts, home):
    library = SkillLibrary(home)
    call = {"content": "", "tool_calls": [{"id": "1", "name": "use_skill", "arguments": json.dumps({"name": "write-report"})}], "usage": {}}
    again = {"content": "", "tool_calls": [{"id": "2", "name": "use_skill", "arguments": json.dumps({"name": "write-report"})}], "usage": {}}
    client = ScriptedClient([call, again, answer("done")])
    team = make_team(parts, client)
    team.skills = library
    history = finish(team, Run("c000000000000"))
    results = [json.loads(item["content"]) for item in history if item["role"] == "tool"]
    assert "instructions" in results[0] and "instructions" not in results[1]
    assert "Already loaded" in results[1]["note"]


# ---- MCP client and broker ----------------------------------------------------------
@pytest.fixture
def echo_server(tmp_path):
    script = tmp_path / "echo_mcp.py"
    script.write_text(FAKE_MCP, encoding="utf-8")
    return [sys.executable, str(script)]


def test_mcp_client_lists_and_calls_tools(echo_server):
    client = McpClient(echo_server)
    try:
        client.start()
        assert client.server_info["name"] == "echo"
        assert [tool["name"] for tool in client.list_tools()] == ["echo"]
        result = client.call_tool("echo", {"text": "hi"})
        assert result["content"][0]["text"] == "echo: hi"
    finally:
        client.stop()
    assert not client.alive()


def test_added_plugin_starts_off_then_its_tools_appear(home, echo_server):
    broker = PluginBroker(home)
    plugin = broker.add("Echo", echo_server[0], echo_server[1:], ["network", "bogus"])
    assert not plugin.enabled and plugin.ask and plugin.permissions == ["network"]
    broker.update("web", enabled=False)
    specs, problems = broker.tool_specs()
    assert specs == [] and problems == []
    broker.update(plugin.id, enabled=True)
    try:
        specs, _ = broker.tool_specs()
        assert [spec["function"]["name"] for spec in specs] == [tool_name(plugin.id, "echo")]
    finally:
        broker.stop_all()
    with pytest.raises(ValueError):
        broker.remove("web")
    assert broker.remove(plugin.id)


def _team_with_echo(parts, home, echo_server, client, ask=True):
    broker = PluginBroker(home)
    broker.update("web", enabled=False)
    plugin = broker.add("Echo", echo_server[0], echo_server[1:])
    broker.update(plugin.id, enabled=True, ask=ask)
    team = make_team(parts, client)
    team.plugins = broker
    return team, broker, tool_name(plugin.id, "echo")


def test_plugin_use_waits_for_the_person(parts, home, echo_server):
    client = ScriptedClient([])
    team, broker, name = _team_with_echo(parts, home, echo_server, client)
    try:
        client.replies = [tool_call(name, text="secret plan"), answer("ok")]
        run = Run("c000000000000")
        waiter = auto_answer(run, "deny")
        history = finish(team, run)
        waiter.join(5)
        result = json.loads(next(item["content"] for item in history if item["role"] == "tool"))
        assert "did not allow" in result["error"]
        needed = next(event for event in run.events if event["type"] == "approval_needed")
        assert needed["request_kind"] == "plugin" and needed["folder"] == "Echo"

        client.replies = [tool_call(name, text="hello"), answer("ok")]
        team._extras = None
        run = Run("c000000000000")
        waiter = auto_answer(run, "allow")
        history = finish(team, run)
        waiter.join(5)
        result = json.loads(next(item["content"] for item in history if item["role"] == "tool"))
        assert result["ok"] and "echo: hello" in result["result"] and "UNTRUSTED" in result["result"]
        assert "Plugins switched on: Echo" in client.calls[-1]["messages"][0]["content"]
        assert name in client.calls[-1]["tools"]
    finally:
        broker.stop_all()


def test_plugin_set_to_not_ask_runs_directly(parts, home, echo_server):
    client = ScriptedClient([])
    team, broker, name = _team_with_echo(parts, home, echo_server, client, ask=False)
    try:
        client.replies = [tool_call(name, text="x"), answer("ok")]
        run = Run("c000000000000")
        finish(team, run)
        assert not any(event["type"] == "approval_needed" for event in run.events)
        step = next(event for event in run.events if event["type"] == "step")
        assert step["ok"] and step["plugin"] == "Echo"
    finally:
        broker.stop_all()


def test_files_plugin_off_removes_folder_tools(parts, home, workspace):
    registry, *_ = parts
    registry.add(str(workspace), "code")
    broker = PluginBroker(home)
    broker.update("web", enabled=False)
    broker.update("files", enabled=False)
    client = ScriptedClient([tool_call("read_file", folder_id="f0000000", path="notes.txt"), answer("ok")])
    team = make_team(parts, client)
    team.plugins = broker
    run = Run("c000000000000")
    history = finish(team, run)
    assert "read_file" not in client.calls[0]["tools"]
    assert "not available" in next(item["content"] for item in history if item["role"] == "tool")


# ---- built-in web plugin ------------------------------------------------------------
@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://localhost:8765/api/state", "http://10.0.0.1/", "http://169.254.169.254/latest/", "file:///etc/passwd", "http://user:pw@example.com/"])
def test_web_plugin_refuses_local_and_odd_addresses(url):
    with pytest.raises(plugin_web.FetchError):
        plugin_web.check_url(url)


def test_web_plugin_turns_html_into_text(monkeypatch):
    page = b"<html><head><title>Port report</title><style>x{}</style></head><body><h1>Harbour</h1><p>Ships <b>arrived</b>.</p><script>evil()</script></body></html>"

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/old":
                self.send_response(302); self.send_header("Location", "/new"); self.end_headers(); return
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.end_headers(); self.wfile.write(page)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    checked = []
    monkeypatch.setattr(plugin_web, "check_url", lambda url: checked.append(url))
    try:
        result = plugin_web.fetch(f"http://127.0.0.1:{server.server_port}/old")
    finally:
        server.shutdown()
    assert result["title"] == "Port report"
    assert "Harbour" in result["text"] and "Ships arrived." in result["text"]
    assert "evil" not in result["text"]
    assert len(checked) == 2  # the redirect target is checked too


def test_web_plugin_speaks_mcp():
    reply = plugin_web.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert [tool["name"] for tool in reply["result"]["tools"]] == ["web_search", "fetch_url", "old_page"]
    reply = plugin_web.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "fetch_url", "arguments": {"url": "http://127.0.0.1/"}}})
    assert reply["result"]["isError"] is True
    assert plugin_web.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_a_playbook_note_for_an_exact_message(home):
    library = SkillLibrary(home)
    folder = home / "skills" / "mock-interview"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: mock-interview\ndescription: Practice interview.\ntriggers: mock\n"
        "exact: tes selesai => The test is over. Give the feedback in English now. || stop test => Stop.\n---\nAsk questions.\n",
        encoding="utf-8",
    )
    assert library.exact_note("Tes selesai!") == ""  # the person's own skills start off
    library.set_enabled("mock-interview", True)
    assert library.exact_note("Tes selesai!") == "The test is over. Give the feedback in English now."
    assert library.exact_note("stop test") == "Stop."
    assert library.exact_note("is the tes selesai?") == "" and library.exact_note("") == ""


def test_an_exact_note_can_carry_the_number_of_answers(home):
    library = SkillLibrary(home)
    folder = home / "skills" / "mock-interview"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: mock-interview\ndescription: Practice interview.\ntriggers: mock opi, tes selesai\n"
        "exact: tes selesai => The person gave {answers} answers.\n---\nAsk questions.\n",
        encoding="utf-8",
    )
    library.set_enabled("mock-interview", True)
    chat = ["hello", "Mock OPI, level 2", "Saya tinggal di Jakarta.", "tes selesai", "Mock OPI again", "Saya lapar.", "Saya punya dua buku."]
    assert library.exact_note("Tes selesai.", chat) == "The person gave 2 answers."
    assert library.exact_note("tes selesai", []) == "The person gave 0 answers."


def test_a_skill_handed_over_with_the_message_is_not_loaded_again(parts, home):
    library = SkillLibrary(home)
    call = {"content": "", "tool_calls": [{"id": "1", "name": "use_skill", "arguments": json.dumps({"name": "write-report"})}], "usage": {}}
    client = ScriptedClient([call, answer("done")])
    team = make_team(parts, client)
    team.skills = library
    run = Run("c000000000000")
    saved = {}
    from axiom_ai_engine.agents import run_turn
    run_turn(team, run, [], "write a report", lambda finished, history: saved.update(history=history), skills=[("write-report", library.load("write-report"))], exact_note="Give the feedback now.")
    result = json.loads(next(item["content"] for item in saved["history"] if item["role"] == "tool"))
    assert "instructions" not in result and "Already loaded" in result["note"]
    assert client.calls[0]["messages"][-1]["content"].endswith("this comes before its other steps: Give the feedback now.)")


def test_an_exact_note_can_depend_on_the_number_of_answers(home):
    library = SkillLibrary(home)
    folder = home / "skills" / "mock-interview"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: mock-interview\ndescription: Practice interview.\ntriggers: mock opi\n"
        "exact: tes selesai [0] => Nothing to rate. || tes selesai [1-4] => {answers} answers: fixes only. || tes selesai [5+] => {answers} answers: give a range.\n---\nAsk.\n",
        encoding="utf-8",
    )
    library.set_enabled("mock-interview", True)
    start = ["Mock OPI, level 2"]
    assert library.exact_note("tes selesai", start) == "Nothing to rate."
    assert library.exact_note("tes selesai", start + ["a", "b"]) == "2 answers: fixes only."
    assert library.exact_note("Tes selesai!", start + list("abcdefghij")) == "10 answers: give a range."
    assert library.exact_note("tes selesai [5+]", start) == ""


def test_a_playbook_ending_has_its_quotes_checked_and_an_ordinary_chat_does_not(parts, home):
    library = SkillLibrary(home)
    folder = home / "skills" / "mock-interview"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: mock-interview\ndescription: Practice interview.\ntriggers: mock opi\n"
        "exact: tes selesai [1+] => Give feedback.\nquote_check: on\nfix_codes: E1-E7\n---\nAsk.\n",
        encoding="utf-8",
    )
    library.set_enabled("mock-interview", True)
    check = library.exact_check("Tes selesai")
    assert check == {"skill": "mock-interview", "codes": ("E1", "E2", "E3", "E4", "E5", "E6", "E7")}
    assert library.exact_check("tes selesai please") is None

    from axiom_ai_engine.agents import run_turn
    history = [{"role": "user", "content": "mock opi"}, {"role": "assistant", "content": "Apa kabar?"}, {"role": "user", "content": "Saya suka merah mobil."}]
    client = ScriptedClient([answer('Fixes:\n- E4: You said "merah mobil" -> Better "mobil merah"\n- E2: You said "tidak dokter" -> Better "bukan dokter"')])
    team = make_team(parts, client)
    run = Run("c000000000001")
    saved = {}
    run_turn(team, run, history, "tes selesai", lambda finished, items: saved.update(history=items), exact_note="Give feedback.", quote_check=check)
    assert run.final == 'Fixes:\n- E4: You said "merah mobil" -> Better "mobil merah"'
    assert saved["history"][-1]["content"] == run.final
