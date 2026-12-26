"""Who may use the assistant from another device, and how they prove it.

One owner and any number of members. Everything is kept in ``people.json`` in the app's data
folder: names, each person's Tailscale sign-in name, a hash of their password and hashes of
their open sessions. Never a password, a code or a session in the clear.

People are added on this computer only. Adding someone gives a one-time code; they use it
once, from their own device, to choose their own password.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from .fileio import atomic_write_json, read_text_shared

ROLES = ("owner", "member")
LOGIN = re.compile(r"^[^\s@]{1,100}@[^\s@]{1,150}$")
ADDRESS = re.compile(r"^(?=.{8,259}$)([a-z0-9]([a-z0-9-]*[a-z0-9])?\.){2,}ts\.net(:[1-9][0-9]{1,4})?$")
SITE = re.compile(r"^https://(?=.{4,253}$)([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$")
CODE_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no look-alikes
CODE_SECONDS = 72 * 3600
SESSION_SECONDS = 30 * 86400
MAX_SESSIONS = 10
MIN_PASSWORD = 10
PBKDF2_ROUNDS = 600_000
MAX_TRIES = 5
WAIT_SECONDS = 60


class PeopleError(ValueError):
    pass


def _slow_hash(secret: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ROUNDS).hex()


def _session_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _plain_code(code: Any) -> str:
    return re.sub(r"[\s-]", "", str(code or "")).upper()


class People:
    def __init__(self, home: Path, *, clock: Callable[[], float] = time.time) -> None:
        self.path = Path(home) / "people.json"
        self._clock = clock
        self._lock = threading.RLock()
        self._tries: dict[str, list[float]] = {}

    def _load(self) -> dict[str, Any]:
        """A missing or damaged file means the door is shut and nobody is on the list."""
        try:
            data = json.loads(read_text_shared(self.path))
        except (OSError, json.JSONDecodeError):
            data = {}
        data = data if isinstance(data, dict) else {}
        people = data.get("people")
        return {"on": data.get("on") is True, "address": str(data.get("address") or ""), "site": str(data.get("site") or ""),
                "people": [item for item in people if isinstance(item, dict) and item.get("role") in ROLES] if isinstance(people, list) else []}

    # -- the switch and the address ---------------------------------------------------
    def on(self) -> bool:
        return self._load()["on"]

    def address(self) -> str:
        return self._load()["address"]

    def site(self) -> str:
        """The owner's own website that may show the reel room in a frame (reel.py). '' for none."""
        return self._load()["site"]

    def set_site(self, site: str) -> None:
        site = str(site or "").strip().lower().rstrip("/")
        if site and not SITE.match(site):
            raise PeopleError("Give only the website's own address, like https://www.example.com.")
        with self._lock:
            data = self._load()
            data["site"] = site
            atomic_write_json(self.path, data)

    def set_up(self, *, on: bool, address: str) -> None:
        address = re.sub(r"^https://", "", str(address or "").strip().lower()).rstrip("/")
        address = address.removesuffix(":443")
        if address and not ADDRESS.match(address):
            raise PeopleError("The address is this computer's Tailscale name and port, like sam.your-network.ts.net:8444.")
        if address.endswith((":8443", ":10000")):
            # Two of the three ports Tailscale can open to everyone (the third, 443, is the usual one).
            raise PeopleError("Pick another port, like 8444. Tailscale can open that one to the public internet.")
        if on and not address:
            raise PeopleError("Give this computer's Tailscale name first.")
        with self._lock:
            data = self._load()
            data.update(on=bool(on), address=address)
            atomic_write_json(self.path, data)

    # -- the list ---------------------------------------------------------------------
    def list(self) -> list[dict[str, Any]]:
        """For the Settings page: no hashes."""
        now = self._clock()
        return [{"id": person["id"], "name": person["name"], "login": person["login"], "role": person["role"],
                 "joined": bool(person.get("password")), "code_waiting": bool(person.get("code")) and person.get("code_until", 0) > now,
                 "sessions": len([item for item in person.get("sessions") or [] if item["until"] > now])}
                for person in self._load()["people"]]

    def by_login(self, login: str) -> dict[str, Any] | None:
        login = str(login or "").strip().lower()
        return next((person for person in self._load()["people"] if login and person["login"] == login), None)

    def _new_code(self, person: dict[str, Any]) -> str:
        code = "".join(secrets.choice(CODE_LETTERS) for _ in range(12))
        person["code_salt"] = os.urandom(16).hex()
        person["code"] = _slow_hash(code, person["code_salt"])
        person["code_until"] = self._clock() + CODE_SECONDS
        return "-".join(code[i:i + 4] for i in range(0, 12, 4))

    def add(self, name: Any, login: Any, role: str) -> tuple[dict[str, Any], str]:
        name = " ".join(str(name or "").split())
        login = str(login or "").strip().lower()
        if not name or len(name) > 60 or not name.isprintable():
            raise PeopleError("Give the person's name (up to 60 characters).")
        if not LOGIN.match(login):
            raise PeopleError("Give the email address they sign in to Tailscale with.")
        if role not in ROLES:
            raise PeopleError("A person is the owner or a member.")
        with self._lock:
            data = self._load()
            if any(person["login"] == login for person in data["people"]):
                raise PeopleError("That sign-in is already on the list.")
            if role == "owner" and any(person["role"] == "owner" for person in data["people"]):
                raise PeopleError("There is already an owner. Everyone else is a member.")
            person = {"id": f"u{uuid4().hex[:10]}", "name": name, "login": login, "role": role, "sessions": []}
            code = self._new_code(person)
            data["people"].append(person)
            atomic_write_json(self.path, data)
        return person, code

    def _change(self, person_id: str, change: Callable[[dict[str, Any]], Any]) -> Any:
        with self._lock:
            data = self._load()
            person = next((item for item in data["people"] if item["id"] == person_id), None)
            if person is None:
                raise KeyError("That person is not on the list.")
            result = change(person)
            atomic_write_json(self.path, data)
            return result

    def reset(self, person_id: str) -> str:
        """Signs them out everywhere, forgets their password and gives a new one-time code."""
        def change(person: dict[str, Any]) -> str:
            person["sessions"] = []
            person.pop("password", None)
            return self._new_code(person)
        return self._change(person_id, change)

    def remove(self, person_id: str) -> None:
        with self._lock:
            data = self._load()
            kept = [item for item in data["people"] if item["id"] != person_id]
            if len(kept) == len(data["people"]):
                raise KeyError("That person is not on the list.")
            data["people"] = kept
            atomic_write_json(self.path, data)

    # -- signing in ---------------------------------------------------------------------
    def _count_try(self, person_id: str) -> None:
        """Counted before the check, so tries sent at the same moment can't slip past."""
        now = self._clock()
        with self._lock:
            tries = [when for when in self._tries.get(person_id, []) if now - when < WAIT_SECONDS]
            if len(tries) >= MAX_TRIES:
                raise PeopleError(f"Too many tries. Wait {WAIT_SECONDS} seconds.")
            self._tries[person_id] = [*tries, now]

    def _open_session(self, person: dict[str, Any], only: str = "") -> str:
        """only: what the session is good for, when that isn't everything."""
        token, now = secrets.token_urlsafe(32), self._clock()
        live = [item for item in person.get("sessions") or [] if item["until"] > now]
        same = [item for item in live if item.get("only", "") == only]
        person["sessions"] = [*(item for item in live if item not in same), *same[-(MAX_SESSIONS - 1):], {"hash": _session_hash(token), "until": now + SESSION_SECONDS, **({"only": only} if only else {})}]
        return token

    def open_narrow_session(self, person_id: str, only: str) -> str:
        """For someone who is signed in already (door.py checks that)."""
        return self._change(person_id, lambda person: self._open_session(person, only))

    def join(self, person_id: str, code: Any, password: Any) -> str:
        password = str(password or "")
        if not MIN_PASSWORD <= len(password) <= 200:
            raise PeopleError(f"Choose a password of at least {MIN_PASSWORD} characters.")
        self._count_try(person_id)

        def change(person: dict[str, Any]) -> str:
            good = bool(person.get("code")) and person.get("code_until", 0) > self._clock() and hmac.compare_digest(_slow_hash(_plain_code(code), person["code_salt"]), person["code"])
            if not good:
                raise PeopleError("That code is wrong or has expired. Ask for a new one.")
            for key in ("code", "code_salt", "code_until"):
                person.pop(key, None)
            person["salt"] = os.urandom(16).hex()
            person["password"] = _slow_hash(password, person["salt"])
            person["sessions"] = []
            return self._open_session(person)
        token = self._change(person_id, change)
        self._tries.pop(person_id, None)
        return token

    def sign_in(self, person_id: str, password: Any) -> str:
        self._count_try(person_id)

        def change(person: dict[str, Any]) -> str:
            if not person.get("password") or not hmac.compare_digest(_slow_hash(str(password or "")[:200], person["salt"]), person["password"]):
                raise PeopleError("Wrong password.")
            return self._open_session(person)
        token = self._change(person_id, change)
        self._tries.pop(person_id, None)
        return token

    def signed_in(self, person: dict[str, Any], token: str, only: str = "") -> bool:
        wanted, now = _session_hash(token or ""), self._clock()
        return any(hmac.compare_digest(item["hash"], wanted) and item["until"] > now and item.get("only", "") == only for item in person.get("sessions") or [])

    def sign_out(self, person_id: str, token: str) -> None:
        def change(person: dict[str, Any]) -> None:
            person["sessions"] = [item for item in person.get("sessions") or [] if item["hash"] != _session_hash(token)]
        self._change(person_id, change)
