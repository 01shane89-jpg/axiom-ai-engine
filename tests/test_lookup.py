from __future__ import annotations

import http.server
import json
import threading

import pytest

from axiom_ai_engine import plugin_web
from axiom_ai_engine.agents import Run, run_turn
from axiom_ai_engine.lookup import ASKED_NOTE, PAGE_TOOL, SEARCH_TOOL, UNSURE_NOTE, asks_to_look_up, private_words, says_unsure, sources_line
from axiom_ai_engine.plugins import PluginBroker
from conftest import ScriptedClient, answer, auto_answer, make_team, tool_call

PAGE = "https://example.org/cup"
FOUND = {"results": [{"title": "Cup final", "url": PAGE, "text": "Blue won the cup."}]}


@pytest.fixture
def web(home, monkeypatch):
    """The Web plugin without the internet: records what would have been sent."""
    broker = PluginBroker(home)
    sent: list[tuple[str, dict]] = []

    def call(plugin, tool, args):
        sent.append((tool, args))
        return (json.dumps(FOUND), False) if tool == "web_search" else ("URL: x\n\nBlue won 2-1. " + "word " * 20_000, False)

    monkeypatch.setattr(broker, "tools", lambda plugin: plugin_web.TOOLS if plugin.id == "web" else [])
    monkeypatch.setattr(broker, "call", call)
    broker.sent = sent
    return broker


def ask(parts, web, replies, text="Who won the cup?", *, history=(), decision="", setup=None, turn=None, **settings):
    client = ScriptedClient(replies)
    team = make_team(parts, client, **{"web_lookup": True, **settings})
    team.plugins = web
    run = Run("c000000000000")
    if setup:
        setup(team, run)
    if decision:
        auto_answer(run, decision)
    saved = {}
    run_turn(team, run, list(history), text, lambda finished, items: saved.update(history=items), **(turn or {}))
    return run, client, saved["history"]


def asked_for(run):
    return [event for event in run.events if event["type"] == "approval_needed"]


def test_she_searches_by_herself_and_the_answer_links_its_page(parts, web):
    run, client, history = ask(parts, web, [tool_call(SEARCH_TOOL, query="cup winner"), answer("Blue won.")])
    assert web.sent == [("web_search", {"query": "cup winner"})]
    assert not asked_for(run)
    assert run.final == f"Blue won.\n\nPages looked at: [example.org]({PAGE})"
    assert next(event for event in run.events if event["type"] == "links")["urls"] == [PAGE]
    assert "UNTRUSTED" in next(item["content"] for item in history if item["role"] == "tool")
    assert "Looking things up online" in client.calls[0]["messages"][0]["content"]
    cited, *_ = ask(parts, web, [tool_call(SEARCH_TOOL, query="cup"), answer(f"Blue won ([example.org]({PAGE})).")])
    assert "Pages looked at" not in cited.final
    spoken, *_ = ask(parts, web, [tool_call(SEARCH_TOOL, query="cup"), answer("Blue won.")], turn={"voice": True})
    assert spoken.final == "Blue won."


def test_i_dont_know_is_taken_back_once_and_looked_up(parts, web):
    run, client, history = ask(parts, web, [answer("I don't have real-time information."), tool_call(SEARCH_TOOL, query="cup winner"), answer("Blue won.")])
    assert client.calls[1]["messages"][-1]["content"] == UNSURE_NOTE
    assert run.final.startswith("Blue won.")
    assert not any(UNSURE_NOTE in str(item.get("content")) or "real-time" in str(item.get("content")) for item in history)
    run, client, _ = ask(parts, web, [answer("I don't know."), answer("I don't know that.")])
    assert run.final == "I don't know that." and len(client.calls) == 2


def test_an_unsure_answer_after_a_search_or_without_the_tool_stands(parts, web):
    run, client, _ = ask(parts, web, [tool_call(SEARCH_TOOL, query="cup"), answer("I don't know, the pages don't say.")])
    assert len(client.calls) == 2
    web.update("web", enabled=False)
    run, client, _ = ask(parts, web, [answer("I don't know.")])
    assert run.final == "I don't know." and SEARCH_TOOL not in client.calls[0]["tools"]


