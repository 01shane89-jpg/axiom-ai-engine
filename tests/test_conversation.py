"""Conversation mode: streamed answers, spoken-style answers, settings, and the
in-window speech detector (vad.js, checked with Node when it is installed)."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib import resources

import pytest

from axiom_ai_engine.agents import VOICE_NOTE, VOICE_RULES, DraftStream, Run, run_turn
from axiom_ai_engine.config import DEFAULT_SETTINGS, SettingsError, validate_settings
from axiom_ai_engine.llm import ChatClient, LLMError
from conftest import ScriptedClient, answer, make_team, tool_call
from test_server import app, request  # noqa: F401  (fixture)


def _sse(*chunks: dict | str) -> bytes:
    lines = []
    for chunk in chunks:
        lines.append(f"data: {chunk if isinstance(chunk, str) else json.dumps(chunk)}\n\n")
    return "".join(lines).encode()


class StreamingModel(BaseHTTPRequestHandler):
    body = b""
    seen: list = []

    def log_message(self, *args):
        return

    def do_POST(self):
        StreamingModel.seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(StreamingModel.body)


@pytest.fixture
def model_server():
    server = HTTPServer(("127.0.0.1", 0), StreamingModel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    StreamingModel.seen = []
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_streamed_text_arrives_in_pieces(model_server):
    StreamingModel.body = _sse(
        {"choices": [{"delta": {"role": "assistant"}}]},
        {"choices": [{"delta": {"content": "Hello. "}}]},
        {"choices": [{"delta": {"content": "It is sunny."}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"completion_tokens": 6}},
        "[DONE]",
    )
    pieces: list[str] = []
    reply = ChatClient(model_server).chat([{"role": "user", "content": "hi"}], on_text=pieces.append)
    assert pieces == ["Hello. ", "It is sunny."]
    assert reply == {"content": "Hello. It is sunny.", "tool_calls": [], "usage": {"completion_tokens": 6}, "timings": {}, "cut_off": False}
    assert StreamingModel.seen[0]["stream"] is True


def test_streamed_tool_calls_are_joined(model_server):
    StreamingModel.body = _sse(
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call_1", "function": {"name": "list_", "arguments": ""}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "folder", "arguments": "{\"folder_id\":"}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": " \"f1\"}"}}]}}]},
        "[DONE]",
    )
    reply = ChatClient(model_server).chat([{"role": "user", "content": "hi"}], on_text=lambda piece: None)
    assert reply["content"] == ""
    assert reply["tool_calls"] == [{"id": "call_1", "name": "list_folder", "arguments": "{\"folder_id\": \"f1\"}"}]


def test_stream_errors_are_reported(model_server):
    StreamingModel.body = _sse({"error": {"message": "context full"}})
    with pytest.raises(LLMError, match="context full"):
        ChatClient(model_server).chat([{"role": "user", "content": "hi"}], on_text=lambda piece: None)
    StreamingModel.body = b"data: {not json\n\n"
    with pytest.raises(LLMError, match="isn't JSON"):
        ChatClient(model_server).chat([{"role": "user", "content": "hi"}], on_text=lambda piece: None)


def test_stream_cut_off_before_any_text_is_an_error(model_server):
    StreamingModel.body = _sse({"choices": [{"delta": {"reasoning_content": "hmm"}}]}, {"choices": [{"delta": {}, "finish_reason": "length"}]}, "[DONE]")
    with pytest.raises(LLMError, match="whole answer length"):
        ChatClient(model_server, max_tokens=64).chat([{"role": "user", "content": "hi"}], on_text=lambda piece: None)
    assert StreamingModel.seen[0]["chat_template_kwargs"] == {"enable_thinking": False}


def test_draft_events_show_the_answer_while_it_is_written(parts):
    client = ScriptedClient([answer("First sentence. Second sentence.")])
    team = make_team(parts, client)
    run = Run("c000000000001")
    run_turn(team, run, [], "hi", lambda finished, history: None)
    drafts = [event["text"] for event in run.events if event["type"] == "draft"]
    assert drafts and drafts[-1].strip() == "First sentence. Second sentence."
    assert all(later.startswith(earlier) for earlier, later in zip(drafts, drafts[1:]))
    types = [event["type"] for event in run.events]
    assert types.index("draft") < types.index("final")
    assert run.final == "First sentence. Second sentence."


def test_text_before_a_tool_call_is_cleared(parts, workspace):
    registry = parts[0]
    folder = registry.add(str(workspace), "read")
    folder_id = folder.id
    first = tool_call("list_folder", folder_id=folder_id, path=".")
    first["content"] = "Let me look."
    client = ScriptedClient([first, answer("Two files.")])
    run = Run("c000000000001")
    run_turn(make_team(parts, client), run, [], "what's there?", lambda finished, history: None)
    types = [event["type"] for event in run.events]
    assert "draft_cleared" in types
    assert types.index("draft_cleared") < types.index("final")
    assert run.final == "Two files."


def test_draft_stream_sends_at_sentence_ends_and_not_too_often():
    run = Run("c000000000001")
    draft = DraftStream(run, "lead")
    draft.last = time.monotonic()  # as if it had just sent
    for piece in ["One", " two", " three"]:
        draft.add(piece)
    assert not [event for event in run.events if event["type"] == "draft"]
    draft.add(".")
    assert [event["text"] for event in run.events if event["type"] == "draft"] == ["One two three."]
    draft.finish(cleared=False)
    assert len([event for event in run.events if event["type"] == "draft"]) == 1  # nothing new to send


def test_voice_turns_ask_for_short_spoken_answers(parts):
    client = ScriptedClient([answer("Sure."), answer("Sure.")])
    team = make_team(parts, client)
    run_turn(team, Run("c000000000001"), [], "hi", lambda finished, history: None, voice=True)
    run_turn(team, Run("c000000000001"), [], "hi", lambda finished, history: None)
    assert client.calls[0]["messages"][0]["content"].endswith(VOICE_RULES)
    assert client.calls[0]["messages"][-1]["content"] == "hi" + VOICE_NOTE
    assert VOICE_RULES not in client.calls[1]["messages"][0]["content"]
    assert client.calls[1]["messages"][-1]["content"] == "hi"


def test_the_voice_note_is_not_saved_in_the_conversation(parts):
    saved = {}
    run_turn(make_team(parts, ScriptedClient([answer("Sure.")])), Run("c000000000001"), [], "hi", lambda finished, history: saved.update(history=history), voice=True)
    assert saved["history"][0] == {"role": "user", "content": "hi"}


def test_warm_prepares_each_audio_size_and_reads_the_chat_ahead(app, monkeypatch):  # noqa: F811
    server, services, holder = app
    heard = []
    monkeypatch.setattr(services.stt, "ensure_started", lambda settings: None)
    monkeypatch.setattr(services.stt, "transcribe", lambda audio, settings, **kw: heard.append((len(audio), kw.get("audio_ctx"))) or {"text": "", "seconds": 0.6})
    assert request(server, "POST", "/api/voice/warm", {})[0] == 200
    assert [size for _length, size in heard] == [512, 768, 0] and heard[0][0] < 40_000
    services.settings.update({"voice_fast_stt": False})
    heard.clear()
    assert request(server, "POST", "/api/voice/warm", {})[0] == 200
    assert [size for _length, size in heard] == [0]

    # With a chat open and the engine ready, the model reads the chat ahead of time.
    primed = []

    class Primer(ScriptedClient):
        def prime(self, messages, tools=None):
            primed.append((messages, [tool["function"]["name"] for tool in tools or []]))

    holder["client"] = Primer([])
    services.engine.state = "ready"
    services.engine.mode = "external"
    services.engine.external_url = "http://127.0.0.1:9"
    chat = services.conversations.create()
    services.conversations.save_turn(chat["id"], {"user": "hi", "final": "hello"}, [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}])
    thread = services.prime_chat(chat["id"])
    thread.join(5)
    messages, tools = primed[0]
    assert messages[0]["content"].endswith(VOICE_RULES) and messages[1:3] == [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]
    assert "remember" in tools
    # The real spoken turn starts with exactly the same instructions, so the cache fits.
    holder["client"] = ScriptedClient([answer("ok")])
    run_id = json.loads(request(server, "POST", f"/api/conversations/{chat['id']}/messages", {"text": "next", "voice": True})[1])["run_id"]
    for _ in range(50):
        if json.loads(request(server, "GET", f"/api/runs/{run_id}/events?after=0&wait=1")[1])["done"]:
            break
    assert holder["client"].calls[0]["messages"][:3] == messages[:3]
    assert holder["client"].calls[0]["tools"] == tools
    assert services.prime_chat("c000000000000") is None


def test_short_recordings_use_a_smaller_audio_window():
    from axiom_ai_engine.voice import audio_context
    assert audio_context(3.0, True) == 512
    assert audio_context(12.0, True) == 768
    assert audio_context(20.0, True) == 0
    assert audio_context(3.0, False) == 0


def test_voice_flag_reaches_the_turn_through_the_api(app):  # noqa: F811
    server, services, holder = app
    holder["client"] = ScriptedClient([answer("Hi.")])
    services.engine.state = "ready"
    services.engine.mode = "external"
    services.engine.external_url = "http://127.0.0.1:9"
    conversation = json.loads(request(server, "POST", "/api/conversations", {})[1])
    run_id = json.loads(request(server, "POST", f"/api/conversations/{conversation['id']}/messages", {"text": "hello", "voice": True})[1])["run_id"]
    for _ in range(50):
        if json.loads(request(server, "GET", f"/api/runs/{run_id}/events?after=0&wait=1")[1])["done"]:
            break
        time.sleep(0.05)
    assert holder["client"].calls[0]["messages"][0]["content"].endswith(VOICE_RULES)
    # Only the true boolean turns it on.
    holder["client"] = ScriptedClient([answer("Hi.")])
    time.sleep(0.2)
    run_id = json.loads(request(server, "POST", f"/api/conversations/{conversation['id']}/messages", {"text": "hello", "voice": "yes"})[1])["run_id"]
    for _ in range(50):
        if json.loads(request(server, "GET", f"/api/runs/{run_id}/events?after=0&wait=1")[1])["done"]:
            break
    assert VOICE_RULES not in holder["client"].calls[0]["messages"][0]["content"]


def test_warm_loads_her_voice_too(app, monkeypatch):  # noqa: F811
    server, services = app[0], app[1]
    loaded = threading.Event()
    monkeypatch.setattr(services.stt, "ensure_started", lambda settings: None)
    monkeypatch.setattr(services.stt, "transcribe", lambda *args, **kwargs: {"text": "", "seconds": 0.6})
    monkeypatch.setattr(services.tts, "synthesize", lambda text, settings, language=None: loaded.set() or b"")
    services.settings.update({"voice_tts": "kokoro"})
    assert request(server, "POST", "/api/voice/warm", {})[0] == 200
    assert loaded.wait(5)


def test_warm_needs_speech_setup(app):  # noqa: F811
    server, *_ = app
    status, data, _ = request(server, "POST", "/api/voice/warm", {})
    assert status == 400


def test_vad_script_is_served(app):  # noqa: F811
    server, *_ = app
    status, data, headers = request(server, "GET", "/vad.js", token=False)
    assert status == 200 and b"class SpeechDetector" in data and headers["Content-Type"].startswith("text/javascript")
    page = request(server, "GET", "/", token=False)[1]
    assert page.index(b"/vad.js") < page.index(b"/app.js")


def test_conversation_settings_are_checked():
    good = validate_settings({**DEFAULT_SETTINGS, "voice_conversation_pause": "1.5", "voice_barge_in": False})
    assert good["voice_conversation_pause"] == 1.5 and good["voice_barge_in"] is False
    assert validate_settings({})["voice_conversation_pause"] == 0.8
    for bad in ({"voice_conversation_pause": 0.1}, {"voice_conversation_pause": 9}, {"voice_conversation_pause": "soon"}, {"voice_barge_in": "yes"}):
        with pytest.raises(SettingsError):
            validate_settings({**DEFAULT_SETTINGS, **bad})


NODE_CHECK = r"""
const { SpeechDetector, likelyNoise, isStopPhrase, takeSentences } = require(process.argv[2]);
const rate = 16000, n = 640;  // 40 ms frames
const frame = (amp) => { const f = new Float32Array(n); for (let i = 0; i < n; i++) f[i] = amp * Math.sin(i / 3); return f; };
const out = {};
const d = new SpeechDetector({ pauseMs: 800 });
const events = [];
const feed = (amp, count) => { for (let i = 0; i < count; i++) { const r = d.push(frame(amp), rate); if (r) events.push(r); } };
feed(0.003, 25);           // 1 s of room noise
feed(0.2, 30);             // 1.2 s of talking
feed(0.003, 25);           // 1 s pause
out.events = events.map((e) => e.event);
out.speechMs = events[1] && events[1].speechMs;
out.seconds = events[1] && events[1].frames.length * n / rate;
const d2 = new SpeechDetector({ pauseMs: 800 });
const clicks = [];
const keep = (r) => { if (r) clicks.push(r.event); };
for (let i = 0; i < 3; i++) keep(d2.push(frame(0.2), rate));   // a short click
for (let i = 0; i < 30; i++) keep(d2.push(frame(0.003), rate));
out.click = clicks.slice();
for (let i = 0; i < 7; i++) keep(d2.push(frame(0.2), rate));   // a quick "ya"
for (let i = 0; i < 30; i++) keep(d2.push(frame(0.003), rate));
out.quick = clicks.slice(1);
// A fan starts up (even sound), then one sentence over it, words with short dips between them.
const fan = new SpeechDetector({ pauseMs: 800 });
const heard = [];
const over = (amp, count) => { for (let i = 0; i < count; i++) { const r = fan.push(frame(amp), rate); if (r) heard.push([r.event, r.frames ? r.frames.length : 0]); } };
over(0.003, 25);
over(0.04, 100);           // 4 s of fan alone
out.fanAlone = heard.slice();
for (let i = 0; i < 6; i++) { over(0.2, 8); over(0.04, 3); }
over(0.04, 40);
out.fanThenTalk = heard.slice(out.fanAlone.length);
// A long sentence in a quiet room is still talk: it dips between words.
const long = new SpeechDetector({ pauseMs: 800 }), longEvents = [];
for (let w = 0; w < 20; w++) for (let i = 0; i < 11; i++) { const r = long.push(frame(i < 8 ? 0.2 : 0.004), rate); if (r) longEvents.push(r.event); }
out.long = [longEvents, long.speaking];
out.overHer = [0.004, 0.03].map((floor) => Math.round(SpeechDetector.overHer(floor) * 1000));
out.noise = [likelyNoise("Thank you.", 900), likelyNoise("Thank you.", 2500), likelyNoise("", 3000), likelyNoise("What's the weather?", 900)];
out.stop = [isStopPhrase("Stop listening."), isStopPhrase("Please stop listening to the radio")];
out.sentences = takeSentences("It rained. Then it stopped! And then");
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
def test_speech_detector_hears_start_and_end(tmp_path):
    script = tmp_path / "check.js"
    script.write_text(NODE_CHECK, encoding="utf-8")
    vad = tmp_path / "vad.js"
    vad.write_bytes(resources.files("axiom_ai_engine").joinpath("ui", "vad.js").read_bytes())
    result = subprocess.run(["node", str(script), str(vad)], capture_output=True, text=True, timeout=60, check=True)
    out = json.loads(result.stdout)
    assert out["events"] == ["start", "end"]
    assert 1100 <= out["speechMs"] <= 1300
    # Lead-in + speech + a little of the pause, not the whole second of quiet.
    assert 1.3 <= out["seconds"] <= 1.8
    assert out["click"] == ["start"]  # too short to send: no "end"
    # The fan starts a stretch, is taken for what it is, and the sentence over it still ends.
    assert out["fanAlone"] == [["start", 0]]
    assert [event for event, _ in out["fanThenTalk"]] == ["start", "end"]
    assert 1.8 <= out["fanThenTalk"][1][1] * 0.04 <= 3.2
    assert out["long"] == [["start"], True]
    assert out["overHer"] == [50, 100]
    assert out["quick"] == ["start", "end"]
    assert out["noise"] == [True, False, True, False]
    assert out["stop"] == [True, False]
    assert out["sentences"] == [["It rained.", "Then it stopped!"], " And then"]


