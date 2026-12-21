"""Chat memory: corrections the person makes (names, spellings) are kept and sent every turn."""

from __future__ import annotations

import json
import time

from axiom_ai_engine.agents import Run, memory_block
from axiom_ai_engine.store import MAX_MEMORY, ConversationStore, MemoryStore, add_fact, clean_memory
from axiom_ai_engine.voice import speech_hint
from conftest import ScriptedClient, answer, make_team, tool_call
from test_server import app, request  # noqa: F401  (fixture)


def ready(services):
    services.engine.state = "ready"
    services.engine.mode = "external"
    services.engine.external_url = "http://127.0.0.1:9"


def send(server, conversation_id, text):
    run_id = json.loads(request(server, "POST", f"/api/conversations/{conversation_id}/messages", {"text": text})[1])["run_id"]
    # Follow the events (after=seen) so each poll really waits; a fixed count of
    # after=0 polls returns at once and can run out on a slow runner.
    seen, deadline = 0, time.monotonic() + 30
    while time.monotonic() < deadline:
        reply = json.loads(request(server, "GET", f"/api/runs/{run_id}/events?after={seen}&wait=1")[1])
        if reply["done"]:
            return run_id
        seen += len(reply["events"])
    raise AssertionError("turn did not finish")


def test_a_correction_is_remembered_and_sent_on_every_later_turn(app):  # noqa: F811
    server, services, holder = app
    ready(services)
    chat = json.loads(request(server, "POST", "/api/conversations", {})[1])
    holder["client"] = ScriptedClient([
        tool_call("remember", fact="Kelsea is spelled K-E-L-S-E-A, not Kelsey.", scope="chat"),
        tool_call("remember", "2", fact="The person's name is Shane.", scope="always"),
        answer("Got it, Kelsea."),
    ])
    send(server, chat["id"], "It's Kelsea with an a, not Kelsey")
    assert "remember" in holder["client"].calls[0]["tools"]
    conversation = json.loads(request(server, "GET", f"/api/conversations/{chat['id']}")[1])
    assert conversation["memory"] == "- Kelsea is spelled K-E-L-S-E-A, not Kelsey."
    state = json.loads(request(server, "GET", "/api/state")[1])
    assert state["memory"] == "- The person's name is Shane."

    # The next turn carries both, in the lead's instructions.
    holder["client"] = ScriptedClient([answer("Kelsea wrote it.")])
    time.sleep(0.2)
    send(server, chat["id"], "who wrote the script?")
    system = holder["client"].calls[0]["messages"][0]["content"]
    assert "Kelsea is spelled K-E-L-S-E-A" in system and "The person's name is Shane." in system

    # A different chat gets the "always" fact but not this chat's.
    other = json.loads(request(server, "POST", "/api/conversations", {})[1])
    holder["client"] = ScriptedClient([answer("Hi Shane.")])
    send(server, other["id"], "hello")
    system = holder["client"].calls[0]["messages"][0]["content"]
    assert "The person's name is Shane." in system and "Kelsea" not in system

    # The activity log never holds the facts themselves.
    log = services.audit.path.read_text(encoding="utf-8") if hasattr(services.audit, "path") else ""
    assert "Kelsea" not in log


def test_memory_can_be_edited_by_the_person(app):  # noqa: F811
    server, services, holder = app
    chat = json.loads(request(server, "POST", "/api/conversations", {})[1])
    status, data, _ = request(server, "POST", f"/api/conversations/{chat['id']}/memory", {"text": "  Cenia  Castro \n\n- Hank "})
    assert status == 200 and json.loads(data)["memory"] == "Cenia Castro\n- Hank"
    status, data, _ = request(server, "POST", "/api/memory", {"text": "Shane"})
    assert status == 200 and json.loads(data)["memory"] == "Shane"
    assert request(server, "POST", "/api/conversations/c000000000000/memory", {"text": "x"})[0] == 404
    # Clearing works too.
    assert json.loads(request(server, "POST", "/api/memory", {"text": ""})[1])["memory"] == ""


