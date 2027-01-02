"""The door: the assistant on your phone, and for people you add, over Tailscale.

A second, much smaller web server than the app window's own (server.py), which stays on this
computer and is never reachable from here. The door listens only on 127.0.0.1 as well;
``tailscale serve`` carries it to your own devices, encrypted, and says who is calling. It is
off until the owner turns it on.

Every request must pass, in this order:
1. it came through ``tailscale serve`` to this computer's own Tailscale name. Requests from
   the open internet (Tailscale Funnel) carry no person and are refused;
2. the person Tailscale names is on the list (people.py);
3. for anything but signing in, that same person's own session cookie.

Then the person gets a *desk*, and a desk is all they can reach:
- OwnerDesk: the owner's chats, with the usual tools and the usual approvals.
- MemberDesk: that member's own chats with the model, and the courses the owner opened to people
  who sign in (courses.py), with their own place in them. Nothing else. It holds no reference to
  folders, files, commands, memory, the vault, plugins, the screen or the network tools, and
  the model is called without any tools.

Both can talk out loud in their own chats: a recording comes in, words go out, and an answer comes
back as sound. Recordings are held in memory only. A member's are heard without the owner's
remembered names, and the owner's own cloned voice never speaks for a member.

The assistant's own pictures and movement clips, chosen on the computer, are shown to the owner only.

The owner can also use the room with outside models (room.py) from the phone: read it, add documents,
pick who answers and with which model, and send. Switching an outside seat on, sharing the app's own
notes or code, and deleting a room stay on the computer, and safe mode closes the room here too.

The owner's own website can show a room about one reel in a frame (reel.py), once the owner names that
site on the computer. The frame has a session that opens those routes only.

Settings, folders, models, safe mode and this list itself have no route here at all.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import parse_qs, urlsplit

from .attachments import MAX_UPLOAD_BYTES, clean_name
from .mathtext import plain_maths
from .agents import VOICE_RULES, DraftStream, Run, voice_note
from .avatar import CLIPS, SLOTS
from .closeup import FILES as CLOSEUP
from .courses import CourseDesk, courses_line, shown_with
from . import reel
from .doorstep import COOKIE, DOOR_PORT, HEADERS, REEL_COOKIE, DoorError, DoorServer, caller, let_go, one, own_page, session_token
from .gesture_plan import gesture_header
from .llm import LLMError
from .people import SESSION_SECONDS, People, PeopleError
from .store import ConversationStore
from .voice import VoiceError

if TYPE_CHECKING:
    from .server import Services

MAX_BODY = 256 * 1024
MAX_MESSAGE = 20_000
MAX_SOUND = 3 * 1024 * 1024  # about 95 seconds of 16 kHz mono speech
MAX_SPOKEN = 1000  # one piece; the page sends an answer a sentence or two at a time
SPEAK_WAIT_SECONDS = 30.0
TRY_AGAIN_SECONDS, STOP_TRYING_SECONDS = 2.0, 120.0  # when something else holds the port as the app opens
FILES = {
    "/": ("door.html", "text/html; charset=utf-8"),
    "/door.js": ("door.js", "text/javascript; charset=utf-8"),
    "/door.css": ("door.css", "text/css; charset=utf-8"),
    "/avatar.js": ("avatar.js", "text/javascript; charset=utf-8"),
    "/vad.js": ("vad.js", "text/javascript; charset=utf-8"),
    "/door_talk.js": ("door_talk.js", "text/javascript; charset=utf-8"),
    "/door_face.js": ("door_face.js", "text/javascript; charset=utf-8"),
    "/door_look.js": ("door_look.js", "text/javascript; charset=utf-8"),
    "/reel.js": ("reel.js", "text/javascript; charset=utf-8"),
    "/reel.css": ("reel.css", "text/css; charset=utf-8"),
    "/door_room.js": ("door_room.js", "text/javascript; charset=utf-8"),
    "/moves.js": ("moves.js", "text/javascript; charset=utf-8"),
    "/assist_core.js": ("assist_core.js", "text/javascript; charset=utf-8"),
    "/logo.png": ("logo.png", "image/png"),
    "/logo-small.png": ("logo-small.png", "image/png"),
    "/plex-sans.woff2": ("plex-sans.woff2", "font/woff2"),
    "/plex-mono.woff2": ("plex-mono.woff2", "font/woff2"),
}

MEMBER_SYSTEM = """You are {assistant}, a helpful assistant. You are talking with {person}.

- Answer plainly and directly, and say so when you are not sure.
- In this chat you can only talk. You have no files, web, email, commands or tools here, and you can't see other people's chats. If asked for something that needs those, say you can't do it here and offer what you can do instead. Never pretend you did it.
- You don't know private things about the owner of this computer or anyone else who uses you. Say so if asked."""


def _message(text: Any) -> str:
    text = str(text or "").strip()
    if not text:
        raise DoorError(400, "Type a message first.")
    if len(text) > MAX_MESSAGE:
        raise DoorError(400, "That message is too long.")
    return text


def _row(chat: dict[str, Any], working: bool) -> dict[str, Any]:
    return {"id": chat["id"], "title": chat["title"], "updated_at": chat["updated_at"], "working": working}


