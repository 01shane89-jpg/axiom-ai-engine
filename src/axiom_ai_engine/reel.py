"""The room for one reel, shown inside the owner's own website.

The website's reel page holds a frame, and the owner's browser loads that frame from this computer
over Tailscale (door.py). So the owner can work on a reel with Claude and ChatGPT on their own plans,
beside the script, while the website's server never reaches this computer or sees a sign-in.

- Off until the owner names the website in Settings. Only that site may show the frame.
- The owner's only, like every room. The frame has a session of its own, which opens nothing but
  what is here: no chats, no other rooms, no files.
- The frame gets that session with one press in a window of the app's own page, where the owner is
  signed in as usual. No password is ever typed inside the website.
- The website's page hands over the reel's text when the owner presses Send. It can't read answers.
- A reel's room keeps to that reel: nothing of the assistant's development goes in or can be opened.
"""

from __future__ import annotations

import re
import secrets
import threading
import time
from typing import TYPE_CHECKING, Any

from .doorstep import DoorError
from .room import SAM, RoomError

if TYPE_CHECKING:
    from .server import Services

SESSION = "reel"
REEL_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
DOCUMENT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,59}")
MAX_DOCUMENTS = 8
MAX_REEL_BODY = 1024 * 1024
CODE_SECONDS = 60
ROUTES = {("GET", "/api/reel"): "page", ("POST", "/api/reel/send"): "send", ("POST", "/api/reel/stop"): "stop", ("POST", "/api/reel/model"): "model"}
LINK, SIGN_IN = "/api/reel/link", "/api/reel/sign-in"


class Codes:
    """A code from the app's own page lets the frame in once, within a minute. Kept in memory only."""

    def __init__(self) -> None:
        self._codes: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()

    def make(self, person_id: str) -> str:
        code, now = secrets.token_urlsafe(32), time.monotonic()
        with self._lock:
            self._codes = {key: item for key, item in self._codes.items() if item[1] > now and item[0] != person_id}
            self._codes[code] = (person_id, now + CODE_SECONDS)
        return code

    def use(self, person_id: str, code: Any) -> bool:
        with self._lock:
            owner, until = self._codes.pop(str(code or ""), ("", 0.0))
        return owner == person_id and until > time.monotonic()


def _reel(value: Any) -> str:
    if not isinstance(value, str) or not REEL_ID.fullmatch(value):
        raise DoorError(400, "The page didn't say which reel this is.")
    return value


class ReelDesk:
    def __init__(self, services: "Services") -> None:
        self.services = services

    def _room(self) -> Any:
        if self.services.guard.locked():
            raise DoorError(423, "Safe mode is on at the computer, so the room is closed.")
        return self.services.room

    def page(self, reel: Any, after: int = 0, *, check: bool = False) -> dict[str, Any]:
        """What was said about this reel. Looking never makes a room; the first Send does."""
        from .door import MESSAGE_KEYS, SEAT_KEYS  # door.py uses this module

        room = self._room()
        found = room.about(f"reel:{_reel(reel)}")
        messages, status = found["messages"] if found else [], room.status(check=check)
        working = status["working"]
        return {"reel": reel, "count": len(messages), "messages": [{key: message[key] for key in MESSAGE_KEYS if key in message} for message in messages[max(0, after):]],
                "seats": [{key: seat[key] for key in SEAT_KEYS if key in seat} for seat in status["seats"] if seat["id"] != SAM],
                "answering": working["seat"] if working and found and working["room"] == found["id"] else "", "busy": bool(working)}

    def send(self, body: dict[str, Any], after: int = 0) -> dict[str, Any]:
        room, reel = self._room(), _reel(body.get("reel"))
        documents, seats = body.get("documents"), body.get("seats")
        if not isinstance(documents, list) or len(documents) > MAX_DOCUMENTS or not isinstance(seats, list):
            raise DoorError(400, "Bad request.")
        texts: dict[str, str] = {}
        for item in documents:
            name, text = (item.get("name"), item.get("text")) if isinstance(item, dict) else ("", "")
            if not isinstance(name, str) or not DOCUMENT_NAME.fullmatch(name) or not isinstance(text, str):
                raise DoorError(400, "The page sent a document that can't be read.")
            if text.strip():
                texts[name] = text.replace("\r\n", "\n")
        if room.busy():
            raise RoomError("They are still answering.")
        if not str(body.get("text") or "").strip():
            raise RoomError("Write something first.")
        found = room.about(f"reel:{reel}") or room.create(topic=f"reel:{reel}", title=" ".join(f"Reel {reel}: {body.get('title') or ''}".split())[:60].rstrip(": "))
        room.replace_documents(found["id"], texts)
        room.send(found["id"], str(body["text"]), [str(seat) for seat in seats if seat != SAM])
        return self.page(reel, after)

    def stop(self) -> dict[str, Any]:
        self.services.room.stop()  # stopping always works, also in safe mode
        return {"stopping": True}

    def model(self, body: dict[str, Any]) -> dict[str, Any]:
        self._room().choose(str(body.get("seat") or ""), str(body.get("model") or ""), str(body.get("level") or ""))
        return self.page(body.get("reel"), 10 ** 9)