def test_memory_stays_small_and_does_not_repeat(home):
    text = ""
    for number in range(200):
        text = add_fact(text, f"fact number {number} about something")
    assert len(text) <= MAX_MEMORY
    assert text.endswith("fact number 199 about something")  # newest kept, oldest let go
    once = add_fact("- Kelsea not Kelsey", "kelsea NOT kelsey")
    assert once == "- Kelsea not Kelsey"
    assert clean_memory(None) == ""
    store = MemoryStore(home)
    assert store.load() == ""
    store.add("Shane")
    assert store.load() == "- Shane"
    chats = ConversationStore(home)
    chat = chats.create()
    assert chats.memory(chat["id"]) == ""  # old chats have no memory field


def test_remember_refuses_empty_or_huge_facts(parts):
    saved = []
    client = ScriptedClient([tool_call("remember", fact=""), tool_call("remember", "2", fact="x" * 400), answer("ok")])
    team = make_team(parts, client)
    team.remember = lambda fact, scope: saved.append(fact) or add_fact("", fact)
    run = Run("c000000000000")
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}]
    team.run_loop("lead", messages, run, "lead")
    results = [message["content"] for message in messages if message["role"] == "tool"]
    assert all("error" in json.loads(result) for result in results)


def test_without_a_memory_store_there_is_no_remember_tool(parts):
    team = make_team(parts, ScriptedClient([]))
    assert "remember" not in [tool["function"]["name"] for tool in team.tools("lead")]
    assert "remember" not in [tool["function"]["name"] for tool in team.tools("explorer")]


def test_a_long_chat_lets_the_oldest_messages_go_but_keeps_the_newest(parts):
    client = ScriptedClient([answer("fine")])
    team = make_team(parts, client, context_size=4096, max_output_tokens=512)
    system = {"role": "system", "content": "rules" + memory_block("- Shane", "- Kelsea not Kelsey")}
    history = []
    for number in range(40):
        history.append({"role": "user", "content": f"question {number} " + "words " * 60})
        history.append({"role": "assistant", "content": f"answer {number} " + "words " * 60})
    messages = [system, *history, {"role": "user", "content": "latest question"}]
    run = Run("c000000000000")
    team.run_loop("lead", messages, run, "lead")
    sent = client.calls[0]["messages"]
    assert sent[0]["content"].endswith("In this chat:\n- Kelsea not Kelsey")
    assert sent[1]["role"] == "user"  # never starts in the middle of an exchange
    assert sent[-1]["content"] == "latest question"
    assert "question 39" in json.dumps(sent) and "question 0 " not in json.dumps(sent)
    assert sum(len(str(item["content"])) for item in sent) < 4096 * 0.7 * 3.5
    assert any(event["type"] == "note" and "oldest messages" in event.get("text", "") for event in run.events)


def test_remembered_names_help_speech_recognition(app, monkeypatch):  # noqa: F811
    server, services, holder = app
    seen = {}

    def fake(audio, settings, *, prompt=""):
        seen["prompt"] = prompt
        return {"text": "Kelsea", "seconds": 1.0, "took": 0.1}

    monkeypatch.setattr(services.stt, "transcribe", fake)
    services.memory.save("- Shane Summers")
    chat = json.loads(request(server, "POST", "/api/conversations", {})[1])
    services.conversations.set_memory(chat["id"], "- Kelsea, not Kelsey")
    from test_voice import make_wav
    import http.client
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    connection.request("POST", f"/api/voice/transcribe?conversation={chat['id']}", body=make_wav(), headers={"X-Axiom-Token": server.token, "Content-Type": "audio/wav", "Host": f"127.0.0.1:{server.port}"})
    assert connection.getresponse().status == 200
    assert "Shane Summers" in seen["prompt"] and "Kelsea, not Kelsey" in seen["prompt"]
    # The hint whisper gets is plain words, newest facts first to be kept.
    assert speech_hint("- one\n- two") == "one two"
    assert len(speech_hint("\n".join(f"- fact {n} " + "x" * 50 for n in range(40)))) <= 600
    assert speech_hint("") == ""

