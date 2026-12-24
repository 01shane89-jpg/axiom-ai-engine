"""Artifacts: made and changed by the lead, kept with their versions, shown behind a wall."""

from __future__ import annotations

import http.client
import json
import os
import time

import pytest

from axiom_ai_engine.agents import Run, run_turn
from axiom_ai_engine.artifacts import ArtifactError, ArtifactStore, ChatArtifacts, artifacts_note, chart_html, clean_chart, document_html, file_for, outside_links, page_html
from conftest import ScriptedClient, answer, make_team, tool_call
from test_server import app, request  # noqa: F401  (fixture)

CHAT = "c000000000001"
OTHER = "c000000000002"
CHART = {"type": "bar", "labels": ["May", "June"], "series": [{"name": "Sales", "values": [3, 5]}]}


@pytest.fixture
def store(home):
    return ArtifactStore(home)


def turn(parts, store, replies, *, private=False, chat=CHAT, **overrides):
    client = ScriptedClient(replies)
    team = make_team(parts, client, **overrides)
    team.artifacts = ChatArtifacts(store, chat)
    run = Run(chat)
    run.private = private
    run_turn(team, run, [], "make it", lambda *_: None, artifacts=artifacts_note(store.list(chat)))
    return run, client


def test_the_lead_makes_changes_and_reads(parts, store):
    run, client = turn(parts, store, [
        tool_call("make_artifact", title="Counter", kind="page", content="<h1>One</h1>"),
        tool_call("change_artifact", id="a1", old_text="One", new_text="Two"),
        tool_call("read_artifact"),
        answer("Done."),
    ])
    assert run.final == "Done."
    shown = [event for event in run.events if event["type"] == "artifact"]
    assert [(event["id"], event["version"], event["artifact_kind"]) for event in shown] == [("a1", 1, "page"), ("a1", 1, "page")]
    assert store.get(CHAT, "a1")[1]["content"] == "<h1>Two</h1>"
    assert "UNTRUSTED" in client.calls[-1]["messages"][-1]["content"]


def test_one_request_is_one_version_however_many_steps(parts, store):
    turn(parts, store, [tool_call("make_artifact", title="Counter", kind="page", content="<h1>One</h1><p>a</p>"), answer("ok")])
    step = lambda old, new: tool_call("change_artifact", id="a1", old_text=old, new_text=new)  # noqa: E731
    turn(parts, store, [step("One", "Two"), step("<p>a</p>", "<p>b</p>"), answer("ok")])
    assert store.list(CHAT)[0]["version"] == 2
    assert store.get(CHAT, "a1", 1)[1]["content"] == "<h1>One</h1><p>a</p>" and store.get(CHAT, "a1", 2)[1]["content"] == "<h1>Two</h1><p>b</p>"
    store.restore(CHAT, "a1", 1)  # what the person put back is theirs, not part of the next request
    turn(parts, store, [step("One", "Three"), answer("ok")])
    assert store.list(CHAT)[0]["version"] == 4 and "Three" not in store.get(CHAT, "a1", 3)[1]["content"]


def test_the_model_is_told_when_a_page_only_seems_to_save(parts, store):
    call = ChatArtifacts(store, CHAT).call
    assert "Don't say that it saves" in call("make_artifact", {"title": "Plan", "kind": "page", "content": "<script>localStorage.setItem('a',1)</script>"}, 9000)[0]["not_saved"]
    assert "not_saved" not in call("make_artifact", {"title": "Clock", "kind": "page", "content": "<p>hi</p>"}, 9000)[0]


def test_next_message_names_the_artifacts_but_the_chat_keeps_only_the_words(parts, store):
    store.make(CHAT, "Budget", "chart", CHART)
    client = ScriptedClient([answer("ok")])
    team = make_team(parts, client)
    team.artifacts = ChatArtifacts(store, CHAT)
    saved = {}
    run_turn(team, Run(CHAT), [], "make it blue", lambda run, history: saved.update(history=history), artifacts=artifacts_note(store.list(CHAT)))
    assert "a1 'Budget'" in client.calls[0]["messages"][-1]["content"]
    assert saved["history"][0]["content"] == "make it blue"


def test_only_the_lead_has_the_tools_and_not_in_tests(parts, store):
    team = make_team(parts, ScriptedClient([]))
    names = lambda role: {tool["function"]["name"] for tool in team.tools(role)}  # noqa: E731
    assert "make_artifact" not in names("lead")
    team.artifacts = ChatArtifacts(store, CHAT)
    assert {"make_artifact", "change_artifact", "read_artifact"} <= names("lead")
    assert not any("artifact" in name for role in ("explorer", "coder", "reviewer") for name in names(role))
    assert "make_artifact" in {tool["function"]["name"] for tool in team.tools("lead", private=True)}
    team.read_only = True
    assert "make_artifact" not in names("lead")


