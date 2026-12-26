"""Talk to the model through the OpenAI-style chat API that llama-server and LM Studio
both offer. Loopback, or (only when asked for with remote=True) one of the person's own
computers on a private address: see remote.py."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Callable
from urllib.parse import urlsplit


class LLMError(RuntimeError):
    pass


class ChatClient:
    def __init__(self, base_url: str, model: str = "local", *, temperature: float = 0.3, max_tokens: int = 2048, timeout: float = 600, thinking: bool = False, api_key: str = "", remote: bool = False) -> None:
        from .remote import is_remote_model_url

        parts = urlsplit(base_url)
        local = parts.scheme == "http" and parts.hostname in {"127.0.0.1", "localhost", "::1"}
        if not local and not (remote and is_remote_model_url(base_url)):
            raise LLMError("The model must run on this computer or on one of your own computers at home.")
        self.remote = not local
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout
        # Reasoning models (Qwen3 and later) think before answering. Off by default: the
        # thinking counts against the answer length and can use all of it.
        self.thinking = thinking
        # The server's own window per request, when known (another computer can serve a bigger one
        # than this computer's setting). 0 = use the context_size setting.
        self.context_size = 0

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _check_reachable(self) -> None:
        # Another computer that is away must fail in a second or two, not in minutes.
        if self.remote:
            from .remote import reachable

            if not reachable(self.base_url):
                raise LLMError("The other computer isn't reachable.")

    def prime(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> None:
        """Have the model read a conversation ahead of time without answering it.
        llama-server keeps what it read (its prompt cache), so when the real question
        comes only the new words need reading: the first word arrives far sooner."""

        body: dict[str, Any] = {
            "model": self.model, "messages": messages, "max_tokens": 1, "stream": False, "cache_prompt": True,
            "chat_template_kwargs": {"enable_thinking": self.thinking},
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        request = urllib.request.Request(
            f"{self.base_url}/v1/chat/completions", data=json.dumps(body).encode("utf-8"),
            headers=self._headers(), method="POST",
        )
        self._check_reachable()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=self.timeout) as response:
                response.read()
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as error:
            raise LLMError(f"Could not reach the model server ({error}).") from error

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None, on_text: Callable[[str], None] | None = None, *, must_call: bool = False, no_calls: bool = False) -> dict[str, Any]:
        """One model call. With on_text, the answer streams: on_text gets each new piece
        of text as the model writes it, so the app can show and speak it early.
        must_call: the model has to use one of the tools instead of just talking.
        no_calls: the tools are still sent (so the prompt starts the same and the model
        server's cache holds), but the model may not call any of them."""

        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            # With tools on, a single call can carry a whole file (write_file of a 5 KB fill.json
            # needed 2,023-2,048 tokens on the laptop and was cut off at the 2,048 cap). The cap is
            # only a ceiling: an ordinary answer stops on its own long before it.
            "max_tokens": max(self.max_tokens, TOOL_CALL_TOKENS) if tools and not no_calls else self.max_tokens,
            "stream": on_text is not None,
            "chat_template_kwargs": {"enable_thinking": self.thinking},
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "none" if no_calls else ("required" if must_call else "auto")
        request = urllib.request.Request(
            f"{self.base_url}/v1/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers=self._headers(),
            method="POST",
        )
        self._check_reachable()
        # Never use a system proxy for a loopback call.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=self.timeout) as response:
                if on_text is not None and "text/event-stream" in (response.headers.get("Content-Type") or ""):
                    reply = _read_stream(response, on_text)
                    self._check_cut_off(reply["content"], reply["tool_calls"], reply.pop("finish_reason"))
                    return reply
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
        content = message.get("content") or ""
        self._check_cut_off(content, message.get("tool_calls"), (payload["choices"][0] or {}).get("finish_reason"))
        if on_text is not None and content:
            on_text(content)
        return {
            "content": content,
            "tool_calls": _tool_calls(message.get("tool_calls") or []),
            "usage": payload.get("usage") or {},
            "timings": payload.get("timings") if isinstance(payload.get("timings"), dict) else {},
        }


    def _check_cut_off(self, content: str, calls: Any, finish: Any) -> None:
        """An answer that ran out of room before any text would otherwise end the turn
        empty with no explanation."""
        if finish == "length" and not (content or "").strip() and not calls:
            raise LLMError(
                f"The model used its whole answer length ({self.max_tokens} tokens) before writing anything"
                + (", most likely on thinking. Turn off \"Let the model think first\" or raise \"Longest answer\" in Settings." if self.thinking else ". Raise \"Longest answer\" in Settings.")
            )


def _tool_calls(raw: list[Any]) -> list[dict[str, Any]]:
    calls = []
    for index, call in enumerate(raw):
        function = call.get("function") or {}
        entry = {
            "id": call.get("id") or f"call_{index}",
            "name": str(function.get("name") or ""),
            "arguments": function.get("arguments") or "{}",
        }
        if call.get("looped"):
            entry["looped"] = True
        calls.append(entry)
    return calls


MAX_STREAM_BYTES = 8 * 1024 * 1024
TOOL_CALL_TOKENS = 4096
LOOP_COVER = 1200   # characters of exact repetition at the end of a tool call's arguments
LOOP_PERIOD = 400   # longest repeating unit looked for
LOOP_EVERY = 256    # check after this many new argument characters


def _repeating_tail(text: str, cover: int = LOOP_COVER, longest: int = LOOP_PERIOD) -> int:
    """The length of the unit that repeats exactly over the last `cover` characters, or 0.
    A model stuck in a loop inside a tool call writes the same few characters until it hits
    its answer limit; real file contents almost never repeat exactly for this long."""
    if len(text) < cover + 1:
        return 0
    tail = text[-cover:]
    for period in range(1, min(longest, len(text) - cover) + 1):
        if text[-cover - period:-period] == tail:
            return period
    return 0


def _read_stream(response: Any, on_text: Callable[[str], None]) -> dict[str, Any]:
    """Read an OpenAI-style server-sent event stream. Text pieces go to on_text; tool
    calls arrive in pieces keyed by index and are joined here."""

    content: list[str] = []
    calls: dict[int, dict[str, Any]] = {}
    usage: dict[str, Any] = {}
    timings: dict[str, Any] = {}  # llama-server's own: prompt tokens read, from cache, and how long each part took
    finish = None
    total = 0
    checked: dict[int, int] = {}
    looped = False
    for raw_line in response:
        total += len(raw_line)
        if total > MAX_STREAM_BYTES:
            raise LLMError("The model's answer was too long.")
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            chunk = json.loads(data)
        except json.JSONDecodeError as error:
            raise LLMError("The model server sent something that isn't JSON.") from error
        if not isinstance(chunk, dict):
            continue
        if isinstance(chunk.get("error"), dict):
            raise LLMError(f"The model server reported: {str(chunk['error'].get('message') or 'an error')[:300]}")
        usage = chunk.get("usage") or usage
        timings = chunk.get("timings") if isinstance(chunk.get("timings"), dict) else timings
        for choice in chunk.get("choices") or []:
            finish = choice.get("finish_reason") or finish
            delta = choice.get("delta") or {}
            piece = delta.get("content")
            if isinstance(piece, str) and piece:
                content.append(piece)
                on_text(piece)
            for part in delta.get("tool_calls") or []:
                index = int(part.get("index") or 0)
                slot = calls.setdefault(index, {"id": None, "function": {"name": "", "arguments": ""}})
                if part.get("id"):
                    slot["id"] = part["id"]
                function = part.get("function") or {}
                slot["function"]["name"] += str(function.get("name") or "")
                slot["function"]["arguments"] += str(function.get("arguments") or "")
                grown = len(slot["function"]["arguments"])
                if grown - checked.get(index, 0) >= LOOP_EVERY:
                    checked[index] = grown
                    if _repeating_tail(slot["function"]["arguments"]):
                        slot["looped"] = True
                        looped = True
        if looped:
            # Stop reading: closing the stream ends the generation, so the loop costs
            # seconds instead of running on to the answer limit.
            finish = "tool_calls"
            break
    return {"content": "".join(content), "tool_calls": _tool_calls([calls[key] for key in sorted(calls)]), "usage": usage, "timings": timings, "finish_reason": finish}