SEAT_KEYS = ("id", "name", "company", "on", "problem", "answers", "limit", "models", "model", "level", "levels")
MESSAGE_KEYS = ("from", "seat", "at", "text", "error", "cut", "model", "opened", "proposals")
COURSE_EVENTS = ("links", "picture", "choices")


def _page(chat: dict[str, Any], run: Run | None) -> dict[str, Any]:
    active = run is not None and not run.done
    return {"id": chat["id"], "title": chat["title"], "turns": [{"user": turn.get("user") or "", "final": turn.get("final") or "", "shown": [event for event in turn.get("events") or [] if event.get("type") in COURSE_EVENTS]} for turn in chat["turns"]],
            "active_run": run.id if active else None, "asking": run.asked if active else ""}


class OwnerDesk:
    """The owner's chats. Leaves out chats that must stay on this computer (its own signed-in
    website, recorded network traffic) and chats started in kids' safe mode."""

    def __init__(self, services: "Services") -> None:
        self.services = services

    @staticmethod
    def _shown(chat: dict[str, Any]) -> bool:
        return not (chat.get("safe") or chat.get("private") or chat.get("packets"))

    def _chat(self, chat_id: str) -> dict[str, Any]:
        chat = self.services.conversations.get(chat_id)
        if not self._shown(chat):
            raise KeyError("That chat stays on the computer. Open it there.")
        return chat

    def _latest(self, chat_id: str) -> Run | None:
        return self.services.runs.get(self.services.active_by_conversation.get(chat_id, ""))

    def chats(self) -> list[dict[str, Any]]:
        rows = []
        for item in self.services.conversations.list():
            if item.get("archived"):
                continue
            try:
                self._chat(item["id"])
            except (KeyError, ValueError):
                continue
            run = self._latest(item["id"])
            rows.append(_row(item, run is not None and not run.done))
        return rows

    def create(self) -> dict[str, Any]:
        return {"id": self.services.conversations.create()["id"]}

    def get(self, chat_id: str) -> dict[str, Any]:
        return _page(self._chat(chat_id), self._latest(chat_id))

    def delete(self, chat_id: str) -> bool:
        self._chat(chat_id)
        return self.services.conversations.delete(chat_id)

    def send(self, chat_id: str, text: str, voice: bool = False) -> Run:
        self._chat(chat_id)
        return self.services.start_chat(chat_id, _message(text), voice=voice, away=True)

    def can_talk(self) -> dict[str, bool]:
        return self.services.speech_ready(owner=True)

    def warm(self) -> None:
        self.services.warm_away(owner=True)

    def hear(self, chat_id: str, sound: bytes) -> str:
        self._chat(chat_id)
        services = self.services
        hints = "\n".join(part for part in (services.memory.load(), services.conversations.memory(chat_id)) if part)
        return services.hear_away(sound, chat_id, hints=hints, held=services.spoken_language, turns=services.turn_language)

    def speak(self, chat_id: str, text: str) -> bytes:
        self._chat(chat_id)
        return self.services.speak_away(text, self.services.spoken_language.get(chat_id), owner=True)

    def look(self) -> dict[str, Any]:
        """How the assistant looks on the computer: which clips and pictures there are."""
        full = self.services.avatar.away(str(self.services.settings.load().get("avatar_body_pose") or "stand"))
        return {**full, "closeup": self.services.closeup.info()}

    def look_file(self, name: str) -> tuple[bytes, str]:
        return self.services.closeup.file(name) if name in CLOSEUP else self.services.avatar.away_file(name)

    # -- the room with outside models ---------------------------------------------------------
    def _room(self) -> Any:
        if self.services.guard.locked():
            raise DoorError(423, "Safe mode is on at the computer, so the room is closed.")
        return self.services.room

    @staticmethod
    def _room_seats(status: dict[str, Any]) -> dict[str, Any]:
        return {"seats": [{key: seat[key] for key in SEAT_KEYS if key in seat} for seat in status["seats"]], "working": status["working"],
                "max_rounds": status["max_rounds"], "project": bool(status["project"]["on"]), "files": status["files"]["on"]}

    def _room_page(self, room: dict[str, Any], after: int = 0) -> dict[str, Any]:
        """Only what is new since the phone last looked, and what is shared by name and size: the
        whole of it can be long, and the phone asks again every few seconds. Whether they are still
        answering is read before the room itself: the other way round, an answer that lands in
        between is missing from a page that says all is quiet, and the phone stops asking."""
        seats = self._room_seats(self.services.room.status())
        room = self.services.room.get(room["id"])
        view = self.services.room.view(room)
        return {"id": room["id"], "title": room["title"], "count": len(room["messages"]),
                "messages": [{key: message[key] for key in MESSAGE_KEYS if key in message} for message in room["messages"][max(0, after):]],
                "shared": [{"name": item["name"], "chars": len(item["text"]), "sam_reads": item["sam_reads"]} for item in view["shared"]], **seats}

    def rooms(self) -> dict[str, Any]:
        room = self._room()
        return {**self._room_seats(room.status(check=True)), "rooms": room.list()}

    def room_create(self) -> dict[str, Any]:
        return self._room_page(self._room().create())

    def room_get(self, room_id: str, after: int) -> dict[str, Any]:
        return self._room_page(self._room().get(room_id), after)

    def room_send(self, room_id: str, body: dict[str, Any], after: int) -> dict[str, Any]:
        seats, rounds = body.get("seats"), body.get("rounds")
        if not isinstance(seats, list) or not isinstance(rounds, int):
            raise DoorError(400, "Pick who should answer.")
        return self._room_page(self._room().send(room_id, str(body.get("text") or ""), [str(seat) for seat in seats], rounds), after)

    def room_stop(self) -> dict[str, Any]:
        self.services.room.stop()  # stopping always works, also in safe mode
        return {"stopping": True}

    def room_model(self, body: dict[str, Any]) -> dict[str, Any]:
        room = self._room()
        room.choose(str(body.get("seat") or ""), str(body.get("model") or ""), str(body.get("level") or ""))
        return self._room_seats(room.status())

    def room_plan(self) -> dict[str, Any]:
        return self._room().view_plan()

    def room_proposal(self, room_id: str, body: dict[str, Any], after: int) -> dict[str, Any]:
        if not isinstance(body.get("keep"), bool):
            raise DoorError(400, "Keep it or reject it.")
        return self._room_page(self._room().decide(room_id, str(body.get("proposal") or ""), body["keep"], str(body.get("reason") or "")), after)

    def room_unshare(self, room_id: str, name: str, after: int) -> dict[str, Any]:
        return self._room_page(self._room().unshare(room_id, name), after)

    def room_document(self, room_id: str, name: str, data: bytes, after: int) -> dict[str, Any]:
        room, name = self._room(), clean_name(name)
        refused = self.services.folders.computer.secret_name(name)
        if refused:
            raise DoorError(400, f"{name}: {refused}")
        return self._room_page(room.add_document(room_id, name, data), after)

    def run(self, run_id: str) -> Run:
        run = self.services.runs.get(run_id)
        if run is None or run.private or run.packets:
            raise KeyError("Unknown run.")
        self._chat(run.conversation_id)
        return run

    def picture(self, course_id: str, name: str) -> tuple[bytes, str]:
        return self.services.courses.picture(course_id, name)

    def answer(self, run_id: str, approval_id: str, decision: str) -> None:
        run = self.run(run_id)
        if not run.away:
            raise DoorError(409, "This was asked on the computer. Answer it there.")
        if decision not in ("allow", "deny"):  # from away, each step is allowed one at a time
            raise DoorError(400, "Allow it or don't.")
        if not run.answer(approval_id, decision):
            raise DoorError(400, "That request was already answered or has expired.")
        self.services.audit.record("command_decision", run_id=run_id, approval_id=approval_id, decision=decision, away=True)