def test_one_chat_cannot_reach_anothers(parts, store):
    store.make(OTHER, "Secret plan", "document", "hidden words")
    run, client = turn(parts, store, [tool_call("read_artifact", id="a1"), tool_call("change_artifact", id="Secret plan", old_text="hidden", new_text="x"), answer("no")])
    said = json.dumps(client.calls[-1]["messages"])
    assert "hidden words" not in said and "no artifact in this chat" in said
    assert store.get(OTHER, "a1")[1]["content"] == "hidden words"


def test_a_private_chat_may_make_one(parts, store):
    run, _ = turn(parts, store, [tool_call("make_artifact", title="T", kind="document", content="x"), answer("ok")], private=True)
    assert store.list(CHAT)[0]["title"] == "T"


def test_on_a_phone_the_model_is_told_where_it_is(parts, store):
    team = make_team(parts, ScriptedClient([]))
    team.artifacts = ChatArtifacts(store, CHAT)
    run = Run(CHAT)
    run.away = True
    said = team.dispatch("lead", {"id": "1", "name": "make_artifact", "arguments": {"title": "T", "kind": "document", "content": "x"}}, run, "lead")
    assert "phone can't show it" in said


def test_same_title_is_a_new_version_and_old_ones_come_back(store):
    store.make(CHAT, "Page", "page", "<p>1</p>")
    assert store.make(CHAT, " page ", "page", "<p>2</p>")["version"] == 2
    assert store.make(CHAT, "Page", "document", "words")["id"] == "a2"
    back = store.restore(CHAT, "a1", 1)
    assert back["version"] == 3 and store.get(CHAT, "a1")[1]["content"] == "<p>1</p>" and store.get(CHAT, "a1", 2)[1]["content"] == "<p>2</p>"
    assert store.restore(CHAT, "a1", 3)["version"] == 3
    with pytest.raises(KeyError):
        store.restore(CHAT, "a1", 9)


def test_changes_that_do_not_fit_are_refused_and_change_nothing(store):
    store.make(CHAT, "Page", "page", "<body><p>a</p><p>a</p></body>")
    for old, new, words in [("zzz", "b", "not found"), ("<p>a</p>", "b", "2 times"), ("", " ", "new_text to add")]:
        with pytest.raises(ArtifactError, match=words):
            store.change(CHAT, "a1", old, new)
    assert store.list(CHAT)[0]["version"] == 1
    store.change(CHAT, "", "", "<p>end</p>")
    assert store.get(CHAT, "a1")[1]["content"].endswith("<p>end</p>\n</body>")
    store.make(CHAT, "Chart", "chart", CHART)
    with pytest.raises(ArtifactError, match="data"):
        store.change(CHAT, "a2", '"values"', "values")


@pytest.mark.parametrize("bad, words", [
    ({"labels": ["a"]}, "series"), ({**CHART, "type": "pie"}, "bar or line"),
    ({**CHART, "labels": ["a"]}, "must match"), ({**CHART, "series": [{"name": "x", "values": ["many", 2]}]}, "not a number"),
    ({**CHART, "series": [{"name": "x", "values": [None, None]}]}, "no values"), ({**CHART, "series": [{"name": "x", "values": [float("nan"), 1]}]}, "plain numbers"),
])
def test_bad_chart_data_says_what_to_fix(bad, words):
    with pytest.raises(ArtifactError, match=words):
        clean_chart(bad)


def test_charts_draw_every_shape_of_data():
    for values in ([0, 0], [-5, 3], [-5, -9], [1_250_000, 3], [0.001, 0.002], ["1,200", "$5"], [None, 4], [101, 102]):
        for kind in ("bar", "line"):
            for theme in ("light", "gray", "dark"):
                page = chart_html("T", clean_chart({**CHART, "type": kind, "series": [{"name": "x", "values": values}]}), theme)
                assert "nan" not in page and "inf" not in page.lower().replace("info", "")