def test_chat_is_saved_before_the_turn_says_done(parts):
    # The next message may come the moment "done" arrives and reads the chat file, so the save comes first
    # (a Windows CI run read the file while it was still being written).
    client = ScriptedClient([answer("Hello.")])
    run = Run("c000000000001")
    seen = []

    def save(finished, history):
        seen.append((finished.done, [event["type"] for event in finished.events]))
        raise OSError("disk full")  # a failed save must still end the turn

    with pytest.raises(OSError):
        run_turn(make_team(parts, client), run, [], "hi", save)
    assert seen and seen[0][0] is False and "done" not in seen[0][1]
    assert run.done and run.events[-1]["type"] == "done"


def test_spoken_turns_follow_the_language_of_the_latest_message():
    # Language slips across turns: the latest message decides, never her own earlier replies.
    assert "same language as this message" in VOICE_NOTE
    assert "latest message only" in VOICE_RULES and "earlier replies" in VOICE_RULES


def test_a_playbook_note_for_an_exact_message_comes_last_and_is_not_saved(parts):
    saved = {}
    client = ScriptedClient([answer("Your strongest answer was the beach story.")])
    run_turn(make_team(parts, client), Run("c000000000001"), [], "tes selesai", lambda finished, history: saved.update(history=history), voice=True, language="id", exact_note="The test is over. Give the feedback in English now.")
    sent = client.calls[0]["messages"][-1]["content"]
    assert sent.startswith("tes selesai") and sent.endswith("this comes before its other steps: The test is over. Give the feedback in English now.)")
    assert saved["history"][0] == {"role": "user", "content": "tes selesai"}


