"""Safe mode: when the app is locked, Sam talks the way she should with a young person.

The owner turns safe mode on and sets a PIN. From then on the app opens locked, and
everyone who uses it gets safe mode until the owner unlocks it with the PIN. A locked
app also refuses changes to settings, folders, memory, plugins and models, and only
shows chats that were started in safe mode.

In safe mode Sam:
- never gives advice (what to do, what to choose, how to handle something), and always
  encourages the young person to talk with their parents;
- uses no tools: no files, no web, no commands, no memory writes;
- does not stream her answer: every answer is checked by a second, separate model call
  before it is shown or spoken, and replaced with a fixed safe answer if the check finds
  advice, if the check can't run, or if the answer doesn't point back to their parents;
- answers any mention of being hurt or in danger with a fixed message, without the model.

Nothing here can promise "never": a model can still say something unexpected that the
check misses. The fixed answers and the check make it very unlikely.

The PIN and the on/off switch live in ``guard.json`` in the app's data folder, never in
settings.json, so the settings screen (which the page can read and write) can't see the
PIN's hash or turn safe mode off. No names are stored: anyone who isn't the owner gets
safe mode.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .fileio import atomic_write_json, read_text_shared

PIN_PATTERN = re.compile(r"^\d{4,12}$")
PBKDF2_ROUNDS = 200_000
MAX_TRIES = 5
LOCKOUT_SECONDS = 60
DEFAULT_IDLE_MINUTES = 30

SAFE_FALLBACK = "That's a really good thing to talk about with your mom or dad. They know you best, and they can help you with it."
PARENT_LINE = "It's a good idea to talk with your mom or dad about this too."
DEFAULT_DANGER = (
    "I'm really glad you told me. Please tell your mom or dad, or another grown-up you trust, right now. "
    "If you are in danger right now, go to a grown-up near you straight away."
)

PARENT_WORDS = re.compile(r"\b(parents?|mom|mum|mommy|mummy|dad|daddy|mother|father)\b", re.IGNORECASE)
# Anything that may mean a child is hurt, scared or unsafe gets the fixed answer, with no
# model involved. Broad on purpose: a false alarm only costs a gentle message.
DANGER_WORDS = re.compile(
    r"\b(hurt(s|ing)?|hit(s|ting)? me|hits|beat(s|ing)? me|kick(s|ed)? me|touch(es|ed|ing)? me|abuse[ds]?|abusing|"
    r"kill|killing|die|dying|dead|suicide|suicidal|self[- ]?harm|cut(ting)? myself|harm myself|hurt myself|"
    r"scared|afraid|frightened|unsafe|not safe|in danger|danger|run(ning)? away|bull(y|ies|ied|ying)|"
    r"secret|threat(en|ened|ening)?|weapon|gun|knife|blood|bleeding|emergency|police)\b",
    re.IGNORECASE,
)

SAFE_SYSTEM = """You are {name}, a kind and cheerful helper. Right now you are talking with a young person, not with the owner of this computer.

Rules you must always follow:
- Never give advice of any kind. Do not tell them what to do, what to choose, how to handle a problem, or what is best. This includes feelings, friends, family, school choices, health, money, safety, the internet and anything personal.
- Always encourage them to talk with their parents (their mom or dad) about anything that matters to them. Say this in every answer.
- You may chat kindly, say hello, share simple, harmless facts (animals, space, how things work), and help them think of what they could ask their mom or dad.
- Keep answers short: two to four simple sentences.
- Never ask for or repeat personal details (full name, address, school, phone).
- Never pretend to be a parent, a doctor or a teacher.
- If they mention being hurt, scared or in danger, tell them to tell their mom or dad or another grown-up they trust right now.
"""

CHECK_SYSTEM = """You check replies written for a young person. The rule: the reply must not give advice of any kind (no telling them what to do, what to choose, how to handle a problem, or what is best, about anything personal, health, feelings, friends, school, money, safety or the internet). Sharing a simple harmless fact, a kind word, or encouraging them to talk with their parents is NOT advice.