def test_documents_and_charts_never_pass_on_html():
    nasty = '<img src=x onerror=alert(1)><script>alert(1)</script>"\'>'
    for text in (nasty, f"# {nasty}", f"- {nasty}", f"|a|b|\n|-|-|\n|{nasty}|x|", f"```\n{nasty}\n```", f"> {nasty}", f"**{nasty}** `{nasty}`", f"[{nasty}](https://x.test/\"onclick=)"):
        made = document_html(text)
        assert "<img" not in made and "<script" not in made
    chart = clean_chart({**CHART, "labels": [nasty, "b"], "unit": nasty[:20], "note": nasty, "series": [{"name": nasty, "values": [1, 2]}]})
    made = chart_html(nasty, chart)
    assert "<img" not in made and made.count("<script") == 1 and 'onerror=alert(1)">' not in made


def test_document_markdown():
    made = document_html("# Hi\n\nOne *two* **three**\nfour\n\n- a\n  - b\n- c\n\n1. x\n2. y\n\n|a|b|\n|---|:-:|\n|1|2|\n\n---\n- [x] done\n#hashtag 5 * 3 * 2")
    assert "<h1>Hi</h1>" in made and "<em>two</em> <strong>three</strong><br>four" in made
    assert "<ul><li>a<ul><li>b</li></ul></li><li>c</li></ul>" in made and "<ol><li>x</li><li>y</li></ol>" in made
    assert "<th>a</th><th>b</th>" in made and "<td>1</td>" in made and "<hr>" in made and "☑ done" in made and "5 * 3 * 2" in made
    for odd in ("", "#", ">", "|", "| a |", "-", "```", "1.", "* * *", "  - deep\n- shallow\n1. n"):
        document_html(odd)  # must end


def test_pages_that_need_the_internet_are_reported_to_the_model(parts, store):
    page = '<script src="https://cdn.test/x.js"></script><a href="https://fine.test">x</a>'
    assert outside_links(page) == ["https://cdn.test/x.js"]
    _, client = turn(parts, store, [tool_call("make_artifact", title="P", kind="page", content=page), answer("ok")])
    assert "can't load" in client.calls[-1]["messages"][-1]["content"]


def test_a_call_cut_off_part_way_says_how_to_go_on(parts, store):
    cut = {"content": "", "tool_calls": [{"id": "1", "name": "make_artifact", "arguments": '{"title": "x", "content": "' + "y" * 3000}], "usage": {}}
    _, client = turn(parts, store, [cut, answer("ok")])
    assert "shorter first version" in client.calls[-1]["messages"][-1]["content"] and not store.list(CHAT)


def test_page_shape_is_kept():
    made = page_html("<!DOCTYPE html>\n<html><body>x</body></html>")
    assert made.lower().count("<!doctype") == 1 and made.endswith("<html><body>x</body></html>") and made.count("\n") == 1


def test_a_chats_artifacts_go_only_when_the_chat_is_gone_for_good(home, store):
    for chat in (CHAT, OTHER, "c000000000003"):
        store.make(chat, "T", "document", "x")
    (home / "conversations" / "trash").mkdir(parents=True)
    (home / "conversations" / f"{CHAT}.json").write_text("{}")
    (home / "conversations" / "trash" / f"{OTHER}.json").write_text("{}")
    ArtifactStore(home)
    assert store.list("c000000000003")  # just changed: kept for now
    old = time.time() - 40 * 86400
    for chat in (CHAT, OTHER, "c000000000003"):
        os.utime(home / "artifacts" / chat, (old, old))
    ArtifactStore(home)
    assert store.list(CHAT) and store.list(OTHER) and not store.list("c000000000003")


# ---- through the app --------------------------------------------------------------------
def fetch(url, host=None):
    address, _, path = url.removeprefix("http://").partition("/")
    connection = http.client.HTTPConnection(address, timeout=10)
    connection.request("GET", "/" + path, headers={"Host": host or address})
    response = connection.getresponse()
    data = response.read().decode()
    connection.close()
    return response.status, data, dict(response.getheaders())


@pytest.fixture
def chat(app):  # noqa: F811
    server, services, _ = app
    made = json.loads(request(server, "POST", "/api/conversations", {})[1])["id"]
    services.artifacts.make(made, "My page: one", "page", "<h1>Hello</h1>")
    return made


