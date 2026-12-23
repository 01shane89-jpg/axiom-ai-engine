"""Let Sam pass a message to Claude, and bring Claude's answer back.

Off until the owner sets it up in Settings. How it works:
- Out: one HTTPS address, the "fire" address of one scheduled task in the owner's Claude
  account. Its token can start that one task and nothing else: it can't read anything.
  Claude receives the text marked as coming from outside, so it is never the owner's
  approval for anything.
- Back: Claude leaves a small JSON file in one folder on this computer, named after the
  message it answers. Files for messages this app didn't send are never opened.

Rules kept here, not left to the model:
- the person sees the exact text and allows it, every time (there is no "always allow");
- only that text and a random message number are sent: no chat, files, memory or names;
- text that looks like it holds a key or password file is refused;
- nothing is sent while safe mode is locked (see guard.py), checked again after the
  person's answer, because the app can lock while the question is on screen;
- a send is never retried by itself: the other side has no way to spot a repeat;
- a plain "ask Claude ..." always opens the question on screen, and an answer that claims
  a message was sent when none was gets a correction (see agents.py). Small models say
  "I've sent it" without sending.

The token has its own file in the data folder and is never shown, logged or returned.
"""

from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from .fileio import atomic_write_bytes, atomic_write_json, is_link_or_junction

SETUP_FILE = "claude_line.json"
TOKEN_FILE = "claude_line_token"
MESSAGES_FILE = "claude_messages.json"
API_VERSION = "2023-06-01"
FIRE_URL = re.compile(r"https://api\.anthropic\.com/v1/claude_code/routines/trig_[A-Za-z0-9]{8,64}/fire")
MESSAGE_ID = re.compile(r"[0-9a-f]{12}")
MAX_MESSAGE_CHARS = 2000
MAX_REPLY_BYTES = 16 * 1024
MAX_REPLY_CHARS = 4000
MAX_REPLIES = 9
KEEP_MESSAGES = 100
SEND_SECONDS = 30
SECRETS = re.compile(
    r"sk-ant-|\bsk-[A-Za-z0-9_-]{20,}|\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_|\bAKIA[0-9A-Z]{16}\b|\bxox[abprs]-|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b[rs]k_live_|\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}\."
)


# "Ask Claude ...", "Sam, can you tell Claude ...". Only at the start of the message: "read my
# notes and tell Claude" needs other steps first, and "did you ask Claude?" is a question.
# Speech recognition often writes "Cloud" or "Claud".
_NAME = r"(?:claude?|cloud)\b(?!\s+(?:storage|computing|provider|service|server)s?\b)"
_OPENING = r"(?:(?:hey|hi|ok|okay|yes|now|so|please|sam|just|go ahead and|try to|i (?:want|need) you to|i'd like you to|(?:can|could|will|would) you)[\s,.!]+)*"
_ASKS = re.compile(
    rf"\s*{_OPENING}(?:(?:ask|tell|message|text)\s+{_NAME}|let\s+{_NAME}\s+know\b|"
    rf"(?:send|write)\s+(?:{_NAME}\s+(?:a|this|that|the)\b|(?:(?:a|another|this|that|the|it)\s+)?(?:message\s+|note\s+)?to\s+{_NAME}))",
    re.IGNORECASE,
)
# "I have sent the message to Claude", "I'm asking Claude", "waiting for Claude's reply".
_NOT = r"(?:(?!\b(?:not|never|nothing|if|once|when|cannot|can|could|didn|haven|wasn|couldn)\b)[^.!?\n])"
_CLAIMS = re.compile(
    rf"\bI(?:['\u2019](?:ve|m))?\b{_NOT}{{0,30}}\b(?:sent|sending|asked|asking|told|telling|messaged|messaging|passed|passing)\b{_NOT}{{0,80}}\bclaude\b|"
    rf"\bmessage\b{_NOT}{{0,40}}\b(?:sent|on its way)\b{_NOT}{{0,20}}\bclaude\b|"
    rf"\bmessage to claude\b{_NOT}{{0,20}}\bsent\b|\bwaiting (?:for|on) claude\b",
    re.IGNORECASE,
)
NOT_SENT_NOTE = "Correction from the app: nothing was sent to Claude just now."


