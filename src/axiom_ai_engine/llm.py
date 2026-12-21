"""Talk to the local model through the OpenAI-style chat API that llama-server and
LM Studio both offer. Loopback only: nothing leaves this computer."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlsplit


class LLMError(RuntimeError):
    pass


class ChatClient:
    def __init__(self, base_url: str, model: str = "local", *, temperature: float = 0.3, max_tokens: int = 2048, timeout: float = 600, thinking: bool = False) -> None:
        parts = urlsplit(base_url)
        if parts.scheme != "http" or parts.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise LLMError("The model must run on this computer.")
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout
        # Reasoning models (Qwen3 and later) think before answering. Off by default: the
        # thinking counts against the answer length and can use all of it.
        self.thinking = thinking

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "stream": False,
            "chat_template_kwargs": {"enable_thinking": self.thinking},
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        request = urllib.request.Request(
            f"{self.base_url}/v1/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        # Never use a system proxy for a loopback call.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")[:500]
            raise LLMError(f"The model server answered {error.code}: {detail}") from error
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            raise LLMError(f"Could not reach the model server ({error}). Is the engine started?") from error
        except json.JSONDecodeError as error:
            raise LLMError("The model server sent something that isn't JSON.") from error
        try:
            message = payload["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as error:
            raise LLMError("The model server's answer had no message.") from error
        finish = (payload["choices"][0] or {}).get("finish_reason")
        if finish == "length" and not (message.get("content") or "").strip() and not message.get("tool_calls"):
            raise LLMError(
                f"The model used its whole answer length ({self.max_tokens} tokens) before writing anything"
                + (", most likely on thinking. Turn off \"Let the model think first\" or raise \"Longest answer\" in Settings." if self.thinking else ". Raise \"Longest answer\" in Settings.")
            )
        calls = []
        for index, call in enumerate(message.get("tool_calls") or []):
            function = call.get("function") or {}
            calls.append({
                "id": call.get("id") or f"call_{index}",
                "name": str(function.get("name") or ""),
                "arguments": function.get("arguments") or "{}",
            })
        return {
            "content": message.get("content") or "",
            "tool_calls": calls,
            "usage": payload.get("usage") or {},
        }