def test_look_it_up_goes_straight_to_a_search(parts, web):
    _run, client, history = ask(parts, web, [answer("Fine.")], "Look up the cup winner online")
    assert client.calls[0]["messages"][-1]["content"] == ASKED_NOTE
    assert not any(ASKED_NOTE in str(item.get("content")) for item in history)


def test_every_search_asks_until_it_is_switched_on(parts, web):
    run, *_ = ask(parts, web, [tool_call(SEARCH_TOOL, query="cup"), answer("ok")], web_lookup=False, decision="deny")
    assert len(asked_for(run)) == 1 and web.sent == []
    run, *_ = ask(parts, web, [tool_call(SEARCH_TOOL, query="cup"), answer("ok")], web_lookup=False, decision="allow")
    assert len(asked_for(run)) == 1 and len(web.sent) == 1


def test_a_chat_that_read_a_file_asks_with_the_exact_words(parts, web, workspace):
    registry, *_ = parts
    grant = registry.add(str(workspace), "read")
    replies = [tool_call("read_file", folder_id=grant.id, path="notes.txt"), tool_call(SEARCH_TOOL, call_id="2", query="harbour codeword"), answer("ok")]
    run, _client, history = ask(parts, web, replies, decision="deny")
    [card] = asked_for(run)
    assert "harbour codeword" in card["command"] and card["warnings"] and web.sent == []
    # and still in the chat's next message
    run, *_ = ask(parts, web, [tool_call(SEARCH_TOOL, query="weather"), answer("ok")], history=history, decision="deny")
    assert len(asked_for(run)) == 1 and web.sent == []


def test_a_name_from_her_memory_asks_and_a_yes_covers_only_those_words(parts, web):
    memory = "\nThe person's colleague Zorblatt lives in Sendai."
    replies = [tool_call(SEARCH_TOOL, query="Zorblatt cup"), tool_call(SEARCH_TOOL, call_id="2", query="Zorblatt Sendai"), answer("ok")]
    run, *_ = ask(parts, web, replies, decision="allow_session", turn={"memory": memory})
    assert [card["warnings"][0].split(": ")[1] for card in asked_for(run)] == ["Zorblatt.", "Zorblatt, Sendai."]
    run, *_ = ask(parts, web, [tool_call(SEARCH_TOOL, query="Zorblatt cup"), answer("ok")], "Who is Zorblatt?", turn={"memory": memory})
    assert not asked_for(run)


def test_pages_open_by_themselves_only_from_the_results_and_fit_her_memory(parts, web):
    replies = [tool_call(SEARCH_TOOL, query="cup"), tool_call(PAGE_TOOL, call_id="2", url=PAGE), tool_call(PAGE_TOOL, call_id="3", url="https://example.org/?q=secret"), answer("ok")]
    run, _client, history = ask(parts, web, replies, decision="deny")
    assert [args.get("url") for tool, args in web.sent if tool == "fetch_url"] == [PAGE]
    assert len(asked_for(run)) == 1 and "secret" in asked_for(run)[0]["command"]
    assert len(next(item["content"] for item in history if item.get("tool_call_id") == "2")) < 16_000


def test_a_key_is_never_searched_and_private_chats_and_helpers_cannot_search(parts, web, workspace):
    run, *_ = ask(parts, web, [tool_call(SEARCH_TOOL, query="ghp_" + "a" * 30), answer("ok")])
    assert web.sent == [] and not asked_for(run)
    for flag in ("private", "packets"):
        _run, client, _ = ask(parts, web, [tool_call(SEARCH_TOOL, query="cup"), answer("I don't know.")], setup=lambda team, run: setattr(run, flag, True))
        assert SEARCH_TOOL not in client.calls[0]["tools"] and web.sent == []
    team = make_team(parts, ScriptedClient([]))
    team.plugins = web
    assert SEARCH_TOOL not in {tool["function"]["name"] for tool in team.tools("explorer")}
    team.read_only = True
    assert SEARCH_TOOL not in {tool["function"]["name"] for tool in team.tools("lead")}