@dataclass(frozen=True)
class Speech:
    """The parts of speech a member's desk may use, and nothing else of the app."""

    ready: Callable[[], dict[str, bool]]
    warm: Callable[[], None]
    hear: Callable[..., str]
    speak: Callable[[str, str | None], bytes]


class MemberDesk:
    """One member's own chats. Talks to the model; can do nothing else."""

    def __init__(self, folder: Path, person: dict[str, Any], *, ask: Callable[[], tuple[Any, dict[str, Any]]], record: Callable[..., None], courses: CourseDesk | None = None, assistant: Callable[[], str] = lambda: "Sam", speech: Speech | None = None) -> None:
        self.person = {"id": person["id"], "name": person["name"]}
        self.store = ConversationStore(folder)
        self.runs: dict[str, Run] = {}
        self.latest: dict[str, str] = {}
        self._ask = ask
        self._record = record
        self._courses = courses  # this person's own desk, never the owner's
        self._assistant = assistant
        self._speech = speech
        self._held: dict[str, str] = {}  # the language each of their chats is spoken in
        self._turns: dict[str, str | None] = {}
        self._lock = threading.Lock()

    def _latest(self, chat_id: str) -> Run | None:
        return self.runs.get(self.latest.get(chat_id, ""))

    def answering(self) -> bool:
        return any(not run.done for run in list(self.runs.values()))

    def chats(self) -> list[dict[str, Any]]:
        return [_row(item, (run := self._latest(item["id"])) is not None and not run.done) for item in self.store.list()]

    def create(self) -> dict[str, Any]:
        return {"id": self.store.create()["id"]}

    def get(self, chat_id: str) -> dict[str, Any]:
        return _page(self.store.get(chat_id), self._latest(chat_id))

    def delete(self, chat_id: str) -> bool:
        self.store.get(chat_id)
        run = self._latest(chat_id)
        if run is not None and not run.done:
            raise DoorError(409, "This chat is still working. Wait for it or press Stop.")
        return self.store.delete(chat_id)

    def run(self, run_id: str) -> Run:
        if run_id not in self.runs:
            raise KeyError("Unknown run.")
        return self.runs[run_id]

    def answer(self, run_id: str, approval_id: str, decision: str) -> None:
        raise DoorError(403, "Only the owner can allow steps on the computer.")

    def send(self, chat_id: str, text: str, voice: bool = False) -> Run:
        text = _message(text)
        chat = self.store.get(chat_id)
        with self._lock:
            if self.answering():
                raise DoorError(409, "Still working on your last message. Wait for it or press Stop.")
            history = [item for item in chat.get("history") or [] if item.get("role") in ("user", "assistant")]
            # A course runs on its written text, so it goes on when the model isn't running.
            lesson = self._courses.handle(chat.get("course"), text, history, self._assistant()) if self._courses else None
            client, settings = (None, {}) if lesson else self._ask()
            run = Run(chat_id)
            run.asked = text
            for old in [key for key, item in self.runs.items() if item.done][:-20]:
                self.runs.pop(old, None)
            self.runs[run.id] = run
            self.latest[chat_id] = run.id
            language = self._turns.pop(chat_id, None) if voice else None
        self._record("turn_started", run_id=run.id, person=self.person["id"], chars=len(text), **({"course": True} if lesson else {}))
        work, args = (self._teach, (run, lesson, history, text)) if lesson else (self._work, (run, client, settings, history, text, voice_note(language) if voice else ""))
        threading.Thread(target=work, args=args, name="member-turn", daemon=True).start()
        return run

    def picture(self, course_id: str, name: str) -> tuple[bytes, str]:
        if self._courses is None:
            raise KeyError("That picture isn't there.")
        return self._courses.picture(course_id, name)

    def _teach(self, run: Run, lesson: Any, history: list[dict[str, Any]], text: str) -> None:
        """One step of a course. The model is asked only what courses.py wrote for it."""
        said = ""
        shown = shown_with(lesson)
        try:
            if lesson.ask is not None:
                said = self._explain(run, lesson.ask) or lesson.fallback
            run.final = plain_maths("\n\n".join(part for part in (said, lesson.text) if part))
            for event in shown:
                run.emit(event["type"], **{key: value for key, value in event.items() if key != "type"})
            run.emit("final", text=run.final)
            self.store.save_turn(run.conversation_id, {"run_id": run.id, "user": text, "final": run.final, "events": shown},
                                 [*history, {"role": "user", "content": text}, {"role": "assistant", "content": run.final}][-200:], course=lesson.session)
            self._record("turn_finished", run_id=run.id, person=self.person["id"], stopped=run.stop.is_set(), course=True)
        except Exception as error:  # noqa: BLE001  - the turn must always end cleanly
            run.emit("error", text=f"Something went wrong inside the app ({type(error).__name__}). Your place in the course is saved.")
        finally:
            with run._cond:
                run.done = True
                run._cond.notify_all()

    def _explain(self, run: Run, messages: list[dict[str, str]]) -> str:
        from .server import ApiError

        stream = DraftStream(run, "lead")

        def on_text(piece: str) -> None:
            if run.stop.is_set():
                raise LLMError("stopped")
            stream.add(piece)

        try:
            client, _settings = self._ask()
            return str(client.chat(messages, on_text=on_text).get("content") or "").strip()
        except (LLMError, ApiError):
            if run.stop.is_set():
                return "".join(stream.parts).strip()
            stream.finish(cleared=True)
            return ""

    def can_talk(self) -> dict[str, bool]:
        return self._speech.ready() if self._speech else {"hear": False, "speak": False}

    def warm(self) -> None:
        if self._speech:
            self._speech.warm()

    def hear(self, chat_id: str, sound: bytes) -> str:
        self.store.get(chat_id)
        if self._speech is None:
            raise VoiceError("No speech here.")
        return self._speech.hear(sound, chat_id, hints="", held=self._held, turns=self._turns)

    def speak(self, chat_id: str, text: str) -> bytes:
        self.store.get(chat_id)
        if self._speech is None:
            raise VoiceError("No speech here.")
        return self._speech.speak(text, self._held.get(chat_id))

    def look(self) -> dict[str, Any]:
        return {"clips": [], "still": "", "closeup": None}  # the owner's own pictures

    def look_file(self, name: str) -> tuple[bytes, str]:
        raise KeyError("That picture isn't there.")

    def _messages(self, settings: dict[str, Any], history: list[dict[str, Any]], text: str, spoken: str = "") -> list[dict[str, Any]]:
        """spoken: the note that goes with words said out loud ('' for typed ones)."""
        system = MEMBER_SYSTEM.format(assistant=settings.get("assistant_name") or "the assistant", person=self.person["name"])
        if self._courses is not None:
            system += courses_line(self._courses.load()[0])
        if spoken:
            system += VOICE_RULES
        # About 3 characters a token, leaving room for the answer. The oldest go first.
        room = max(4000, (settings["context_size"] - settings["max_output_tokens"]) * 3 - len(system)) - len(text) - len(spoken)
        kept: list[dict[str, Any]] = []
        for item in reversed(history):
            room -= len(str(item.get("content") or ""))
            if room < 0:
                break
            kept.insert(0, {"role": item["role"], "content": str(item.get("content") or "")})
        while kept and kept[0]["role"] != "user":
            kept.pop(0)
        return [{"role": "system", "content": system}, *kept, {"role": "user", "content": text + spoken}]

    def _work(self, run: Run, client: Any, settings: dict[str, Any], history: list[dict[str, Any]], text: str, spoken: str = "") -> None:
        class Stopped(Exception):
            pass

        said: list[str] = []
        shown = [0.0]

        def on_text(piece: str) -> None:
            if run.stop.is_set():
                raise Stopped
            said.append(piece)
            if time.monotonic() - shown[0] > 0.2:
                shown[0] = time.monotonic()
                run.emit("draft", text="".join(said))

        failed = False
        try:
            run.final = plain_maths(str(client.chat(self._messages(settings, history, text, spoken), on_text=on_text).get("content") or "").strip())
        except Stopped:
            run.final = ("".join(said).strip() + "\n\n(Stopped.)").strip()
        except LLMError as error:
            failed, run.final = True, f"I couldn't reach the model: {error}"
        except Exception as error:  # noqa: BLE001  - the turn must always end cleanly
            failed, run.final = True, f"Something went wrong inside the app ({type(error).__name__})."
        run.emit("error" if failed else "final", text=run.final)
        try:
            # A failed turn is shown but not told to the model next time.
            told = history if failed else [*history, {"role": "user", "content": text}, {"role": "assistant", "content": run.final}]
            self.store.save_turn(run.conversation_id, {"run_id": run.id, "user": text, "final": run.final, "events": []}, told[-200:])
            self._record("turn_finished", run_id=run.id, person=self.person["id"], stopped=run.stop.is_set())
        finally:
            with run._cond:
                run.done = True
                run._cond.notify_all()


