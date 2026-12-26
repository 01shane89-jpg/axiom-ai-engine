from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from axiom_ai_engine.llm import ChatClient, LLMError


class FakeModelServer(BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *args):
        return

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeModelServer.seen.append(body)
        reply = {"choices": [{"message": {"content": None, "tool_calls": [{"id": "call_9", "type": "function", "function": {"name": "list_folder", "arguments": "{\"folder_id\": \"f1\"}"}}]}}], "usage": {"total_tokens": 5}}
        data = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def test_client_sends_tools_and_parses_tool_calls():
    server = HTTPServer(("127.0.0.1", 0), FakeModelServer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = ChatClient(f"http://127.0.0.1:{server.server_address[1]}", "local")
        tools = [{"type": "function", "function": {"name": "list_folder", "parameters": {"type": "object"}}}]
        reply = client.chat([{"role": "user", "content": "hi"}], tools)
        assert reply["tool_calls"] == [{"id": "call_9", "name": "list_folder", "arguments": "{\"folder_id\": \"f1\"}"}]
        assert reply["content"] == ""
        assert FakeModelServer.seen[0]["tools"] == tools and FakeModelServer.seen[0]["stream"] is False
        # A call that may use tools can carry a whole file, so its cap is higher; one that may not keeps the setting.
        assert FakeModelServer.seen[0]["max_tokens"] == 4096
        client.chat([{"role": "user", "content": "hi"}], tools, no_calls=True)
        client.chat([{"role": "user", "content": "hi"}])
        assert [body["max_tokens"] for body in FakeModelServer.seen[1:3]] == [2048, 2048]
    finally:
        server.shutdown()


def test_client_refuses_remote_servers_and_reports_unreachable():
    with pytest.raises(LLMError):
        ChatClient("http://example.com:1234")
    with pytest.raises(LLMError):
        ChatClient("https://127.0.0.1:1234")
    client = ChatClient("http://127.0.0.1:9", timeout=2)
    with pytest.raises(LLMError):
        client.chat([{"role": "user", "content": "hi"}])


class CutOffModel(BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *args):
        return

    def do_POST(self):
        CutOffModel.seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        reply = {"choices": [{"message": {"content": "", "reasoning_content": "hmm " * 50}, "finish_reason": "length"}]}
        data = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def test_thinking_is_off_by_default_and_an_empty_cut_off_answer_is_an_error():
    server = HTTPServer(("127.0.0.1", 0), CutOffModel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}"
        with pytest.raises(LLMError, match="whole answer length"):
            ChatClient(url, max_tokens=64).chat([{"role": "user", "content": "hi"}])
        assert CutOffModel.seen[0]["chat_template_kwargs"] == {"enable_thinking": False}
        with pytest.raises(LLMError, match="think first"):
            ChatClient(url, max_tokens=64, thinking=True).chat([{"role": "user", "content": "hi"}])
        assert CutOffModel.seen[1]["chat_template_kwargs"] == {"enable_thinking": True}
    finally:
        server.shutdown()


def test_stream_keeps_llama_server_timings():
    from axiom_ai_engine.llm import _read_stream
    lines = [
        b'data: {"choices": [{"delta": {"content": "Hi."}}]}\n',
        b'data: {"choices": [{"delta": {}, "finish_reason": "stop"}], "timings": {"prompt_n": 12, "prompt_ms": 30.5}}\n',
        b"data: [DONE]\n",
    ]
    got = []
    reply = _read_stream(iter(lines), got.append)
    assert reply["content"] == "Hi." and reply["timings"] == {"prompt_n": 12, "prompt_ms": 30.5}


def test_stream_stops_a_tool_call_that_keeps_repeating():
    import json as _json
    from axiom_ai_engine.llm import _read_stream, _repeating_tail
    head = '{"path": "a.js", "old_text": "x", "new_text": "const a = 1;\\n'
    pieces = [head] + ["return [];\\n"] * 400  # the same line forever
    lines = [("data: " + _json.dumps({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "edit_file", "arguments": p}}]}}]}) + "\n").encode() for p in pieces]
    lines.append(b"data: [DONE]\n")
    consumed = []

    def feed():
        for line in lines:
            consumed.append(line)
            yield line

    reply = _read_stream(feed(), lambda _: None)
    call = reply["tool_calls"][0]
    assert call.get("looped") is True and reply["finish_reason"] == "tool_calls"
    assert len(consumed) < 200  # stopped well before the end
    assert _repeating_tail("abc" * 500) == 3


def test_stream_keeps_a_long_ordinary_tool_call():
    import json as _json
    from axiom_ai_engine.llm import _read_stream
    body = "".join(f"line {n}: value {n * 7}\\n" for n in range(400))  # long but never the same twice
    args = '{"path": "a.txt", "content": "' + body + '"}'
    pieces = [args[i:i + 40] for i in range(0, len(args), 40)]
    lines = [("data: " + _json.dumps({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "write_file", "arguments": p}}]}}]}) + "\n").encode() for p in pieces]
    lines += [b'data: {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}\n', b"data: [DONE]\n"]
    reply = _read_stream(iter(lines), lambda _: None)
    call = reply["tool_calls"][0]
    assert "looped" not in call and call["arguments"] == args