_REMEMBERED = re.compile(r"\bI(?:['\u2019](?:ve|ll|m))?\b[^.!?\n]{0,20}\b(?:remember(?:ed|ing)?|memori[sz]ed?)\b|\b(?:remembered|saved)\b[^.!?\n]{0,40}\b(?:for every chat|(?:to|in) (?:my |the |your )?memory)\b|\bI(?:['\u2019]ll| will| can)\b[^.!?\n]{0,10}\bkeep\b[^.!?\n]{0,40}\b(?:in mind|for (?:every|future|later|other) chats?)\b", re.IGNORECASE)
_NEGATED = re.compile(r"\b(?:not|never|nothing|cannot|unable)\b|n['\u2019]t\b", re.IGNORECASE)
NOT_REMEMBERED_NOTE = "Correction from the app: nothing was remembered. What is in this chat stays in this chat."


def claims_remembered(text: str) -> bool:
    return any(_REMEMBERED.search(line) and not _NEGATED.search(line) for line in re.split(r"(?<=[.!?])\s+|\n", text or ""))


def asks_for_claude(text: str) -> bool:
    return bool(_ASKS.match(text or ""))


def claims_sent(text: str) -> bool:
    return bool(_CLAIMS.search(text or ""))


class ClaudeLineError(ValueError):
    pass


class UnsureSend(ClaudeLineError):
    """The connection broke after sending began: it may have arrived."""


@dataclass
class ClaudeRequest:
    """Shape the run's approval flow expects. The key is new each time, so allowing one
    message can never allow the next."""

    command: str
    folder_id: str = "claude"
    folder_label: str = "Claude"
    cwd: str = "."
    timeout: int = SEND_SECONDS
    kind: str = "claude"
    key: tuple[str, str, str] = field(default_factory=lambda: ("claude", uuid4().hex, ""))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # a redirect would carry the token to another address


def post_fire(url: str, token: str, text: str) -> None:
    request = urllib.request.Request(url, data=json.dumps({"text": text}).encode("utf-8"), method="POST", headers={
        "Authorization": f"Bearer {token}", "anthropic-version": API_VERSION, "Content-Type": "application/json",
    })
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=SEND_SECONDS) as response:
            response.read(MAX_REPLY_BYTES)
    except urllib.error.HTTPError as error:
        if error.code >= 500:
            raise UnsureSend("Claude's side had a problem. The message may or may not have arrived.") from None
        reasons = {
            400: "Claude refused the message. The task may be paused.",
            401: "Claude refused the token. Make a new one and save it in Settings.",
            403: "This Claude account can't use this.",
            404: "That Claude task no longer exists.",
            429: "Too many messages this hour. Try again later.",
        }
        raise ClaudeLineError(reasons.get(error.code, f"Claude refused the message ({error.code}).")) from None
    except urllib.error.URLError as error:
        if isinstance(error.reason, TimeoutError):
            raise UnsureSend("No answer in time. The message may or may not have arrived.") from None
        raise ClaudeLineError("Couldn't reach Claude. Check the internet connection. It was not sent.") from None
    except OSError:
        raise UnsureSend("The connection broke. The message may or may not have arrived.") from None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def clean_message(text: str) -> str:
    text = str(text or "").strip()
    if not text:
        raise ClaudeLineError("There is nothing to send.")
    if len(text) > MAX_MESSAGE_CHARS:
        raise ClaudeLineError(f"Keep it under {MAX_MESSAGE_CHARS} characters.")
    if SECRETS.search(text):
        raise ClaudeLineError("That text looks like it contains a key or token, so it can't be sent.")
    return text