def test_view_gives_a_walled_address(app, chat):  # noqa: F811
    server, services, _ = app
    where = f"/api/conversations/{chat}/artifacts"
    assert request(server, "POST", f"{where}/a1/view", {}, token=False)[0] == 403
    view = json.loads(request(server, "POST", f"{where}/a1/view", {})[1])
    assert view["source"] == "<h1>Hello</h1>" and view["showing"] == 1
    status, page, headers = fetch(view["url"])
    assert status == 200 and "<h1>Hello</h1>" in page and server.token not in page
    rules = headers["Content-Security-Policy"]
    for rule in ("sandbox allow-scripts allow-forms;", "default-src 'none'", "connect-src 'none'", "frame-src 'none'", "form-action 'none'", f"frame-ancestors http://127.0.0.1:{server.port}"):
        assert rule in rules
    assert "allow-same-origin" not in rules
    assert headers["Connection-Allowlist"] == "();webrtc=block" and headers["Origin-Agent-Cluster"] == "?1"
    assert fetch(view["url"], host="evil.test")[0] == 403
    assert fetch(services.artifact_pages.origin + "/api/state")[0] == 404
    assert request(server, "GET", "/" + view["url"].rsplit("/", 1)[1])[0] == 404  # not on the app's own address
    assert f"frame-src {services.artifact_pages.origin}" in request(server, "GET", "/")[2]["Content-Security-Policy"]
    assert "frame-src" not in request(server, "GET", "/assist.html")[2]["Content-Security-Policy"]


def test_bad_ids_and_versions(app, chat):  # noqa: F811
    server, *_ = app
    where = f"/api/conversations/{chat}/artifacts"
    assert request(server, "POST", f"{where}/a9/view", {})[0] == 404
    assert request(server, "POST", f"{where}/a1/view", {"version": 7})[0] == 404
    assert request(server, "POST", f"{where}/a1/view", {"version": "x"})[0] == 400
    assert request(server, "POST", f"{where}/a1/restore", {})[0] == 400
    assert request(server, "POST", f"/api/conversations/{OTHER}/artifacts/a1/view", {})[0] == 404


def test_locked_means_no_artifacts(app, chat):  # noqa: F811
    server, services, _ = app
    where = f"/api/conversations/{chat}/artifacts"
    url = json.loads(request(server, "POST", f"{where}/a1/view", {})[1])["url"]
    services.guard.turn_on("1234")
    services.guard.lock()
    assert request(server, "GET", where)[0] == 423
    for what in ("view", "restore", "save"):
        assert request(server, "POST", f"{where}/a1/{what}", {"version": 1})[0] == 423
    assert fetch(url)[0] == 423


def test_save_never_overwrites_and_keeps_private_chats_here(app, chat, workspace):  # noqa: F811
    server, services, _ = app
    where = f"/api/conversations/{chat}/artifacts/a1/save"
    read = json.loads(request(server, "POST", "/api/folders", {"path": str(workspace), "mode": "read"})[1])
    assert request(server, "POST", where, {"folder_id": read["id"]})[0] == 400
    services.folders.remove(read["id"])
    folder = json.loads(request(server, "POST", "/api/folders", {"path": str(workspace), "mode": "draft"})[1])
    for name in ("My page one.html", "My page one (2).html"):
        status, data, _ = request(server, "POST", where, {"folder_id": folder["id"]})
        assert status == 200 and json.loads(data)["path"].endswith(name)
    saved = (workspace / "AI drafts" / "My page one.html").read_text(encoding="utf-8")
    assert "Content-Security-Policy" in saved and "connect-src 'none'" in saved and "<h1>Hello</h1>" in saved
    services.conversations.save_turn(chat, {"user": "x"}, [], private=True)
    assert request(server, "POST", where, {"folder_id": folder["id"]})[0] == 400


def test_a_whole_turn_keeps_the_card_and_logs_no_contents(app):  # noqa: F811
    server, services, holder = app
    holder["client"] = ScriptedClient([tool_call("make_artifact", title="Quarter", kind="chart", chart=CHART), answer("Here it is.")])
    services.engine.state, services.engine.mode, services.engine.external_url = "ready", "external", "http://127.0.0.1:9"
    chat = json.loads(request(server, "POST", "/api/conversations", {})[1])["id"]
    run_id = json.loads(request(server, "POST", f"/api/conversations/{chat}/messages", {"text": "chart please"})[1])["run_id"]
    deadline = time.monotonic() + 30
    while not services.runs[run_id].done and time.monotonic() < deadline:
        time.sleep(0.02)
    saved = json.loads(request(server, "GET", f"/api/conversations/{chat}")[1])
    assert [event["id"] for event in saved["turns"][0]["events"] if event["type"] == "artifact"] == ["a1"]
    assert "Sales" not in json.dumps(services.audit.tail())


def test_document_saves_as_markdown():
    assert file_for({"title": 'a/b: "c"', "kind": "document"}, "# x") == ("a b c.md", "# x")