# What a run may show away from the computer: never the inside of a tool step.
EVENT_KEYS = {
    "draft": ("text",), "draft_cleared": (), "final": ("text",), "error": ("text",), "note": ("text",),
    "links": ("urls",), "picture": ("course", "file", "alt"), "choices": ("choices",),
    "step": ("summary", "ok"), "approval_answered": ("approval_id", "decision"),
    "approval_needed": ("approval_id", "command", "folder", "cwd", "request_kind", "warnings"),
}


class Door:
    def __init__(self, services: "Services", *, port: int = DOOR_PORT) -> None:
        self.services = services
        self.people: People = services.people
        self.port = port
        self.problem = ""
        self.httpd: DoorServer | None = None
        self._trying: threading.Timer | None = None
        self._try_until = 0.0
        self.reel_codes = reel.Codes()
        self._desks: dict[str, MemberDesk] = {}
        self._talking: dict[tuple[str, str], threading.Lock] = {}
        self._lock = threading.Lock()

    # -- open and shut ------------------------------------------------------------------
    def apply(self) -> None:
        """Open or shut the door to match the switch."""
        self._try_until = time.monotonic() + STOP_TRYING_SECONDS
        self._apply()

    def _apply(self) -> None:
        with self._lock:
            if self._trying is not None:
                self._trying.cancel()
                self._trying = None
            if not self._try_until:  # closed while this try was waiting
                return
            wanted = self.people.on()
            if wanted and self.httpd is None:
                try:
                    self.httpd = self._take_port()
                except OSError as error:
                    self.problem = f"Port {self.port} is already in use on this computer ({type(error).__name__})."
                    # The starter can be halfway through taking the port, too early to be asked for
                    # it. Without another try the phone pages stayed shut until the next restart.
                    if time.monotonic() < self._try_until:
                        self._trying = threading.Timer(TRY_AGAIN_SECONDS, self._apply)
                        self._trying.daemon = True
                        self._trying.start()
                    return
                self.port = int(self.httpd.server_address[1])
                self.problem = ""
                threading.Thread(target=self.httpd.serve_forever, name="door", daemon=True).start()
            elif not wanted:
                self._shut()

    def _take_port(self) -> DoorServer:
        """The starter (starter.py) stands here while the app is closed, and leaves when asked."""
        leaving, until = False, time.monotonic() + 5.0
        while True:
            try:
                return DoorServer(("127.0.0.1", self.port), make_door_handler(self))
            except OSError:
                leaving = leaving or let_go(self.port)
                if not leaving or time.monotonic() > until:
                    raise
                time.sleep(0.05)

    def _shut(self) -> None:
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None

    def close(self) -> None:
        self._try_until = 0.0
        with self._lock:
            if self._trying is not None:
                self._trying.cancel()
                self._trying = None
            self._shut()
        self.stop_answers()

    def stop_answers(self, person_id: str = "") -> None:
        for key, desk in list(self._desks.items()):
            if not person_id or key == person_id:
                for run in list(desk.runs.values()):
                    run.stop.set()

    def forget(self, person_id: str) -> None:
        self.stop_answers(person_id)
        self._desks.pop(person_id, None)

    def answering(self) -> bool:
        return any(desk.answering() for desk in list(self._desks.values()))

    def status(self) -> dict[str, Any]:
        return {"on": self.people.on(), "open": self.httpd is not None, "problem": self.problem, "address": self.people.address(), "site": self.people.site(), "port": self.port, "people": self.people.list()}

    # -- desks ----------------------------------------------------------------------------
    def desk(self, person: dict[str, Any]) -> OwnerDesk | MemberDesk:
        if person["role"] == "owner":
            return OwnerDesk(self.services)
        with self._lock:
            if person["id"] not in self._desks:
                self._desks[person["id"]] = MemberDesk(self.services.home / "people" / person["id"], person, ask=self.services.member_model, record=self.services.audit.record,
                                                        courses=self.services.courses.for_person(person), assistant=lambda: self.services.settings.load().get("assistant_name") or "Sam", speech=self._speech())
            return self._desks[person["id"]]


    def _speech(self) -> Speech:
        services = self.services
        return Speech(ready=lambda: services.speech_ready(owner=False), warm=lambda: services.warm_away(owner=False),
                      hear=lambda *args, **more: services.hear_away(*args, **more), speak=lambda text, language: services.speak_away(text, language, owner=False))

    def one_at_a_time(self, person_id: str, what: str) -> threading.Lock:
        """Speech is heavy work, so each person gets one recording and one spoken piece at a time."""
        with self._lock:
            return self._talking.setdefault((person_id, what), threading.Lock())