class ClaudeLine:
    def __init__(self, home: Path, locked: Callable[[], bool], *, post: Callable[[str, str, str], None] | None = None) -> None:
        self.home = home
        self._locked = locked
        self._post = post or post_fire
        self._lock = threading.Lock()

    # ---- set-up --------------------------------------------------------------------
    def _read(self, name: str, default: Any) -> Any:
        try:
            value = json.loads((self.home / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default
        return value if isinstance(value, type(default)) else default

    def _token(self) -> str:
        try:
            return (self.home / TOKEN_FILE).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return ""

    def set_up(self, *, url: str | None = None, token: str | None = None, folder: str | None = None) -> None:
        """Change any of the three; an empty value clears it."""
        setup = self._read(SETUP_FILE, {})
        if url is not None:
            url = str(url).strip()
            if url and not FIRE_URL.fullmatch(url):
                raise ClaudeLineError("That isn't a Claude task address. It starts with https://api.anthropic.com/v1/claude_code/routines/ and ends with /fire.")
            setup["url"] = url
        if folder is not None:
            folder = str(folder).strip().strip('"')
            if folder:
                path = Path(folder)
                if not path.is_absolute() or not path.is_dir() or is_link_or_junction(path):
                    raise ClaudeLineError("Pick a real folder on this computer for Claude's answers.")
            setup["folder"] = folder
        if token is not None:
            token = str(token).strip()
            if len(token) > 512 or any(ch.isspace() or not ch.isprintable() or not ch.isascii() for ch in token):
                raise ClaudeLineError("That token isn't valid.")
            if token:
                atomic_write_bytes(self.home / TOKEN_FILE, token.encode("ascii"))
            else:
                (self.home / TOKEN_FILE).unlink(missing_ok=True)
        atomic_write_json(self.home / SETUP_FILE, setup)

    def ready(self) -> bool:
        return bool(self._read(SETUP_FILE, {}).get("url")) and bool(self._token())

    def status(self) -> dict[str, Any]:
        setup = self._read(SETUP_FILE, {})
        return {"ready": self.ready(), "url_set": bool(setup.get("url")), "token_set": bool(self._token()), "folder": str(setup.get("folder") or "")}

    # ---- out -----------------------------------------------------------------------
    def send(self, text: str) -> dict[str, Any]:
        """Send text the person has just allowed."""
        text = clean_message(text)
        if self._locked():
            raise ClaudeLineError("Sam is locked in safe mode. Nothing was sent.")
        if not self.ready():
            raise ClaudeLineError("Messages to Claude aren't set up yet (Settings > Messages to Claude).")
        message = {"id": uuid4().hex[:12], "sent_at": _now(), "text": text, "status": "sent", "replies": []}
        try:
            self._post(str(self._read(SETUP_FILE, {})["url"]), self._token(), f"Message {message['id']} from Sam:\n{text}")
        except UnsureSend:
            message["status"] = "unsure"
            self._keep(message)
            raise
        self._keep(message)
        return message

    def _keep(self, message: dict[str, Any]) -> None:
        with self._lock:
            atomic_write_json(self.home / MESSAGES_FILE, [*self._read(MESSAGES_FILE, []), message][-KEEP_MESSAGES:])

    # ---- back ----------------------------------------------------------------------
    def messages(self) -> list[dict[str, Any]]:
        """Every message, oldest first, after picking up any new answers."""
        with self._lock:
            messages = self._read(MESSAGES_FILE, [])
            folder = str(self._read(SETUP_FILE, {}).get("folder") or "")
            if folder and any([self._collect(Path(folder), message) for message in messages]):
                atomic_write_json(self.home / MESSAGES_FILE, messages)
            return messages

    @staticmethod
    def _collect(folder: Path, message: dict[str, Any]) -> bool:
        """Read <id>.json, then <id>-2.json, <id>-3.json ... for later updates."""
        found = False
        if not MESSAGE_ID.fullmatch(str(message.get("id") or "")):
            return False
        while len(message["replies"]) < MAX_REPLIES:
            number = len(message["replies"]) + 1
            path = folder / (f"{message['id']}.json" if number == 1 else f"{message['id']}-{number}.json")
            try:
                if is_link_or_junction(path) or not path.is_file():
                    break
                with path.open("rb") as stream:
                    raw = stream.read(MAX_REPLY_BYTES + 1)
                if len(raw) > MAX_REPLY_BYTES:
                    break
                reply = json.loads(raw.decode("utf-8-sig"))
            except (OSError, ValueError):
                break  # missing, or still being written: look again next time
            if not isinstance(reply, dict) or not isinstance(reply.get("text"), str) or not reply["text"].strip():
                break
            message["replies"].append({"text": reply["text"].strip()[:MAX_REPLY_CHARS], "at": _now()})
            message["status"] = "answered"
            found = True
        return found
