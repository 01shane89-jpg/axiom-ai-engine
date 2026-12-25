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


class StallAfterCallServer(BaseHTTPRequestHandler):
    """Streams one whole tool call, then goes quiet the way llama-server does while the model
    keeps writing to its length cap with nothing more reaching the stream."""
    stalled = threading.Event()
    closed = threading.Event()
    keep_alive = True

    def log_message(self, *args):
        return

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        call = {"index": 0, "id": "call_1", "function": {"name": "read_file", "arguments": ""}}
        for piece in ([call] + [{"index": 0, "function": {"arguments": part}} for part in ('{"path": ', '"a.js"}')]):
            self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": {"tool_calls": [piece]}}]}).encode() + b"\n\n")
            self.wfile.flush()
        StallAfterCallServer.stalled.set()
        try:
            for _ in range(60):  # 6 s with nothing new (keep-alive lines, or nothing at all)
                threading.Event().wait(0.1)
                if StallAfterCallServer.keep_alive:
                    self.wfile.write(b"\n")
                    self.wfile.flush()
        except OSError:  # broken pipe or reset; Windows says "connection aborted"
            StallAfterCallServer.closed.set()


@pytest.mark.parametrize("keep_alive", [True, False])
def test_a_whole_tool_call_followed_by_silence_ends_the_answer(monkeypatch, keep_alive):
    import time
    StallAfterCallServer.keep_alive = keep_alive
    StallAfterCallServer.closed.clear()
    import axiom_ai_engine.llm as llm
    monkeypatch.setattr(llm, "TOOL_CALL_SETTLE", 0.5)
    monkeypatch.setattr(llm._read_stream, "__kwdefaults__", {**llm._read_stream.__kwdefaults__, "settle": 0.5})
    server = HTTPServer(("127.0.0.1", 0), StallAfterCallServer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = ChatClient(f"http://127.0.0.1:{server.server_address[1]}", "local")
        tools = [{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object"}}}]
        started = time.monotonic()
        reply = client.chat([{"role": "user", "content": "go"}], tools, on_text=lambda piece: None)
        assert time.monotonic() - started < 5
        assert reply["tool_calls"] == [{"id": "call_1", "name": "read_file", "arguments": '{"path": "a.js"}'}]
        if keep_alive:  # closing the connection is what tells llama-server to stop writing
            assert StallAfterCallServer.closed.wait(5)
    finally:
        server.shutdown()


class FakeSock:
    def __init__(self):
        self.timeouts = []

    def settimeout(self, value):
        self.timeouts.append(value)


def _call_lines(*parts):
    return [b"data: " + json.dumps({"choices": [{"delta": {"tool_calls": [part]}}]}).encode() + b"\n" for part in parts]


def _stall(lines):
    yield from lines
    raise TimeoutError("timed out")


def test_silence_before_a_whole_call_is_still_an_error():
    from axiom_ai_engine.llm import _read_stream
    sock = FakeSock()
    lines = _call_lines({"index": 0, "id": "c", "function": {"name": "read_file", "arguments": '{"path": '}})
    with pytest.raises(TimeoutError):
        _read_stream(_stall(lines), lambda piece: None, sock=sock)
    assert sock.timeouts == []


def test_a_second_call_that_starts_in_time_is_kept():
    from axiom_ai_engine.llm import _read_stream
    sock = FakeSock()
    lines = _call_lines(
        {"index": 0, "id": "c0", "function": {"name": "read_file", "arguments": '{"path": "a"}'}},
        {"index": 1, "id": "c1", "function": {"name": "read_file", "arguments": '{"path": '}},
        {"index": 1, "function": {"arguments": '"b"}'}},
    )
    reply = _read_stream(_stall(lines), lambda piece: None, sock=sock, settle=1.5)
    assert [call["arguments"] for call in reply["tool_calls"]] == ['{"path": "a"}', '{"path": "b"}']
    assert sock.timeouts == [1.5] and reply["finish_reason"] == "tool_calls"


def test_without_a_socket_the_stream_is_read_to_the_end():
    from axiom_ai_engine.llm import _read_stream
    lines = _call_lines({"index": 0, "id": "c", "function": {"name": "read_file", "arguments": "{}"}})
    lines += [b'data: {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}\n', b"data: [DONE]\n"]
    reply = _read_stream(iter(lines), lambda piece: None)
    assert reply["tool_calls"][0]["name"] == "read_file" and reply["finish_reason"] == "tool_calls"