TURN_CHECK = r"""
const assert = require("assert");
const { SpeechDetector, TurnWatch, soundsUnfinished } = require(process.argv[2]);
const rate = 16000, n = 640;  // 40 ms frames
const frame = (amp) => { const f = new Float32Array(n); for (let i = 0; i < n; i++) f[i] = amp * Math.sin(i / 3); return f; };
const settle = () => new Promise((resolve) => setTimeout(resolve, 5));

for (const text of ["The total is 4,512.", "It is forty five.", "38 Sierra Mike Bravo", "Totalnya dua ratus.", "Nomornya nol delapan satu", "Sam.", "I want to go and", "Saya mau pergi karena", "First,", "So...", "", "Can you find the report about?", "Let me think.", "Okay, let me see.", "Kalau begitu.", "Tolong carikan laporan tentang."]) assert(soundsUnfinished(text), text);
for (const text of ["What's the weather in Tokyo?", "Open the report please.", "Selamat pagi, apa kabar?", "Let me think about it tomorrow", "There were 12 people in the room"]) assert(!soundsUnfinished(text), text);

// Talks, pauses, and lets the test say what the model and the speech engine answer.
async function scene({ done = true, text = "Open the report please.", pauses, live = () => true, judge, slow }) {
  const detector = new SpeechDetector({ pauseMs: 800, checkMs: 300 });
  const log = { early: [], ends: 0, reused: 0, judged: 0, heard: 0 };
  let release; const gate = slow ? new Promise((resolve) => { release = resolve; }) : null;
  const watch = new TurnWatch({ detector, live,
    judge: judge || (async () => { log.judged++; return { done }; }),
    hear: async () => { log.heard++; if (gate) await gate; return text; },
    finished: (words) => log.early.push(words) });
  const feed = async (amp, count) => {
    for (let i = 0; i < count; i++) {
      const r = detector.push(frame(amp), rate);
      if (r && r.event === "pause") { watch.paused(r); await settle(); }
      if (r && r.event === "end") { log.ends++; if (watch.words(r.pauseId)) log.reused++; }
    }
  };
  await feed(0.003, 25);
  for (const quiet of pauses) { await feed(0.2, 30); await feed(0.003, quiet); }
  if (release) { release(); await settle(); }
  return log;
}
(async () => {
  let log = await scene({ pauses: [10] });  // 0.4 s of quiet is enough when it is clearly the end
  assert.deepEqual([log.early.length, log.ends], [1, 0]);
  log = await scene({ pauses: [25] });      // sent once, not again by the ordinary pause
  assert.deepEqual([log.early.length, log.ends], [1, 0]);
  log = await scene({ done: false, pauses: [10, 25] });  // a pause for thought, then the real end
  assert.deepEqual([log.early.length, log.ends, log.judged, log.heard], [0, 1, 2, 0]);
  log = await scene({ text: "The number is four five two", pauses: [10] });  // a figure is never cut off early
  assert.deepEqual([log.early.length, log.ends], [0, 0]);
  log = await scene({ text: "The number is four five two", pauses: [25] });  // and is worked out only once
  assert.deepEqual([log.early.length, log.ends, log.reused, log.heard], [0, 1, 1, 1]);
  log = await scene({ slow: true, pauses: [10, 0] });    // talking again before the words are in cancels it
  assert.deepEqual([log.early.length, log.ends], [0, 0]);
  log = await scene({ judge: async () => { throw new Error("no model"); }, pauses: [25] });
  assert.deepEqual([log.early.length, log.ends, log.reused], [0, 1, 0]);
  log = await scene({ live: () => false, pauses: [10] });  // conversation ended or muted
  assert.equal(log.early.length, 0);
  const plain = new SpeechDetector({ pauseMs: 800 });      // off: no short pauses are reported
  const seen = [];
  for (const [amp, count] of [[0.003, 25], [0.2, 30], [0.003, 12], [0.2, 10], [0.003, 25]]) for (let i = 0; i < count; i++) { const r = plain.push(frame(amp), rate); if (r) seen.push(r.event); }
  assert.deepEqual(seen, ["start", "end"]);
})().catch((error) => { console.error(error); process.exit(1); });
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
def test_smart_turn_ends_early_only_when_it_is_safe(tmp_path):
    script = tmp_path / "check.js"
    script.write_text(TURN_CHECK, encoding="utf-8")
    vad = tmp_path / "vad.js"
    vad.write_bytes(resources.files("axiom_ai_engine").joinpath("ui", "vad.js").read_bytes())
    result = subprocess.run(["node", str(script), str(vad)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