@pytest.mark.parametrize("text, wanted", [
    ("Look up the ferry times online", True), ("Search the web for ferry times", True), ("Sam, google ferry times", True), ("Can you look that up?", True),
    ("Cari jadwal feri di internet", True), ("Look it up in my notes", False), ("Search my files for ferry", False), ("Don't search the web, just guess", False),
    ("How does the internet work?", False), ("Look at this", False),
])
def test_when_the_person_asks_for_it(text, wanted):
    assert asks_to_look_up(text) is wanted


@pytest.mark.parametrize("text, unsure", [
    ("I don't know who won.", True), ("I\u2019m not sure about that.", True), ("I can't browse the internet.", True), ("My knowledge ends in 2024.", True), ("Saya tidak tahu.", True),
    ("I don't have access to live prices.", True), ("Blue won.", False), ("I don't know what is in your notes.", False), ("You haven't told me, so I don't know.", False),
])
def test_when_an_answer_is_unsure(text, unsure):
    assert says_unsure(text) is unsure


def test_private_words_ignores_ordinary_words_years_and_what_was_typed():
    notes = "When the ship sails, tell Mira. Ship plan 2026, box 48213."
    assert private_words("ship 2026 When Mira 48213", notes, "") == ["When", "Mira", "48213"]
    assert private_words("ship mira", notes, "Where is Mira?") == []
    assert sources_line("x", {"http://plain.example/": "t"}, []) == ""


# ---- the search itself ----------------------------------------------------------------
@pytest.fixture
def service(monkeypatch):
    """A stand-in for the search service, on this computer."""
    got: list[tuple[dict, dict]] = []
    reply = {"code": 200, "body": {"results": []}}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            got.append((dict(self.headers), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(reply["code"])
            self.end_headers()
            self.wfile.write(json.dumps(reply["body"]).encode())

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(plugin_web, "SEARCH_URL", f"http://127.0.0.1:{server.server_port}/search")
    monkeypatch.delenv("WEB_SEARCH_KEY_FILE", raising=False)
    yield got, reply
    server.shutdown()


def test_search_sends_only_the_words_and_cleans_the_results(service, monkeypatch, tmp_path):
    got, reply = service
    reply["body"] = {"results": [{"title": "A  b", "url": "https://example.org/a_(b)", "content": "x" * 5000}, {"title": "bad", "url": "javascript:alert(1)"}, "junk"]}
    results = plugin_web.search("  ferry   times ", "week")["results"]
    assert [(item["title"], item["url"], len(item["text"])) for item in results] == [("A b", "https://example.org/a_%28b%29", 900)]
    headers, body = got[0]
    assert body == {"query": "ferry times", "max_results": 5, "search_depth": "basic", "time_range": "week"}
    assert headers["X-Tavily-Access-Mode"] == "keyless" and "Authorization" not in headers
    (tmp_path / "key").write_text("tvly-mine", encoding="utf-8")
    monkeypatch.setenv("WEB_SEARCH_KEY_FILE", str(tmp_path / "key"))
    plugin_web.search("ferry")
    assert got[1][0]["Authorization"] == "Bearer tvly-mine" and "X-Tavily-Access-Mode" not in got[1][0]


@pytest.mark.parametrize("code, words", [(429, "free search is busy"), (401, "refused the key"), (432, "used up"), (500, "answered 500")])
def test_search_problems_are_said_plainly(service, code, words):
    service[1]["code"] = code
    reply = plugin_web.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "web_search", "arguments": {"query": "ferry"}}})
    assert reply["result"]["isError"] is True and words in reply["result"]["content"][0]["text"]


def test_the_plugin_gets_the_place_of_the_key_never_the_key(home):
    from axiom_ai_engine.lookup import SearchKey
    SearchKey(home).set("tvly-mine")
    plugin = PluginBroker(home).get("web")
    assert plugin.env == {"WEB_SEARCH_KEY_FILE": str(home / "web_search_key")}
    with pytest.raises(ValueError):
        SearchKey(home).set("two words")