ROUTES = [(method, re.compile(f"^{pattern}$"), name) for method, pattern, name in [
    ("GET", "/api/chats", "chats"),
    ("POST", "/api/chats", "create"),
    ("GET", "/api/chats/(?P<chat>c[0-9a-f]{12})", "get"),
    ("DELETE", "/api/chats/(?P<chat>c[0-9a-f]{12})", "delete"),
    ("POST", "/api/chats/(?P<chat>c[0-9a-f]{12})/messages", "send"),
    ("POST", "/api/chats/(?P<chat>c[0-9a-f]{12})/hear", "hear"),
    ("POST", "/api/chats/(?P<chat>c[0-9a-f]{12})/speak", "speak"),
    ("POST", "/api/talk", "talk"),
    ("GET", f"/api/look/(?P<look>{'|'.join((*CLIPS, *SLOTS, *CLOSEUP))})", "look"),
    ("GET", "/api/runs/(?P<run>r[0-9a-f]{12})/events", "events"),
    ("POST", "/api/runs/(?P<run>r[0-9a-f]{12})/stop", "stop"),
    ("POST", "/api/runs/(?P<run>r[0-9a-f]{12})/approvals/(?P<approval>a[0-9a-f]{10})", "answer"),
    ("GET", "/api/courses/(?P<course>[a-z0-9][a-z0-9-]{0,39})/pictures/(?P<file>[A-Za-z0-9_-]{1,81}[.](?:png|jpg))", "picture"),
    # The owner's only (OWNER_ONLY), so the server refuses a member and not just the page.
    ("GET", "/api/rooms", "rooms"),
    ("POST", "/api/rooms", "room_create"),
    ("POST", "/api/rooms/stop", "room_stop"),
    ("POST", "/api/rooms/model", "room_model"),
    ("GET", "/api/rooms/plan", "room_plan"),
    ("GET", "/api/rooms/(?P<room>m[0-9a-f]{12})", "room_get"),
    ("POST", "/api/rooms/(?P<room>m[0-9a-f]{12})/proposals", "room_proposal"),
    ("POST", "/api/rooms/(?P<room>m[0-9a-f]{12})/messages", "room_send"),
    ("POST", "/api/rooms/(?P<room>m[0-9a-f]{12})/documents", "room_document"),
    ("POST", "/api/rooms/(?P<room>m[0-9a-f]{12})/unshare", "room_unshare"),
]]
OWNER_ONLY = {name for _, _, name in ROUTES if name.startswith("room")}

