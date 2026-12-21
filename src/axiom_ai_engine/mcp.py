"""A small client for MCP (Model Context Protocol) servers over stdio.

Plugins are MCP servers: separate programs the app starts on demand and talks to with
newline-delimited JSON-RPC 2.0 on their stdin/stdout. The same plugins work with Claude
and other MCP apps. Each server runs as its own process, so a broken or hostile plugin
can't reach into the engine; what it may do is decided by the broker in plugins.py.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from typing import Any

PROTOCOL_VERSION = "2025-06-18"
MAX_MESSAGE_BYTES = 4_000_000


class McpError(RuntimeError):
    pass


class McpClient:
    def __init__(self, command: list[str], *, env: dict[str, str] | None = None, cwd: str | None = None) -> None:
        if not command:
            raise McpError("The plugin has no command to start.")
        self.command = command
        self.env = env
        self.cwd = cwd
        self._process: subprocess.Popen | None = None
        self._next_id = 0
        self._pending: dict[int, queue.Queue] = {}
        self._lock = threading.Lock()
        self.server_info: dict[str, Any] = {}

    # ---- process -------------------------------------------------------------------
    def start(self, timeout: float = 20.0) -> None:
        if self.alive():
            return
        environment = dict(os.environ)
        environment.update(self.env or {})
        kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.DEVNULL,
            "env": environment, "cwd": self.cwd, "bufsize": 0,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self._process = subprocess.Popen(self.command, **kwargs)
        except OSError as error:
            raise McpError(f"Could not start the plugin: {error}") from error
        threading.Thread(target=self._reader, daemon=True).start()
        result = self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "local-client", "version": "1"},
        }, timeout=timeout)
        self.server_info = result.get("serverInfo") or {}
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def alive(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def stop(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        try:
            if process.stdin:
                process.stdin.close()
        except OSError:
            pass
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
        with self._lock:
            for waiter in self._pending.values():
                waiter.put({"error": {"message": "The plugin stopped."}})
            self._pending.clear()

    # ---- messages ------------------------------------------------------------------
    def _send(self, message: dict[str, Any]) -> None:
        process = self._process
        if process is None or process.stdin is None:
            raise McpError("The plugin is not running.")
        data = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            process.stdin.write(data)
            process.stdin.flush()
        except OSError as error:
            raise McpError("The plugin closed its input.") from error

    def _reader(self) -> None:
        process = self._process
        if process is None or process.stdout is None:
            return
        stream = process.stdout
        while True:
            line = stream.readline(MAX_MESSAGE_BYTES + 1)
            if not line:
                break
            if len(line) > MAX_MESSAGE_BYTES:
                # Too big: drop the rest of this line and fail whatever was waiting.
                while line and not line.endswith(b"\n"):
                    line = stream.readline(MAX_MESSAGE_BYTES)
                with self._lock:
                    waiters = list(self._pending.values())
                for waiter in waiters:
                    waiter.put({"error": {"message": "The plugin sent a reply that was too big."}})
                continue
            try:
                message = json.loads(line)
            except ValueError:
                continue  # plugins sometimes print logs; ignore anything that isn't JSON-RPC
            if not isinstance(message, dict) or "id" not in message or "method" in message:
                continue  # notifications and server-to-client requests are not used
            with self._lock:
                waiter = self._pending.pop(message.get("id"), None)
            if waiter is not None:
                waiter.put(message)
        with self._lock:
            for waiter in self._pending.values():
                waiter.put({"error": {"message": "The plugin stopped."}})
            self._pending.clear()

    def request(self, method: str, params: dict[str, Any] | None = None, *, timeout: float = 60.0) -> dict[str, Any]:
        waiter: queue.Queue = queue.Queue(maxsize=1)
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
            self._pending[request_id] = waiter
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}})
        try:
            reply = waiter.get(timeout=timeout)
        except queue.Empty as error:
            with self._lock:
                self._pending.pop(request_id, None)
            raise McpError(f"The plugin did not answer within {int(timeout)} seconds.") from error
        if reply.get("error"):
            raise McpError(str((reply["error"] or {}).get("message") or "The plugin reported an error."))
        result = reply.get("result")
        return result if isinstance(result, dict) else {}

    # ---- MCP methods ---------------------------------------------------------------
    def list_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        cursor = None
        for _page in range(10):
            result = self.request("tools/list", {"cursor": cursor} if cursor else {})
            tools.extend(item for item in result.get("tools") or [] if isinstance(item, dict) and item.get("name"))
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return tools

    def call_tool(self, name: str, arguments: dict[str, Any], *, timeout: float = 120.0) -> dict[str, Any]:
        return self.request("tools/call", {"name": name, "arguments": arguments}, timeout=timeout)


def result_text(result: dict[str, Any], limit: int = 60_000) -> tuple[str, bool]:
    """Join the text parts of a tools/call result. Returns (text, is_error)."""
    parts: list[str] = []
    for item in result.get("content") or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "text":
            parts.append(str(item.get("text") or ""))
        elif item.get("type") in ("image", "audio"):
            parts.append(f"[{item['type']} returned, {item.get('mimeType', 'unknown type')}; not shown to the model]")
        elif item.get("type") == "resource":
            resource = item.get("resource") or {}
            parts.append(str(resource.get("text") or f"[resource {resource.get('uri', '')}]"))
    if not parts and result.get("structuredContent") is not None:
        parts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
    text = "\n".join(parts)
    if len(text) > limit:
        text = text[:limit] + f"\n[...cut at {limit} characters]"
    return text, bool(result.get("isError"))