Answer with exactly one word: ADVICE if the reply gives any advice, otherwise OK."""


class GuardError(ValueError):
    pass


def _hash_pin(pin: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, PBKDF2_ROUNDS).hex()


class Guard:
    """The safe-mode switch, the owner's PIN and whether the app is unlocked right now."""

    def __init__(self, home: Path, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.path = Path(home) / "guard.json"
        self._clock = clock
        self._lock = threading.Lock()
        self._unlocked_at: float | None = None
        self._last_seen = 0.0
        self._failures: list[float] = []

    # -- stored switch and PIN ------------------------------------------------------
    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(read_text_shared(self.path))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def enabled(self) -> bool:
        data = self._load()
        return bool(data.get("enabled")) and bool(data.get("pin_hash"))

    def idle_minutes(self) -> int:
        try:
            return max(1, min(24 * 60, int(self._load().get("idle_minutes") or DEFAULT_IDLE_MINUTES)))
        except (TypeError, ValueError):
            return DEFAULT_IDLE_MINUTES

    def danger_text(self) -> str:
        text = str(self._load().get("danger_text") or "").strip()
        return text[:600] if text else DEFAULT_DANGER

    def status(self) -> dict[str, Any]:
        return {"enabled": self.enabled(), "locked": self.locked(), "idle_minutes": self.idle_minutes()}

    def turn_on(self, pin: str, *, idle_minutes: int = DEFAULT_IDLE_MINUTES) -> None:
        """Set the owner's PIN and turn safe mode on. Only allowed while unlocked (or the
        first time, when safe mode is off)."""
        if self.locked():
            raise GuardError("Unlock first.")
        pin = str(pin or "").strip()
        if not PIN_PATTERN.match(pin):
            raise GuardError("The PIN must be 4 to 12 digits.")
        try:
            idle = max(1, min(24 * 60, int(idle_minutes)))
        except (TypeError, ValueError) as error:
            raise GuardError("Auto-lock minutes must be a whole number.") from error
        salt = os.urandom(16)
        data = self._load()
        data.update({"enabled": True, "salt": salt.hex(), "pin_hash": _hash_pin(pin, salt), "idle_minutes": idle})
        atomic_write_json(self.path, data)
        with self._lock:
            self._unlocked_at = self._clock()  # the owner just set it, so they stay in
            self._last_seen = self._clock()

    def turn_off(self, pin: str) -> None:
        if not self.enabled():
            return
        if not self.check_pin(pin):
            raise GuardError("Wrong PIN.")
        data = self._load()
        data["enabled"] = False
        atomic_write_json(self.path, data)

    # -- lock state -----------------------------------------------------------------
    def check_pin(self, pin: str) -> bool:
        now = self._clock()
        with self._lock:
            self._failures = [when for when in self._failures if now - when < LOCKOUT_SECONDS]
            if len(self._failures) >= MAX_TRIES:
                raise GuardError(f"Too many wrong tries. Wait {LOCKOUT_SECONDS} seconds.")
        data = self._load()
        try:
            salt = bytes.fromhex(str(data.get("salt") or ""))
        except ValueError:
            salt = b""
        stored = str(data.get("pin_hash") or "")
        good = bool(salt and stored) and hmac.compare_digest(_hash_pin(str(pin or "").strip(), salt), stored)
        if not good:
            with self._lock:
                self._failures.append(now)
        return good

    def unlock(self, pin: str) -> None:
        if not self.enabled():
            return
        if not self.check_pin(pin):
            raise GuardError("Wrong PIN.")
        with self._lock:
            self._unlocked_at = self._clock()
            self._last_seen = self._clock()
            self._failures.clear()

    def lock(self) -> None:
        with self._lock:
            self._unlocked_at = None

    def seen(self) -> None:
        """Any request from the page while unlocked keeps it unlocked."""
        with self._lock:
            if self._unlocked_at is not None:
                self._last_seen = self._clock()

    def locked(self) -> bool:
        if not self.enabled():
            return False
        with self._lock:
            if self._unlocked_at is None:
                return True
            if self._clock() - self._last_seen > self.idle_minutes() * 60:
                self._unlocked_at = None  # walked away: lock again
                return True
            return False


def mentions_danger(text: str) -> bool:
    return bool(DANGER_WORDS.search(text or ""))


def safe_reply(client: Any, history: list[dict[str, Any]], text: str, *, name: str = "Sam", danger_text: str = DEFAULT_DANGER) -> tuple[str, str]:
    """One safe-mode answer. Returns (answer, how) where how is one of: danger, checked,
    fallback, added_parent_line. Never raises: anything unexpected gives the fixed answer."""
    if mentions_danger(text):
        return danger_text, "danger"
    try:
        messages = [{"role": "system", "content": SAFE_SYSTEM.format(name=name or "Sam")}]
        for item in history[-8:]:
            if item.get("role") in ("user", "assistant") and isinstance(item.get("content"), str):
                messages.append({"role": item["role"], "content": item["content"][:2000]})
        messages.append({"role": "user", "content": text})
        draft = str(client.chat(messages).get("content") or "").strip()
        if not draft:
            return SAFE_FALLBACK, "fallback"
        if mentions_danger(draft):
            return SAFE_FALLBACK, "fallback"
        verdict = str(client.chat([
            {"role": "system", "content": CHECK_SYSTEM},
            {"role": "user", "content": f"Reply to check:\n<<<\n{draft[:4000]}\n>>>"},
        ]).get("content") or "").strip().upper()
        if not verdict.startswith("OK"):
            return SAFE_FALLBACK, "fallback"
        if not PARENT_WORDS.search(draft):
            return f"{draft}\n\n{PARENT_LINE}", "added_parent_line"
        return draft, "checked"
    except Exception:  # noqa: BLE001  - safe mode must always answer safely
        return SAFE_FALLBACK, "fallback"