HEAR_PATH = next(pattern for _, pattern, name in ROUTES if name == "hear")
DOCUMENT_PATH = next(pattern for _, pattern, name in ROUTES if name == "room_document")


def make_door_handler(door: Door) -> type[BaseHTTPRequestHandler]:
    people, audit = door.people, door.services.audit

    class Handler(BaseHTTPRequestHandler):
        server_version = "Sam"
        sys_version = ""
        timeout = 60  # a connection that says nothing is dropped

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send(self, status: int, payload: bytes, kind: str, cookie: str = "", more: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(payload)))
            if cookie:
                self.send_header("Set-Cookie", cookie)
            for name, value in {**HEADERS, **(more or {})}.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(payload)

        def _json(self, value: Any, status: int = HTTPStatus.OK, cookie: str = "") -> None:
            self._send(status, json.dumps(value, ensure_ascii=False, default=str).encode("utf-8"), "application/json; charset=utf-8", cookie)

        def _length(self, most: int, too_long: str) -> int:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError as error:
                raise DoorError(400, "Bad request.") from error
            if not 0 <= length <= most:
                raise DoorError(413, too_long)
            return length

        def _body(self, most: int = MAX_BODY) -> dict[str, Any]:
            length = self._length(most, "That message is too long.")
            if not length:
                return {}
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise DoorError(400, "Body is not valid JSON.") from error
            if not isinstance(body, dict):
                raise DoorError(400, "Body must be a JSON object.")
            return body

        def _handle(self, method: str) -> None:
            parts = urlsplit(self.path)
            person = caller(people, self.headers)
            if method == "GET" and parts.path in FILES:
                name, kind = FILES[parts.path]
                self._send(HTTPStatus.OK, resources.files("axiom_ai_engine").joinpath("ui", name).read_bytes(), kind)
                return
            # Only a recording and a document aren't JSON, and only where each belongs.
            kind = "audio/wav" if HEAR_PATH.match(parts.path) else "application/octet-stream" if DOCUMENT_PATH.match(parts.path) else "application/json"
            if method != "GET":
                own_page(people, self.headers, kind)
            if parts.path == "/reel" or parts.path.startswith("/api/reel"):
                self._reel(person, method, parts.path, parse_qs(parts.query))
                return
            token = session_token(self.headers)
            signed_in = people.signed_in(person, token)
            if (method, parts.path) == ("GET", "/api/me"):
                assistant = door.services.settings.load().get("assistant_name") or "Sam"
                self._json({"assistant": assistant, "name": person["name"], "signed_in": signed_in, "joined": bool(person.get("password")),
                            "ready": door.services.chat_ready(), **({"role": person["role"], "talk": door.desk(person).can_talk(), "look": door.desk(person).look()} if signed_in else {})})
                return
            if method == "POST" and parts.path in ("/api/join", "/api/sign-in"):
                body = self._body()
                try:
                    token = people.join(person["id"], body.get("code"), body.get("password")) if parts.path == "/api/join" else people.sign_in(person["id"], body.get("password"))
                except PeopleError as error:
                    audit.record("door_sign_in_failed", person=person["id"])
                    raise DoorError(403, str(error)) from error
                audit.record("door_signed_in", person=person["id"])
                self._json({"ok": True}, cookie=f"{COOKIE}={token}; Path=/; Max-Age={SESSION_SECONDS}; Secure; HttpOnly; SameSite=Strict")
                return
            if not signed_in:
                raise DoorError(401, "Sign in first.")
            if (method, parts.path) == ("POST", "/api/sign-out"):
                people.sign_out(person["id"], token)
                audit.record("door_signed_out", person=person["id"])
                self._json({"ok": True}, cookie=f"{COOKIE}=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Strict")
                return
            for route_method, pattern, name in ROUTES:
                match = pattern.match(parts.path) if route_method == method else None
                if match and name in OWNER_ONLY:
                    if person["role"] != "owner":
                        break
                    self._json(self._room_answer(person, OwnerDesk(door.services), name, match.groupdict().get("room", ""), parse_qs(parts.query)))
                    return
                if match and name == "picture":
                    self._send(HTTPStatus.OK, *door.desk(person).picture(match["course"], match["file"]))
                    return
                if match and name == "look":
                    self._look(*door.desk(person).look_file(match["look"]))
                    return
                if match and name in ("hear", "speak"):
                    self._speech(person, name, match["chat"])
                    return
                if match:
                    self._json(self._desk_answer(door.desk(person), name, match.groupdict(), parse_qs(parts.query)))
                    return
            raise DoorError(404, "Not found.")

        def _reel(self, person: dict[str, Any], method: str, path: str, query: dict[str, list[str]]) -> None:
            """The room for one reel, in a frame on the owner's own website (reel.py)."""
            site = people.site()
            if person["role"] != "owner" or not site:
                raise DoorError(404, "Not found.")
            if (method, path) == ("GET", "/reel"):
                page = resources.files("axiom_ai_engine").joinpath("ui", "reel.html").read_text(encoding="utf-8").replace("{{SITE}}", site)
                self._send(HTTPStatus.OK, page.encode("utf-8"), "text/html; charset=utf-8", more={"Content-Security-Policy": HEADERS["Content-Security-Policy"].replace("frame-ancestors 'none'", f"frame-ancestors {site}")})
                return
            if (method, path) == ("POST", reel.LINK):  # from the app's own page, with its full session
                if not people.signed_in(person, session_token(self.headers)):
                    raise DoorError(401, "Sign in first.")
                self._json({"code": door.reel_codes.make(person["id"])})
                return
            if (method, path) == ("POST", reel.SIGN_IN):
                if not door.reel_codes.use(person["id"], self._body().get("code")):
                    audit.record("door_sign_in_failed", person=person["id"])
                    raise DoorError(403, "That took too long. Press Connect again.")
                token = people.open_narrow_session(person["id"], reel.SESSION)
                audit.record("door_signed_in", person=person["id"], only=reel.SESSION)
                # In a frame on another site a cookie has to be SameSite=None. Partitioned ties it to that site.
                self._json({"ok": True}, cookie=f"{REEL_COOKIE}={token}; Path=/; Max-Age={SESSION_SECONDS}; Secure; HttpOnly; SameSite=None; Partitioned")
                return
            if not people.signed_in(person, session_token(self.headers, REEL_COOKIE), reel.SESSION):
                raise DoorError(401, "Connect first.")
            name, desk = reel.ROUTES.get((method, path)), reel.ReelDesk(door.services)
            text = (query.get("after") or ["0"])[0]
            after = int(text) if text.isdecimal() else 0
            if name == "page":
                self._json(desk.page((query.get("reel") or [""])[0], after, check=query.get("check") == ["1"]))
            elif name == "send":
                self._json(desk.send(self._body(reel.MAX_REEL_BODY), after))
            elif name == "model":
                self._json(desk.model(self._body()))
            elif name == "stop":
                self._json(desk.stop())
            else:
                raise DoorError(404, "Not found.")

        def _look(self, data: bytes, kind: str) -> None:
            """A clip or picture. The phone may keep it, but asks (signed in) each time if it still counts."""
            tag = f'"{hashlib.sha256(data).hexdigest()[:32]}"'
            more = {"Cache-Control": "private, no-cache", "ETag": tag}
            if one(self.headers, "If-None-Match") == tag:
                self._send(HTTPStatus.NOT_MODIFIED, b"", kind, more=more)
            else:
                self._send(HTTPStatus.OK, data, kind, more=more)

        def _speech(self, person: dict[str, Any], name: str, chat_id: str) -> None:
            desk = door.desk(person)
            turn = door.one_at_a_time(person["id"], name)
            if name == "hear":
                sound = self.rfile.read(self._length(MAX_SOUND, "That was too long. Keep it under a minute and a half."))
                text = ""
            else:
                sound, text = b"", str(self._body().get("text") or "").strip()
                if not text or len(text) > MAX_SPOKEN:
                    raise DoorError(400, "Send one or two sentences at a time.")
            if not turn.acquire(timeout=0 if name == "hear" else SPEAK_WAIT_SECONDS):
                raise DoorError(409, "Still working on the last thing you said." if name == "hear" else "Still speaking the last part.")
            try:
                if name == "hear":
                    self._json({"text": desk.hear(chat_id, sound)})
                    return
                audio = desk.speak(chat_id, text)
                self._send(HTTPStatus.OK if audio else HTTPStatus.NO_CONTENT, audio, "audio/wav", more={"X-Move": gesture_header(text, audio) if audio else ""})
            except VoiceError as error:  # its words can name files on the computer
                audit.record("door_speech_failed", person=person["id"], what=name, kind=type(error).__name__)
                raise DoorError(503, "Speech isn't working on the computer right now. Look at Settings > Voice there." if person["role"] == "owner" else "Speech isn't working right now. You can still type.") from error
            finally:
                turn.release()

        def _room_answer(self, person: dict[str, Any], desk: OwnerDesk, name: str, room_id: str, query: dict[str, list[str]]) -> Any:
            text = (query.get("after") or ["0"])[0]
            after = int(text) if text.isdecimal() else 0
            if name in ("rooms", "room_create", "room_stop", "room_plan"):
                return getattr(desk, name)()
            if name == "room_get":
                return desk.room_get(room_id, after)
            if name == "room_document":
                turn = door.one_at_a_time(person["id"], name)
                if not turn.acquire(blocking=False):
                    raise DoorError(409, "Still reading the last document.")
                try:
                    data = self.rfile.read(self._length(MAX_UPLOAD_BYTES, f"That is too big. The limit is {MAX_UPLOAD_BYTES // 1024 ** 2} MB."))
                    return desk.room_document(room_id, (query.get("name") or [""])[0], data, after)
                finally:
                    turn.release()
            body = self._body()
            if name == "room_model":
                return desk.room_model(body)
            if name == "room_proposal":
                return desk.room_proposal(room_id, body, after)
            if name == "room_unshare":
                return desk.room_unshare(room_id, str(body.get("name") or ""), after)
            return desk.room_send(room_id, body, after)

        def _desk_answer(self, desk: OwnerDesk | MemberDesk, name: str, ids: dict[str, str], query: dict[str, list[str]]) -> Any:
            if name == "chats":
                return {"chats": desk.chats()}
            if name == "create":
                return desk.create()
            if name == "get":
                return desk.get(ids["chat"])
            if name == "delete":
                return {"deleted": desk.delete(ids["chat"])}
            if name == "send":
                body = self._body()
                return {"run_id": desk.send(ids["chat"], body.get("text"), voice=body.get("spoken") is True).id}
            if name == "talk":
                desk.warm()
                return {"ok": True}
            if name == "stop":
                desk.run(ids["run"]).stop.set()
                return {"stopping": True}
            if name == "answer":
                desk.answer(ids["run"], ids["approval"], str(self._body().get("decision") or ""))
                return {"ok": True}
            run = desk.run(ids["run"])
            after = (query.get("after") or ["0"])[0]
            events = run.events_after(int(after) if after.isdigit() else 0, 20.0)
            desk.run(ids["run"])  # it may have become a chat that stays on the computer
            seen = events[-1]["seq"] if events else (int(after) if after.isdigit() else 0)
            # A draft holds the whole answer so far, so only the newest one is worth sending.
            newest = max((event["seq"] for event in events if event["type"] == "draft"), default=0)
            shown = [{"type": event["type"], **{key: event.get(key) for key in EVENT_KEYS[event["type"]]}} for event in events if event["type"] in EVENT_KEYS and (event["type"] != "draft" or event["seq"] == newest)]
            return {"events": shown, "after": seen, "done": run.done}

        def _dispatch(self, method: str) -> None:
            from .server import ApiError

            try:
                self._handle(method)
            except (DoorError, ApiError) as error:
                self._json({"error": error.message}, error.status)
            except KeyError as error:
                self._json({"error": str(error).strip("'\"")}, HTTPStatus.NOT_FOUND)
            except ValueError as error:
                self._json({"error": str(error)}, HTTPStatus.BAD_REQUEST)
            except (ConnectionError, TimeoutError):
                pass  # the phone went away
            except Exception as error:  # noqa: BLE001  - say nothing about the inside
                audit.record("door_error", kind=type(error).__name__)
                self._json({"error": "Something went wrong inside the app."}, HTTPStatus.INTERNAL_SERVER_ERROR)

        def do_GET(self) -> None:
            self._dispatch("GET")

        def do_POST(self) -> None:
            self._dispatch("POST")

        def do_DELETE(self) -> None:
            self._dispatch("DELETE")

    return Handler
