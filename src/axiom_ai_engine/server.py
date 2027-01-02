"""The local web server behind the app window.

It listens only on 127.0.0.1 (phones use the separate door.py). Every API call must carry the random session token that
is written into the page when it loads, and the Host header must be this server, so
other web pages open in a browser can't drive the app.
"""

from __future__ import annotations

import base64
import hmac
import math
import json
import re
import secrets
import shutil
import struct
import threading
import time
import webbrowser
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from .mathtext import plain_maths
from . import APP_NAME, __version__, panel
from .agents import ask_part, turn_record, SCREEN_STEPS, AgentTeam, DraftStream, Run, lead_system, memory_block, rules_block, run_turn
from .artifacts import ArtifactServer, ArtifactStore, ChatArtifacts, artifacts_note, file_for, render
from .brain import FileIndex
from .audit import AuditLog
from .attachments import MAX_UPLOAD_BYTES, AttachmentStore, clean_name as clean_file_name
from .closeup import Closeup
from .commands import CommandRunner
from .config import SettingsError, SettingsStore
from .computer import Computer
from .desktop import DesktopError, clean_url, open_desktop
from .engine import EngineError, EngineManager, list_external_models
from .door import Door
from .folders import OTHER_ID, FileTools, FolderError, FolderRegistry
from .avatar import AvatarError, AvatarStore
from .face_live import FaceError, LiveFace, mood_for
from .gesture_plan import gesture_header
from .claude_line import ClaudeLine
from .guard import Guard, GuardError, safe_reply
from .people import People
from .remote import FallbackClient, ModelKey, RemoteModel
from .photo import PhotoError, PhotoReader
from .room import ClaudeSeat, Room
from .other_computer import OtherComputer, PairingCode
from .prefsync import PrefSync
from .gpustat import computer_name, local_gpus, remote_gpus, report_url
from .security_report import ReportError, SecurityReport
from .traffic import TrafficWatch
from .wall import SecurityWall
from .sealed_net import NetError
from .sealed_vm import SealedBrowser, SealedError
from .sysinfo import SystemInfo
from .selfcheck import Hooks, OverlaySkills, SelfCheck
from .shadow import Shadow
from .hardware import detect
from .jobs import GpuArbiter, Handler, JobError, JobQueue
from .llm import ChatClient, LLMError
from .lookup import SearchKey
from .plugins import PluginBroker, PluginError
from .courses import CourseError, courses_line, shown_with
from .lessons import GaveWay, LessonBook, LessonError
from .skills import SkillError, SkillLibrary
from .models import ModelError, ModelLibrary, default_search_folders, find_gguf_files, find_llama_server
from .exams import ExamDesk
from .evals import EvalError, EvalRunner, EvalCase, load_tests
from .store import CHAT_FLAGS, ConversationStore, MemoryStore, ProjectStore, read_rules
from .talkover import MAX_TALK_BYTES, TalkOverDetector
from .turn import MAX_TURN_BYTES, TurnDetector
from .voice import KOKORO_NAME, MAX_AUDIO_BYTES, SpeechToText, TextToSpeech, VoiceError, clean_for_speech, describe_kokoro_voice, kokoro_available, settle_language, silent_wav, speech_chunks, SURE_LANGUAGE

MAX_BODY_BYTES = 2 * 1024 * 1024
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/attach.js": ("attach.js", "text/javascript; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/richtext.js": ("richtext.js", "text/javascript; charset=utf-8"),
    "/vad.js": ("vad.js", "text/javascript; charset=utf-8"),
    "/avatar.js": ("avatar.js", "text/javascript; charset=utf-8"),
    "/claude.js": ("claude.js", "text/javascript; charset=utf-8"),
    "/security_report.js": ("security_report.js", "text/javascript; charset=utf-8"),
    "/wall.js": ("wall.js", "text/javascript; charset=utf-8"),
    "/wall.css": ("wall.css", "text/css; charset=utf-8"),
    "/courses.js": ("courses.js", "text/javascript; charset=utf-8"),
    "/artifacts.js": ("artifacts.js", "text/javascript; charset=utf-8"),
    "/artifacts.css": ("artifacts.css", "text/css; charset=utf-8"),
    "/sealed.js": ("sealed.js", "text/javascript; charset=utf-8"),
    "/people.js": ("people.js", "text/javascript; charset=utf-8"),
    "/room.js": ("room.js", "text/javascript; charset=utf-8"),
    "/room.css": ("room.css", "text/css; charset=utf-8"),
    "/sam.js": ("sam.js", "text/javascript; charset=utf-8"),
    "/assist.html": ("assist.html", "text/html; charset=utf-8"),
    "/assist.js": ("assist.js", "text/javascript; charset=utf-8"),
    "/moves.js": ("moves.js", "text/javascript; charset=utf-8"),
    "/assist_core.js": ("assist_core.js", "text/javascript; charset=utf-8"),
    "/osap.html": ("osap.html", "text/html; charset=utf-8"),
    "/photo.js": ("photo.js", "text/javascript; charset=utf-8"),
    "/osap.js": ("osap.js", "text/javascript; charset=utf-8"),
    "/osap.css": ("osap.css", "text/css; charset=utf-8"),
    "/terminal.html": ("terminal.html", "text/html; charset=utf-8"),
    "/terminal.js": ("terminal.js", "text/javascript; charset=utf-8"),
    "/terminal.css": ("terminal.css", "text/css; charset=utf-8"),
    "/assist.css": ("assist.css", "text/css; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/logo.png": ("logo.png", "image/png"),
    "/logo-small.png": ("logo-small.png", "image/png"),
    "/plex-sans.woff2": ("plex-sans.woff2", "font/woff2"),
    "/plex-mono.woff2": ("plex-mono.woff2", "font/woff2"),
}
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


class RawResponse:
    """A route answer that is not JSON (spoken audio)."""

    def __init__(self, payload: bytes, content_type: str, headers: dict[str, str] | None = None) -> None:
        self.payload = payload
        self.content_type = content_type
        self.headers = headers or {}


# The page asks for these by itself, so they must not count as the owner being there:
# otherwise safe mode would never lock again on its own.
BACKGROUND_ROUTES = {"/api/claude-line/messages", "/api/room/progress"}

RAW_UPLOAD_ROUTES = {"/api/voice/transcribe": ("audio/wav", MAX_AUDIO_BYTES), "/api/voice/turn": ("audio/wav", MAX_TURN_BYTES), "/api/voice/talkover": ("application/octet-stream", MAX_TALK_BYTES), "/api/attachments": ("application/octet-stream", MAX_UPLOAD_BYTES), "/api/room/document": ("application/octet-stream", MAX_UPLOAD_BYTES)}


DOCUMENT_ROUTES = {"/api/attachments", "/api/room/document"}  # of those, the ones that take a file and not a recording

PRIVATE_KEEP_SECONDS = 15 * 60
LESSON_IDLE_SECONDS = 120  # nobody has used her for this long before she writes a lesson


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _compact_history(history: list[dict[str, Any]], limit: int = 4000) -> list[dict[str, Any]]:
    """Keep saved chat history small: long tool results are shortened."""

    result = []
    for item in history:
        copy = dict(item)
        if copy.get("role") == "tool" and len(str(copy.get("content") or "")) > limit:
            copy["content"] = str(copy["content"])[:limit] + " [...shortened when saved]"
        result.append(copy)
    return result[-200:]


METER_SECONDS = 4.0  # the top bar's graphics readings are at most this old

# What still works while the app is locked (safe mode, see guard.py). Everything else
# answers 423 until the owner unlocks with the PIN. "<chat>" and "<run>" routes are also
# limited to chats started in safe mode.
LOCKED_ROUTES: list[tuple[str, re.Pattern[str], str]] = [
    (method, re.compile(f"^{pattern}$"), scope)
    for method, pattern, scope in [
        ("GET", "/api/state", ""),
        ("GET", "/api/guard", ""),
        ("POST", "/api/guard/unlock", ""),
        ("POST", "/api/guard/lock", ""),
        ("GET", "/api/avatar", ""),
        ("GET", "/api/avatar/fullbody", ""),
        ("GET", "/api/avatar/(sitting|sitting-work)", ""),
        ("GET", "/api/avatar/mouths", ""),
        ("GET", "/api/avatar/clips(/(idle|shift|work|work2|work3|work4|sit|sit-shift|talk|explain|emphasis|question|concern|warm|count))?", ""),
        ("GET", "/api/face/(status|still|idle|frames)", ""),
        ("POST", "/api/face/(start|begin|end|cancel|clock)", ""),
        ("POST", "/api/engine/start", ""),
        ("GET", "/api/voice/(status|voices)", ""),
        ("POST", "/api/voice/(transcribe|turn|talkover|warm|stop|speak)", ""),
        ("POST", "/api/conversations", ""),
        ("GET", "/api/conversations/(?P<conversation_id>c[0-9a-f]{12})", "chat"),
        ("POST", "/api/conversations/(?P<conversation_id>c[0-9a-f]{12})", "chat"),
        ("POST", "/api/conversations/(?P<conversation_id>c[0-9a-f]{12})/messages", "chat"),
        ("GET", "/api/runs/(?P<run_id>r[0-9a-f]{12})/events", "run"),
        ("POST", "/api/runs/(?P<run_id>r[0-9a-f]{12})/stop", "run"),
    ]
]


class Services:
    def __init__(self, home: Path, *, client_factory: Callable[[str, str, dict[str, Any]], ChatClient] | None = None, job_handlers: dict[str, Handler] | None = None) -> None:
        self.home = home
        self.settings = SettingsStore(home)
        vault = lambda: self.settings.load().get("memory_vault") or ""  # noqa: E731
        self.pairing_codes = (PairingCode(home), PairingCode(home, second=True))
        self.folders = FolderRegistry(home, vault, Computer(self.settings.load, [Path(__file__).resolve().parents[2], home]), tuple(
            OtherComputer(self.settings.load, code, lambda: self.guard.locked(), second=bool(at)) for at, code in enumerate(self.pairing_codes)))
        self.files = FileTools(self.folders, home / "backups")
        self.commands = CommandRunner(self.files)
        self.audit = AuditLog(home)
        self.avatar = AvatarStore(home)
        self.face = LiveFace(home)
        self.closeup = Closeup(home, self.face, say=lambda text: self.tts.synthesize(text, self.settings.load()), quiet=self._unused, record=self.audit.record)
        self.conversations = ConversationStore(home)
        self.artifacts = ArtifactStore(home)
        self.attachments = AttachmentStore(home)
        self.attachments.sweep(self.conversations.root)
        self.guard = Guard(home)
        self.sealed = SealedBrowser(home, self.settings.load, self.guard.locked, self.audit.record)
        self.desktop = open_desktop(locked=self.guard.locked, settings=self.settings.load, own_profile=str((home / "own-browser").resolve()), sealed=self.sealed)
        self.desktop.guard_own()
        self.claude = ClaudeLine(home, self.guard.locked)
        self.security = SecurityReport(home, self.guard.locked)
        self.photos = PhotoReader(self.private_reader, ClaudeSeat(), self.home / "photo-seat" / "empty")
        self.room = Room(
            home, locked=self.guard.locked, record=self.audit.record, sam_ready=self.chat_ready,
            sam_name=lambda: self.settings.load().get("assistant_name") or "the assistant",
            ask_sam=lambda messages: self.model_client(self.settings.load()).chat(messages).get("content") or "",
            # About 3 characters to a token for code and JSON, less the room her answer needs.
            sam_chars=lambda: max(4000, (self.settings.load()["context_size"] - self.settings.load()["max_output_tokens"] - 1000) * 3),
            # Sealed cases (casebench.py) sit in a folder of their own: the daily check never runs them, and the room refuses them too.
            tests=lambda: load_tests(self.tests_folder())[0] + load_tests(self.tests_folder() / "sealed")[0], scores=lambda: self.evals.results(),
            project_folder=lambda: self.claude.status()["folder"])
        self.projects = ProjectStore(home)
        self.memory = MemoryStore(home, vault)
        self.brain = FileIndex(home, self.folders, vault)
        self.shadow = Shadow(home, self.brain, self.settings.load, answering=self.answering)
        self.library = ModelLibrary(home)
        self.skills = SkillLibrary(home)
        self.lessons = LessonBook(home, self.skills, conversation=self.conversations.get, memory=self.memory.load, audit=self.audit.record)
        self.courses = ExamDesk(home)
        self.plugins = PluginBroker(home)
        self.search_key = SearchKey(home)
        self.engine = EngineManager(home, self.library)
        self.model_key = ModelKey(home)
        self.engine.key = self.model_key.get
        # A second model for the owner's own chats (settings owner_model_*). Separate process,
        # so switching back to the usual model is instant.
        self.owner_engine = EngineManager(home, self.library)
        self.remote = RemoteModel(self.settings.load, self.model_key)
        self.remote.on_check = self._remote_checked
        self._computer_name = computer_name()
        self.wall = SecurityWall(home, name=lambda: self._computer_name, others=self.folders.others, locked=self.guard.locked)
        self.traffic = TrafficWatch(home)
        self._meters: tuple[float, dict[str, Any]] | None = None
        self._meters_lock = threading.Lock()
        self.private_until = float("-inf")  # until then this computer's model stays loaded for a private chat
        self.parked_for_remote = False  # this computer's model was unloaded for the other's
        self.stt = SpeechToText(home)
        self.turn = TurnDetector()
        self.talkover = TalkOverDetector()
        self.tts = TextToSpeech(home)
        self.arbiter = GpuArbiter(self._yield_gpu, self.engine.resume_after_gpu)
        self.jobs = JobQueue(home, self.arbiter, job_handlers)
        self.evals = EvalRunner(home)
        self.runs: dict[str, Run] = {}
        self.active_by_conversation: dict[str, str] = {}
        # Spoken language per chat (whisper code), and the one heard for the next spoken turn.
        self.spoken_language: dict[str, str] = {}
        self.turn_language: dict[str, str | None] = {}
        self._warming = threading.Lock()
        self.speaking_language: str | None = None  # of the latest spoken turn: picks the voice that reads it
        self._lock = threading.Lock()
        self._hardware: dict[str, Any] | None = None
        self.switching: dict[str, str] = {}
        self.client_factory = client_factory or (lambda url, model, settings: ChatClient(
            url, model, temperature=settings["temperature"], max_tokens=settings["max_output_tokens"], thinking=settings["model_thinking"],
            api_key=self.model_key.get(), remote=bool(url) and url == settings.get("remote_model_url")))
        # Always watching: an address added later (by Settings, or straight into
        # settings.json) is picked up within 30 s, without reopening Sam. With no address it
        # only reads settings; it never touches the network.
        self.remote.start()
        for other in self.folders.others:
            other.start()
        self.opened = time.monotonic()
        self.last_activity = 0.0  # time.monotonic() of the person's last chat or voice
        self.selfcheck = SelfCheck(home, Hooks(
            settings=self.settings.load, health=self.health_checks, load_tests=lambda: load_tests(self.tests_folder())[0],
            run_tests=self._run_tests_now, stop_tests=self.evals.stop, editable_skills=self._own_skills,
            ask_model=lambda messages: self.model_client(self.settings.load()).chat(messages).get("content") or "",
            can_run=self.idle_for_self_check, audit=self.audit.record, check_lesson=self.lessons.check_one))
        self.selfcheck.start_schedule()
        self._closing = threading.Event()
        threading.Thread(target=self._lesson_loop, name="lessons", daemon=True).start()
        threading.Thread(target=self._question_loop, name="room-questions", daemon=True).start()
        self.prefsync = PrefSync(home, self.settings, self.audit.record)
        self.system_info = SystemInfo()
        self.people = People(home)
        self.courses.members = lambda: [person for person in self.people.list() if person["role"] == "member"]
        self.door = Door(self)  # shut until app.py opens it, and then only if it is switched on

    def stop_work(self, wait: float = 5.0) -> None:
        """The app is closing: end every answer and what it started, so no command or scan
        carries on with no window and no Stop button."""
        self._closing.set()
        for run in list(self.runs.values()):
            run.stop.set()
        self.room.stop()
        self.photos.stop()
        self.door.close()
        self.commands.terminal.close()
        until = time.monotonic() + wait
        while time.monotonic() < until and (self.commands.terminal.since(0)["running"] or any(not run.done for run in list(self.runs.values()))):
            time.sleep(0.05)

    def model_client(self, settings: dict[str, Any]) -> Any:
        """The model to chat with: the other computer's when it is up (falling back to this
        computer's own if it stops answering), otherwise this computer's."""

        def local() -> Any:
            if self.engine.status()["state"] != "ready" and not self._reload_after_remote(wait=True):
                return None
            return self.client_factory(self.engine.base_url, self.engine.model_name or "local", settings)

        if self.remote.up():
            primary = self.client_factory(self.remote.url, self.remote.model or "local", settings)
            if self.remote.context and hasattr(primary, "context_size"):
                primary.context_size = self.remote.context
            return FallbackClient(primary, local, self.remote.mark_down)
        return self.client_factory(self.engine.base_url, self.engine.model_name or "local", settings)

    def owner_client(self, settings: dict[str, Any], usual: Any) -> Any:
        """The owner's own model, for the owner's own chats, when it is switched on and the
        other computer is answering (so this computer's card is free). Anything else, or a
        model that won't load, gives the usual client back."""
        wanted = settings.get("owner_model_id") or ""
        if not (settings.get("owner_model_on") and wanted):
            if self.owner_engine.status()["state"] in ("starting", "ready"):
                self.owner_engine.stop()
            return usual
        if not self.remote.up() or self.engine.status()["state"] in ("starting", "ready"):
            return usual
        if self.owner_engine.status()["state"] not in ("starting", "ready"):
            self.owner_engine.start({**settings, "engine_mode": "managed", "active_model_id": wanted})
        deadline = time.monotonic() + 180
        while self.owner_engine.status()["state"] == "starting" and time.monotonic() < deadline:
            time.sleep(0.25)
        status = self.owner_engine.status()
        if status["state"] != "ready":
            self.audit.record("owner_model_unavailable", error=(status.get("error") or "")[:200])
            self.owner_engine.stop()
            return usual
        return self.client_factory(self.owner_engine.base_url, self.owner_engine.model_name or "local", settings)

    def private_client(self, settings: dict[str, Any]) -> Any:
        """This computer's own model, for chats that must not leave it. Loads it when it was
        put away for the other computer's, and keeps it for a while."""
        self.private_until = time.monotonic() + PRIVATE_KEEP_SECONDS
        self.parked_for_remote = False
        self.owner_engine.stop()  # one model on the card
        self.engine.start(settings)
        deadline = time.monotonic() + 180
        while self.engine.status()["state"] == "starting" and time.monotonic() < deadline:
            time.sleep(0.25)
        if self.engine.status()["state"] != "ready":
            raise LLMError("this chat stays on this computer, and this computer's own model isn't running. " + (self.engine.status().get("error") or "Start it in Settings."))
        return self.client_factory(self.engine.base_url, self.engine.model_name or "local", settings)

    def private_reader(self) -> Any:
        """This computer's own model with its eyes on, for a photo (photo.py)."""
        settings = self.settings.load()
        client = self.private_client(settings)
        if settings["engine_mode"] == "managed" and not self.engine.sees_pictures:
            raise LLMError("Sam's model started without its vision file. Keep the file with \"mmproj\" in its name in the same folder as her model, then stop and start the engine.")
        return client

    def _remote_checked(self, state: str) -> None:
        """Free this computer's graphics card while the other computer answers, and load
        this computer's model again when that one is away."""
        settings = self.settings.load()
        if state == "up":
            busy = self.answering() or self.evals.busy()
            if (settings.get("remote_frees_gpu") and self.engine.mode == "managed" and not busy and time.monotonic() > self.private_until
                    and self.engine.status()["state"] in ("starting", "ready")):
                self.engine.stop()
                self.parked_for_remote = True
                self.audit.record("engine_parked_for_remote")
        elif self.parked_for_remote:
            self._reload_after_remote()

    def _reload_after_remote(self, *, wait: bool = False, timeout: float = 180) -> bool:
        """Load this computer's own model again after it was unloaded for the other one.
        With wait, returns once it is ready (True) or failed (False)."""
        if not self.parked_for_remote and self.engine.status()["state"] not in ("starting",):
            return self.engine.status()["state"] == "ready"
        if self.parked_for_remote:
            self.parked_for_remote = False
            self.owner_engine.stop()  # one model on the card: the usual one comes first
            self.engine.start(self.settings.load())
            self.audit.record("engine_reloaded_after_remote")
        if not wait:
            return False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            state = self.engine.status()["state"]
            if state in ("ready", "failed", "stopped", "paused"):
                return state == "ready"
            time.sleep(0.25)
        return False

    def answering(self) -> bool:
        return any(not run.done for run in list(self.runs.values())) or self.door.answering() or self.room.busy() or self.photos.busy()

    def _unused(self) -> bool:
        """Nobody is using the assistant, here or from a phone, and no job has the graphics card."""
        return not self.answering() and not self.arbiter.busy_with() and time.monotonic() - max(self.last_activity, self.opened) > 60

    def member_model(self) -> tuple[Any, dict[str, Any]]:
        """The model for someone the owner added (door.py): the client and the settings it needs."""
        self.check_ready()
        self.last_activity = time.monotonic()
        self.selfcheck.give_way()
        settings = self.settings.load()
        return self.model_client(settings), settings

    # ---- speech for the window and for people at the door (door.py) ------------------------
    def hear(self, audio: bytes, *, hints: str, chat: str, held: dict[str, str], turns: dict[str, str | None], aside: bool = False) -> dict[str, Any]:
        """Speech to text. held: the language each chat is spoken in; turns: that of its latest turn."""
        started = time.monotonic()
        settings = self.settings.load()
        result = self.stt.transcribe(audio, settings, prompt=hints)
        if chat and str(settings.get("voice_language") or "auto") == "auto":
            # A chat keeps the language it is spoken in until a clear clip says otherwise; a short,
            # unsure clip is heard again in that language instead of flipping it.
            keep, again = settle_language(held.get(chat), result.get("language"), result.get("language_p"), float(result.get("seconds") or 0))
            if again:
                result = {**self.stt.transcribe(audio, settings, prompt=hints, language=keep), "reheard": True}
            if not aside:
                if keep:
                    held[chat] = keep
                confident = again or (result.get("language_p") or 0) >= SURE_LANGUAGE
                turns[chat] = result.get("language") if confident else None
        # Only sizes go in the log: never the recording, never the words.
        self.audit.record("voice_heard", seconds=result["seconds"], chars=len(result["text"]), took_ms=round((time.monotonic() - started) * 1000))
        return result

    def speech_ready(self, *, owner: bool) -> dict[str, bool]:
        """What a device at the door can use. The owner's own (cloned) voice never says a member's words."""
        settings = self.settings.load()
        return {"hear": bool(settings["voice_stt_path"] and settings["voice_stt_model"]), "speak": settings["voice_tts"] in (("kokoro", "piper", "voicea") if owner else ("kokoro", "piper"))}

    def hear_away(self, audio: bytes, chat: str, *, hints: str, held: dict[str, str], turns: dict[str, str | None]) -> str:
        self.last_activity = time.monotonic()
        self.selfcheck.give_way()
        return str(self.hear(audio, hints=hints, chat=chat, held=held, turns=turns)["text"])

    def speak_away(self, text: str, language: str | None, *, owner: bool) -> bytes:
        """A piece of an answer as WAV, or b"" when nothing in it can be said (only code, say)."""
        if not self.speech_ready(owner=owner)["speak"]:
            raise VoiceError("No voice for this device.")
        spoken = clean_for_speech(text)
        if not spoken:
            return b""
        started = time.monotonic()
        audio = self.tts.synthesize(spoken, self.settings.load(), language)
        self.audit.record("voice_made", chars=len(spoken), took_ms=round((time.monotonic() - started) * 1000))
        return audio

    def warm_away(self, *, owner: bool) -> None:
        """Load speech in the background, so the first thing said from a phone isn't slow."""
        if not self._warming.acquire(blocking=False):
            return

        def load() -> None:
            try:
                ready, settings = self.speech_ready(owner=owner), self.settings.load()
                if ready["hear"]:
                    self.stt.ensure_started(settings)
                if ready["speak"] and settings["voice_tts"] != "voicea":
                    self.tts.synthesize("Hi.", settings)
            except VoiceError:
                pass  # said when there is something to hear or say
            finally:
                self._warming.release()

        threading.Thread(target=load, name="warm-away", daemon=True).start()

    def check_ready(self) -> None:
        if self.engine.status()["state"] == "paused" and not self.remote.up():
            raise ApiError(409, "The graphics card is busy with a job (see Jobs). Chat comes back when it finishes.")
        if not self.chat_ready():
            raise ApiError(409, "Start the engine first (top right).")

    def chat_ready(self) -> bool:
        return self.remote.up() or self.engine.status()["state"] == "ready"

    def _yield_gpu(self) -> bool:
        """A job needs the graphics card: Sam's face lets go of it too (the window starts it
        again once the job is done)."""
        self.face.stop()
        return self.engine.yield_gpu()

    def rules(self) -> str:
        """The person's standing rules note from the vault ('' when there is none)."""
        settings = self.settings.load()
        return read_rules(settings.get("memory_vault") or "", settings.get("rules_note") or "")

    def instructions(self, conversation_id: str = "") -> str:
        """Rules plus remembered facts, added to the lead's instructions on every turn."""
        chat = self.conversations.memory(conversation_id) if conversation_id else ""
        return rules_block(self.rules()) + memory_block(self.memory.load(), chat) + courses_line(self.courses.load()[0])

    def make_team(self, client: ChatClient, settings: dict[str, Any], remember: Callable[[str, str], str] | None, *, read_only: bool = False, skills: Any = None, assist: bool = False, screen: bool = True, chat: str = "") -> AgentTeam:
        # chat: the chat whose artifacts the lead may make and change; none in tests and benches.
        return AgentTeam(client=client, folders=self.folders, files=self.files, commands=self.commands, audit=self.audit, settings=settings, skills=skills or self.skills, plugins=self.plugins, remember=remember, brain=self.brain, read_only=read_only, claude=self.claude, security=self.security, desktop=self.desktop if assist else None, private_client=lambda: self.private_client(settings),
                         computer=self.desktop if screen and not read_only else None, system=self.system_report, gpu=self.gpu_report,
                         wake=self.wake_other_computer if settings.get("remote_model_url") and not read_only else None, artifacts=ChatArtifacts(self.artifacts, chat) if chat else None)

    def system_report(self, view: str, name: str = "") -> dict[str, Any]:
        """Sam's read-only look at this computer, plus the link to the other computer's model."""
        if view == "other_computer":
            return self.remote.diagnose()
        return self.system_info.report(view, name)

    def wake_other_computer(self) -> dict[str, Any]:
        result = self.remote.wake()
        self.audit.record("wake_other_computer", awake=result["awake"], summary=result["summary"][:200])
        return result

    def meters(self) -> dict[str, Any]:
        """The top bar: is the other computer connected, and how busy each graphics card is.
        A missing reading is None with the reason, never zero. Kept for a few seconds, so
        several windows asking don't each run a check."""
        with self._meters_lock:
            now = time.monotonic()
            if self._meters is None or now - self._meters[0] > METER_SECONDS:
                self._meters = (now, self._read_meters())
            return self._meters[1]

    def _read_meters(self) -> dict[str, Any]:
        settings = self.settings.load()
        here = local_gpus()
        machines = [{"name": self._computer_name, "gpu": next(iter(here["gpus"]), None), "note": here.get("note", "")}]
        if settings.get("remote_model_url"):
            state = self.remote.state
            other: dict[str, Any] = {"name": "Nitro", "state": state, "gpu": None, "note": ""}
            url = report_url(settings["remote_model_url"], int(settings.get("remote_gpu_port") or 0))
            if state != "up":
                other["note"] = self.remote.error or "Checking the connection."
            elif not url:
                other["note"] = "Its graphics report is switched off in Settings (port 0)."
            else:
                report = remote_gpus(url, self.model_key.get(), timeout=1.5)
                other.update(gpu=next(iter(report["gpus"]), None), note=report.get("note", ""))
            machines.append(other)
        return {"machines": machines}

    def gpu_report(self) -> dict[str, Any]:
        """Read-only: load, memory and temperature here and on the other computer."""
        settings = self.settings.load()
        here = local_gpus()
        here["computer"] = "this computer"
        url = report_url(settings.get("remote_model_url") or "", int(settings.get("remote_gpu_port") or 0))
        if settings.get("remote_model_url") and not url:
            other = {"gpus": [], "note": "The other computer's graphics report is switched off (port 0)."}
        else:
            other = remote_gpus(url, self.model_key.get())
        remote = self.remote.status()
        return {"this_computer": here, "other_computer": other,
                "chat_model_on": "the other computer" if remote.get("state") == "up" else "this computer",
                "this_computers_model_unloaded_for_the_other": bool(self.parked_for_remote)}

    # ---- self-check (see selfcheck.py) ----------------------------------------------------
    def _own_skills(self) -> dict[str, Path]:
        """The person's own playbooks: the only thing the self-check may change."""
        return {skill.name: Path(skill.path) for skill in self.skills.list() if skill.source == "yours" and skill.enabled and skill.kind != "lesson"}

    # ---- lessons from everyday work (see lessons.py) -----------------------------------------
    def _lesson_loop(self, every: float = 30) -> None:
        while not self._closing.wait(every):
            try:
                self.draft_lesson()
            except Exception:  # learning must never get in the way of the app
                pass

    def _question_loop(self, every: float = 10) -> None:
        """Questions the owner's Claude project left for the room (room.py). They wait while someone is
        being answered, so they never slow the owner down."""
        while not self._closing.wait(every):
            try:
                if not self.answering() and not self.arbiter.busy_with() and not self.evals.busy():
                    self.room.take_question()
            except Exception:  # a bad file must never get in the way of the app
                pass

    def _lesson_must_wait(self) -> bool:
        return (self._closing.is_set() or self.guard.locked() or not self.settings.load().get("learn_lessons") or not self.chat_ready() or self.evals.busy() or self.selfcheck.busy()
                or self.answering() or bool(self.arbiter.busy_with()) or time.monotonic() - max(self.last_activity, self.opened) < LESSON_IDLE_SECONDS)

    def draft_lesson(self) -> str:
        """Write one waiting lesson if nobody needs her. It stops the moment somebody does."""
        if self._lesson_must_wait() or not self.lessons.has_work():
            return "waits"

        def ask(messages: list[dict[str, str]]) -> str:
            def on_text(_piece: str) -> None:
                if self._lesson_must_wait():
                    raise GaveWay

            return self.model_client(self.settings.load()).chat(messages, on_text=on_text).get("content") or ""

        return self.lessons.draft_next(ask)

    def _run_tests_now(self, tests: list[EvalCase], override: dict[str, str] | None, label: str) -> dict[str, Any]:
        state = self.evals.start(tests, lambda case, stop: self.answer_test(case, stop, override), self.grade_test,
                                 guidance=self.grading_guidance, model=self.engine.status().get("model") or "", label=label, background=False)
        done = self.evals.state
        if done.get("state") != "done":
            raise EvalError(done.get("error") or "The tests did not finish.")
        return self.evals.result(done.get("id") or state.get("id"))

    def idle_for_self_check(self) -> str:
        """'' when Sam may check herself now, otherwise why she waits."""
        if self.guard.locked():
            return "safe mode is locked (someone may be using her)"
        if not self.chat_ready():
            return "the chat model isn't running"
        if self.evals.busy():
            return "tests are already running"
        if self.arbiter.busy_with():
            return "a job is using the graphics card"
        if self.face.status().get("state") in ("loading", "ready"):
            return "her face is on (it uses the graphics card)"
        if self.answering():
            return "a chat is answering"
        if self.last_activity and time.monotonic() - self.last_activity < 20 * 60:
            return "used in the last 20 minutes"
        if self.engine.mode == "managed" and not self.remote.up():
            from .hardware import free_vram_gb

            free = free_vram_gb()
            if 0 < free < 1.0:
                return "the graphics card is nearly full (something else is using it)"
        return ""

    def health_checks(self) -> list[dict[str, Any]]:
        """Plain checks of everything Sam needs. 'critical' ones stop the tests if they fail."""
        from .config import validate_settings

        checks: list[dict[str, Any]] = []

        def add(name: str, ok: bool, detail: str = "", critical: bool = False) -> None:
            checks.append({"name": name, "ok": bool(ok), "detail": detail[:200], "critical": critical})

        settings = self.settings.load()
        try:
            validate_settings(settings)
            add("Settings", True)
        except SettingsError as error:
            add("Settings", False, str(error), critical=True)
        engine = self.engine.status()
        remote = self.remote.status()
        add("Chat model", self.chat_ready(), "the other computer's" if self.remote.up() else f"{engine['state']} {engine.get('error') or ''}".strip(), critical=True)
        if settings.get("remote_model_url"):
            add("Other computer's model", remote["state"] == "up", remote.get("error") or remote["state"])
        vault = settings.get("memory_vault") or ""
        if vault:
            add("Memory vault", Path(vault).is_dir(), vault if not Path(vault).is_dir() else "")
            note = settings.get("rules_note") or ""
            if note:
                add("Rules note", (Path(vault) / note).is_file(), "" if (Path(vault) / note).is_file() else f"{note} is missing")
        skills = self.skills.list()
        add("Playbooks", True, f"{len(skills)} found, {sum(1 for skill in skills if skill.enabled)} switched on")
        tests, problems = load_tests(self.tests_folder())
        add("Tests", bool(tests) and not problems, f"{len(tests)} tests" + (f", {len(problems)} broken" if problems else ""))
        for key, label in (("voice_stt_path", "Hearing (whisper)"), ("voice_kokoro_model", "Voice (Kokoro)")):
            path = settings.get(key) or ""
            if path:
                add(label, Path(path).exists(), "" if Path(path).exists() else f"{path} is missing")
        try:
            free_gb = shutil.disk_usage(self.home).free / 1024 ** 3
            add("Disk space", free_gb >= 2, f"{free_gb:.1f} GB free")
        except OSError as error:
            add("Disk space", False, str(error))
        try:
            probe = self.home / ".selfcheck-write"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            add("Data folder writable", True)
        except OSError as error:
            add("Data folder writable", False, str(error), critical=True)
        return checks

    def context_for(self, team: AgentTeam, settings: dict[str, Any], text: str) -> list[dict[str, Any]]:
        """Passages from the file brain for this question (setting auto_context)."""
        if not (settings["auto_context"] and team.extras()["files_on"]):
            return []
        # Only passages that share at least two words with the question (one for a
        # one-word question), so small talk doesn't drag files into the answer.
        # With pasted material, search on the ask alone: the search keeps only the first words of
        # the message, and those were the material's own boilerplate (dates, "source", "exercise"),
        # which pulled unrelated real reports with real figures into the answer.
        passages = self.brain.search(ask_part(text) or text, limit=3, min_terms=2)
        return passages + self.brain.follow_links(passages)

    # ---- tests (evals.py) ----------------------------------------------------------
    def tests_folder(self) -> Path:
        folder = self.settings.load().get("tests_folder") or ""
        return Path(folder).expanduser() if folder else self.home / "tests"

    def tests_overview(self) -> dict[str, Any]:
        tests, problems = load_tests(self.tests_folder())
        return {
            "folder": str(self.tests_folder()),
            "tests": [{"id": case.id, "title": case.title, "skill": case.skill} for case in tests],
            "problems": problems,
            "state": dict(self.evals.state),
            "results": self.evals.results(),
        }

    def answer_test(self, case: EvalCase, stop: threading.Event, skill_override: dict[str, str] | None = None) -> str:
        """One test, run as a fresh chat with the person's rules, memory, skills and vault.
        Nothing is saved as a conversation, tools that change files or memory are left
        out, and any approval a plugin asks for is refused: a test must not change anything."""
        status = self.engine.status()["state"]
        if not self.chat_ready():
            raise EvalError("The model is not running (" + status + ").")
        settings = self.settings.load()
        client = self.model_client(settings)
        skills = OverlaySkills(self.skills, skill_override) if skill_override else None
        team = self.make_team(client, settings, None, read_only=True, skills=skills)
        run = Run("test")
        run.request_approval = lambda request, agent: "deny"  # type: ignore[method-assign]
        passages = self.context_for(team, settings, case.task)
        worker = threading.Thread(target=run_turn, args=(team, run, [], case.task, lambda finished, history: None), kwargs={"memory": self.instructions(), "passages": passages, "skills": (matched := self.skills_for(case.task, skill_override)), "lessons": (skills or self.skills).lessons_for(case.task, [name for name, _body in matched]), "exact_note": self.skills.exact_note(case.task)}, daemon=True)
        worker.start()
        while worker.is_alive():
            if stop.is_set():
                run.stop.set()
            worker.join(0.2)
        self.audit.record("test_answered", test=case.id, chars=len(run.final))
        return run.final

    def grading_guidance(self, case: EvalCase) -> str:
        """What the grader judges a test by: the playbook the test names, read whether or
        not that skill is switched on, so 'before' and 'after' runs are graded the same."""
        if not case.skill:
            return ""
        for skill in self.skills.list():
            if skill.name == case.skill:
                try:
                    from .skills import parse_skill

                    return parse_skill(Path(skill.path).read_text(encoding="utf-8"))[1]
                except (OSError, UnicodeDecodeError):
                    return ""
        return ""

    def grade_test(self, messages: list[dict[str, str]]) -> str:
        settings = dict(self.settings.load())
        settings["temperature"] = 0.0
        client = self.model_client(settings)
        return client.chat(messages).get("content") or ""

    def run_tests(self, ids: list[str] | None = None, label: str = "") -> dict[str, Any]:
        if not self.chat_ready():
            raise ApiError(409, "Start the engine first (top right).")
        tests, _problems = load_tests(self.tests_folder())
        if ids:
            wanted = {str(item) for item in ids}
            tests = [case for case in tests if case.id in wanted]
        try:
            state = self.evals.start(tests, self.answer_test, self.grade_test, guidance=self.grading_guidance, model=self.engine.status().get("model") or "", label=label)
        except EvalError as error:
            raise ApiError(409, str(error)) from error
        self.audit.record("tests_started", count=len(tests))
        return state

    def skills_for(self, text: str, override: dict[str, str] | None = None) -> list[tuple[str, str]]:
        found = []
        for skill in self.skills.matching(text):
            try:
                body = self.skills.load(skill.name)
                found.append((skill.name, (override or {}).get(skill.name, body)))
            except (SkillError, OSError):
                continue
        return found

    def hardware(self) -> dict[str, Any]:
        if self._hardware is None:
            self._hardware = detect()
        return self._hardware

    def state(self) -> dict[str, Any]:
        if self.guard.locked():
            # Locked (safe mode): only what a chat in safe mode needs. No other chats,
            # folders, memory, projects or jobs.
            return {
                "app": APP_NAME,
                "version": __version__,
                "settings": self.settings.load(),
                "engine": self.engine.status(),
                "models": [],
                "folders": [],
                "conversations": self._with_working([chat for chat in self.conversations.list() if chat.get("safe")]),
                "projects": [],
                "memory": "",
                "brain": {"available": False},
                "jobs": [],
                "switching": dict(self.switching),
                "guard": self.guard.status(),
                "remote_model": {**self.remote.status(), "url": ""},
            }
        return {
            "guard": self.guard.status(),
            "remote_model": self.remote.status(),
            "model_key_set": self.model_key.is_set(),
            "other_computers": [other.status() for other in self.folders.others],
            "prefsync": self.prefsync.status(),
            "app": APP_NAME,
            "version": __version__,
            "settings": self.settings.load(),
            "engine": self.engine.status(),
            "models": [asdict(entry) for entry in self.library.list()],
            "folders": [asdict(grant) for grant in self.folders.list()],
            "conversations": self._with_working(self.conversations.list()),
            "projects": self.projects.list(),
            "memory": self.memory.load(),
            "brain": self.brain.status(),
            "jobs": self.jobs.list()[:20],
            "lessons_waiting": self.lessons.count_waiting(),
            "switching": dict(self.switching),
        }

    def _with_working(self, chats: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Mark chats that have an answer being written right now (the chat list shows a spinner)."""
        for chat in chats:
            run_id = self.active_by_conversation.get(chat["id"])
            chat["working"] = bool(run_id and run_id in self.runs and not self.runs[run_id].done)
        return chats

    def model_choices(self) -> dict[str, Any]:
        """Models the person can pick: the library, plus GGUF files found on this computer."""
        settings = self.settings.load()
        entries = self.library.list()
        known = {Path(entry.path).resolve() for entry in entries}
        choices = [{"id": entry.id, "path": entry.path, "name": entry.name, "bytes": entry.bytes, "status": entry.status, "active": entry.id == settings["active_model_id"]} for entry in entries]
        for folder in default_search_folders():
            for item in find_gguf_files(folder):
                if Path(item["path"]).resolve() not in known:
                    choices.append({"id": "", "path": item["path"], "name": Path(item["path"]).stem, "bytes": item["bytes"], "status": "found", "active": False})
        return {"models": choices, "engine_path": settings["engine_path"] or find_llama_server([self.home / "llama"])}

    def use_model(self, model_id: str = "", path: str = "") -> dict[str, str]:
        """Switch the engine's own runner to a model. Adding a new file checks it first (SHA-256)."""
        if self.switching.get("state") == "working":
            raise ApiError(409, "Already switching models. Wait for it to finish.")
        if model_id:
            try:
                entry = self.library.get(model_id)
            except ModelError as error:
                raise ApiError(400, str(error)) from error
            name = entry.name
        elif path:
            name = Path(path).stem
        else:
            raise ApiError(400, "Pick a model.")
        if self.engine.status()["state"] == "paused":
            raise ApiError(409, "The graphics card is busy with a job. Switch models when it finishes.")
        self.switching = {"state": "working", "name": name, "stage": "Checking the model file" if path else "Loading", "error": ""}
        threading.Thread(target=self._switch, args=(model_id, path), daemon=True).start()
        return dict(self.switching)

    def _switch(self, model_id: str, path: str) -> None:
        try:
            if path:
                wanted = Path(path).resolve()
                for known in self.library.list():
                    if Path(known.path).resolve() == wanted:
                        try:
                            self.library.verify_for_load(known.id)
                            model_id, path = known.id, ""
                        except ModelError:
                            pass
                        break
            if path:
                entry = self.library.add(path, background=False)
                entry = self.library.get(entry.id)
                if entry.status != "ready":
                    raise ModelError(f"The model failed its check: {entry.error}")
                model_id = entry.id
            changes: dict[str, Any] = {"active_model_id": model_id, "engine_mode": "managed"}
            current = self.settings.load()
            if not current["engine_path"]:
                found = find_llama_server([self.home / "llama"])
                if found:
                    changes["engine_path"] = found
            self.settings.update(changes)
            self.switching["stage"] = "Loading"
            self.engine.stop()
            self.engine.start(self.settings.load(), wait=True)
            status = self.engine.status()
            if status["state"] != "ready":
                raise ModelError(status["error"] or "The engine did not start.")
            self.switching = {"state": "done", "name": status["model"], "stage": "", "error": ""}
            self.audit.record("model_switch", model=status["model"])
        except (ModelError, SettingsError, OSError) as error:
            self.switching = {"state": "failed", "name": self.switching.get("name", ""), "stage": "", "error": str(error)}

    def start_chat(self, conversation_id: str, text: str, *, voice: bool = False, assist: bool = False, away: bool = False, files: Any = None, osap_layers: Any = None) -> Run:
        """files: ids of files added to this message (attachments.py).
        osap_layers: the map layers the OSAP program offers (ui/osap.js); used only with the
        osap_map setting on, in a chat from its panel.
        away: the owner, signed in on another device (door.py). Kids' safe mode locks this
        computer's window, not the owner's phone. The screen, network scans and recordings
        are left out: those need the person at the computer."""
        text = str(text or "").strip()
        if not text:
            raise ApiError(400, "Type a message first.")
        if len(text) > 100_000:
            raise ApiError(400, "That message is too long.")
        conversation = self.conversations.get(conversation_id)
        added = self.attachments.waiting(files)
        if added and (conversation.get("safe") or self.guard.locked()):
            raise ApiError(400, "Files can't be added to a safe mode chat.")
        if added and conversation.get("course"):
            raise ApiError(400, "Files can't be added to a course chat. Start a new chat for them.")
        if not added and not conversation.get("safe") and not self.guard.locked():
            # A course runs on its written text: it needs the model only for questions.
            taught = self._course_turn(conversation, text, voice, away)
            if taught is not None:
                return taught
        self.check_ready()
        settings = self.settings.load()
        safe = bool(conversation.get("safe"))
        self.last_activity = time.monotonic()
        self.selfcheck.give_way()
        if self.guard.locked() and not safe and not away:
            raise ApiError(423, "Ask a grown-up to unlock Sam for this chat.")
        with self._lock:
            active = self.active_by_conversation.get(conversation_id)
            if active and not self.runs[active].done:
                raise ApiError(409, "This chat is still working. Wait for it or press Stop.")
            run = Run(conversation_id)
            run.private = bool(conversation.get("private"))
            run.packets = bool(conversation.get("packets"))
            run.away = away
            self.runs[run.id] = run
            self.active_by_conversation[conversation_id] = run.id
        client = self.model_client(settings)
        if safe:
            return self._start_safe_turn(run, conversation, text, client, settings, voice)
        if not (run.private or run.packets or away or self.guard.locked()):
            client = self.owner_client(settings, client)
        def remember(fact: str, scope: str) -> str:
            # Facts are the person's own corrections; only their length goes in the log.
            saved = self.memory.add(fact) if scope == "always" else self.conversations.add_memory(conversation_id, fact)
            self.audit.record("memory_added", run_id=run.id, conversation_id=conversation_id, scope=scope, chars=len(fact))
            return saved

        if assist:
            # Working an app takes a look and a check around every click.
            settings = {**settings, "max_steps_per_turn": max(SCREEN_STEPS, settings["max_steps_per_turn"])}
        if away:
            settings = {**settings, "network_scan": False, "wireshark": False}
        team = self.make_team(client, settings, remember, assist=assist and not away and self.desktop.available, screen=not away and not conversation.get("osap"), chat=conversation_id)
        if settings.get("osap_map") and conversation.get("osap") and not away and isinstance(osap_layers, list):
            team.osap_layers = [name for name in osap_layers[:60] if isinstance(name, str) and re.fullmatch(r"[a-z][a-z ]{1,39}", name)]
        memory = self.instructions(conversation_id)
        try:
            self.attachments.send(conversation_id, added)
            team.attached = self.attachments.of(conversation_id)
        except OSError as error:
            run.done = True
            raise ApiError(500, "The added files could not be saved. Remove them and add them again.") from error
        passages = [] if added else self.context_for(team, settings, text)  # the added file is what the question is about
        if not (added or run.private or run.packets or away or conversation.get("osap")) and team.extras()["files_on"]:
            self.shadow.observe(run.id, ask_part(text) or text, passages)  # writes down what meaning search would have found; changes nothing here
        self.audit.record("turn_started", run_id=run.id, conversation_id=conversation_id, chars=len(text), voice=voice, assist=assist, away=away, files=len(added))

        def on_done(finished: Run, history: list[dict[str, Any]]) -> None:
            steps = [event for event in finished.events if event["type"] in ("step", "file_part", "note", "tasks", "helper_started", "helper_finished", "approval_needed", "approval_answered", "error", "artifact", "links")]
            turn = {"run_id": finished.id, "user": text, "final": finished.final, "events": steps}
            if added:
                turn["files"] = [{"name": item["name"], "chars": item["chars"]} for item in added]
            self.conversations.save_turn(conversation_id, turn, _compact_history(history), private=finished.private, packets=finished.packets)
            self.audit.record("turn_finished", run_id=finished.id, conversation_id=conversation_id, stopped=finished.stop.is_set())
            if not finished.private and not finished.packets and not conversation.get("private"):
                # Flight record: what Sam did and how it ended, for finding recurring failures. Kept on
                # this computer in the audit log; no words from the chat or from files. Private chats: none.
                self.audit.record("turn_record", conversation_id=conversation_id, **turn_record(finished, settings["max_steps_per_turn"]))
                if not finished.stop.is_set():
                    try:
                        self.lessons.finished(conversation, turn, learn=bool(self.settings.load().get("learn_lessons")))
                    except Exception:  # the answer is saved; a lesson is only extra
                        self.audit.record("lesson_error", conversation_id=conversation_id)

        language = self.turn_language.pop(conversation_id, None) if voice else None
        if voice and not away:  # a phone names the chat it speaks for, so the window's voice stays as it is
            self.speaking_language = language or self.spoken_language.get(conversation_id)
        matched = self.skills_for(text)
        thread = threading.Thread(target=run_turn, args=(team, run, list(conversation.get("history") or []), text, on_done), kwargs={"voice": voice, "memory": memory, "passages": passages, "skills": matched, "lessons": self.skills.lessons_for(text, [name for name, _body in matched]), "language": language, "exact_note": self.skills.exact_note(text, [str(item.get("content") or "") for item in conversation.get("history") or [] if item.get("role") == "user"]), "quote_check": self.skills.exact_check(text), "files": [item["id"] for item in added], "artifacts": artifacts_note(self.artifacts.list(conversation_id))}, daemon=True)
        thread.start()
        return run

    def _course_turn(self, conversation: dict[str, Any], text: str, voice: bool, away: bool = False) -> Run | None:
        """One message of a course (courses.py), or None when it isn't one. The model gets no
        tools, memory, rules, folders or vault here, only the course's own text."""
        conversation_id = conversation["id"]
        history = list(conversation.get("history") or [])
        run = Run(conversation_id)
        with self._lock:
            active = self.active_by_conversation.get(conversation_id)
            if active and not self.runs[active].done:
                return None  # start_chat gives the usual "still working" answer
            settings = self.settings.load()
            reply = self.courses.handle(conversation.get("course"), text, history, settings.get("assistant_name") or "Sam")
            if reply is None:
                return None
            self.runs[run.id] = run
            self.active_by_conversation[conversation_id] = run.id
        run.private = bool(conversation.get("private"))
        run.packets = bool(conversation.get("packets"))
        run.asked = text
        self.last_activity = time.monotonic()
        self.selfcheck.give_way()
        if voice:
            language = self.turn_language.pop(conversation_id, None) or self.spoken_language.get(conversation_id)
            if not away:
                self.speaking_language = language
        self.audit.record("turn_started", run_id=run.id, conversation_id=conversation_id, chars=len(text), voice=voice, course=True)

        def work() -> None:
            run.emit("started")
            answer = ""
            try:
                if reply.ask is not None:
                    answer = self._course_answer(run, reply.ask, settings) or reply.fallback
                run.final = plain_maths("\n\n".join(part for part in (answer, reply.text) if part))
                if answer:
                    # The spoken answer follows the drafts, so the last one holds everything.
                    run.emit("draft", agent="lead", text=run.final)
                for event in shown_with(reply):
                    run.emit(event["type"], **{key: value for key, value in event.items() if key != "type"})
                run.emit("final", text=run.final)
                events = [event for event in run.events if event["type"] in ("links", "picture", "choices")]
                turn = {"run_id": run.id, "user": text, "final": run.final, "events": events, "course": True}
                new_history = [*history, {"role": "user", "content": text}, {"role": "assistant", "content": run.final}]
                self.conversations.save_turn(conversation_id, turn, _compact_history(new_history), course=reply.session)
                self.audit.record("turn_finished", run_id=run.id, conversation_id=conversation_id, stopped=run.stop.is_set(), course=True)
            except Exception as error:  # the turn must always end cleanly for the person
                run.emit("error", text=f"Something went wrong inside the app ({error.__class__.__name__}). Your place in the course is saved.")
            finally:
                with run._cond:
                    run.done = True
                    run._cond.notify_all()
                run.emit("done")

        threading.Thread(target=work, name="course-turn", daemon=True).start()
        return run

    def _course_answer(self, run: Run, messages: list[dict[str, str]], settings: dict[str, Any]) -> str:
        """The model's answer to a learner, streamed. "" when the model can't answer now."""
        if not self.chat_ready() or (self.engine.status()["state"] == "paused" and not self.remote.up()):
            return ""
        stream = DraftStream(run, "lead")

        def on_text(piece: str) -> None:
            if run.stop.is_set():
                raise LLMError("stopped")
            stream.add(piece)

        try:
            client = self.private_client(settings) if run.private else self.model_client(settings)
            return str(client.chat(messages, on_text=on_text).get("content") or "").strip()
        except LLMError:
            if run.stop.is_set():
                return "".join(stream.parts).strip()
            stream.finish(cleared=True)
            return ""

    def _start_safe_turn(self, run: Run, conversation: dict[str, Any], text: str, client: Any, settings: dict[str, Any], voice: bool) -> Run:
        """Safe mode: no tools, no streaming; the answer is checked before it is shown."""
        conversation_id = conversation["id"]
        history = list(conversation.get("history") or [])
        self.audit.record("turn_started", run_id=run.id, conversation_id=conversation_id, chars=len(text), voice=voice, safe=True)

        def work() -> None:
            run.emit("started")
            answer, how = safe_reply(client, history, text, name=(settings.get("assistant_name") or "Sam"), danger_text=self.guard.danger_text())
            run.final = answer = plain_maths(answer)
            run.emit("final", text=answer)
            turn = {"run_id": run.id, "user": text, "final": answer, "events": [], "safe": how}
            new_history = [*history, {"role": "user", "content": text}, {"role": "assistant", "content": answer}]
            try:
                # Saved before "done": the next message may come at once and needs this one.
                self.conversations.save_turn(conversation_id, turn, _compact_history(new_history))
                # Only how the answer was made goes in the log, never the words.
                self.audit.record("turn_finished", run_id=run.id, conversation_id=conversation_id, safe=how)
            finally:
                with run._cond:
                    run.done = True
                    run._cond.notify_all()
                run.emit("done")

        threading.Thread(target=work, name="safe-turn", daemon=True).start()
        return run

    def prime_chat(self, conversation_id: str, *, voice: bool = True, assist: bool = False) -> threading.Thread | None:
        """Have the model read this chat's instructions and history now, in the background,
        so the first spoken question only needs its own words read (measured on the
        laptop: first word after 6.5 s cold, 0.08 s with the chat already read)."""
        if not self.chat_ready() or self.guard.locked():
            return None
        try:
            conversation = self.conversations.get(conversation_id)
        except KeyError:
            return None
        if conversation.get("safe"):
            return None
        if self.active_by_conversation.get(conversation_id) and not self.runs[self.active_by_conversation[conversation_id]].done:
            return None
        settings = self.settings.load()
        private = bool(conversation.get("private"))

        def work() -> None:
            try:
                client = self.private_client(settings) if private else self.model_client(settings)
                team = self.make_team(client, settings, lambda fact, scope: "", assist=assist and self.desktop.available, chat=conversation_id)
                team.attached = self.attachments.of(conversation_id)
                system = lead_system(team, self.instructions(conversation_id), voice)
                messages = [{"role": "system", "content": system}, *(conversation.get("history") or []), {"role": "user", "content": "…"}]
                team._trim(messages)
                prime = getattr(client, "prime", None)
                if prime is not None:
                    prime(messages, team.tools("lead", private=private, packets=bool(conversation.get("packets"))))
            except Exception:  # a warm-up must never get in the way
                pass

        thread = threading.Thread(target=work, name="prime-chat", daemon=True)
        thread.start()
        return thread

    def allowed_while_locked(self, method: str, path: str) -> bool:
        for route_method, pattern, scope in LOCKED_ROUTES:
            match = pattern.match(path) if route_method == method else None
            if not match:
                continue
            try:
                if scope == "chat":
                    return bool(self.conversations.get(match["conversation_id"]).get("safe"))
                if scope == "run":
                    run = self.runs.get(match["run_id"])
                    return run is not None and bool(self.conversations.get(run.conversation_id).get("safe"))
            except KeyError:
                return False
            return True
        return False

    def run(self, run_id: str) -> Run:
        run = self.runs.get(run_id)
        if run is None:
            raise ApiError(404, "Unknown run.")
        return run


def make_handler(services: Services, token: str, port_holder: dict[str, int]) -> type[BaseHTTPRequestHandler]:
    routes: list[tuple[str, re.Pattern[str], Callable[..., Any]]] = []

    def route(method: str, pattern: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def register(function: Callable[..., Any]) -> Callable[..., Any]:
            routes.append((method, re.compile(f"^{pattern}$"), function))
            return function
        return register

    @route("GET", "/api/guard")
    def guard_status(body: dict, query: dict) -> Any:
        return services.guard.status()

    @route("POST", "/api/guard/unlock")
    def guard_unlock(body: dict, query: dict) -> Any:
        try:
            services.guard.unlock(str(body.get("pin") or ""))
        except GuardError as error:
            services.audit.record("guard_unlock_failed")
            raise ApiError(403, str(error)) from error
        services.audit.record("guard_unlocked")
        return services.guard.status()

    @route("POST", "/api/guard/lock")
    def guard_lock(body: dict, query: dict) -> Any:
        services.guard.lock()
        services.audit.record("guard_locked")
        return services.guard.status()

    @route("POST", "/api/guard/on")
    def guard_on(body: dict, query: dict) -> Any:
        try:
            services.guard.turn_on(str(body.get("pin") or ""), idle_minutes=body.get("idle_minutes", 30))
        except GuardError as error:
            raise ApiError(400, str(error)) from error
        services.audit.record("guard_turned_on")
        return services.guard.status()

    @route("POST", "/api/guard/off")
    def guard_off(body: dict, query: dict) -> Any:
        try:
            services.guard.turn_off(str(body.get("pin") or ""))
        except GuardError as error:
            raise ApiError(403, str(error)) from error
        services.audit.record("guard_turned_off")
        return services.guard.status()

    @route("GET", "/api/state")
    def get_state(body: dict, query: dict) -> Any:
        return services.state()

    @route("GET", "/api/assist")
    def assist_status(body: dict, query: dict) -> Any:
        # Not in LOCKED_ROUTES, and neither is anything assist mode does: locked means off.
        return services.desktop.status()

    @route("POST", "/api/assist/her")
    def assist_her(body: dict, query: dict) -> Any:
        """The assist window is folded (or not): what she says floats above it."""
        text = body.get("text")
        return {"shown": services.desktop.stay(body.get("on") is True, None if text is None else str(text))}

    @route("GET", "/api/avatar")
    def get_avatar(body: dict, query: dict) -> Any:
        return services.avatar.load()

    @route("POST", "/api/avatar")
    def set_avatar(body: dict, query: dict) -> Any:
        try:
            kind = services.avatar.set_from(str(body.get("path") or ""))
        except AvatarError as error:
            raise ApiError(400, str(error)) from error
        services.audit.record("avatar_picture_set", kind=kind)
        return services.avatar.load()

    @route("DELETE", "/api/avatar")
    def remove_avatar(body: dict, query: dict) -> Any:
        services.avatar.remove()
        services.audit.record("avatar_picture_removed")
        return services.avatar.load()

    # Her full-body picture, shown when the Sam panel is switched to full body.
    @route("GET", "/api/avatar/fullbody")
    def get_avatar_fullbody(body: dict, query: dict) -> Any:
        return services.avatar.load("fullbody")

    @route("POST", "/api/avatar/fullbody")
    def set_avatar_fullbody(body: dict, query: dict) -> Any:
        try:
            kind = services.avatar.set_from(str(body.get("path") or ""), "fullbody")
        except AvatarError as error:
            raise ApiError(400, str(error)) from error
        services.audit.record("avatar_fullbody_set", kind=kind)
        return services.avatar.load("fullbody")

    @route("DELETE", "/api/avatar/fullbody")
    def remove_avatar_fullbody(body: dict, query: dict) -> Any:
        services.avatar.remove("fullbody")
        services.audit.record("avatar_fullbody_removed")
        return services.avatar.load("fullbody")

    # Her sitting pictures: the sitting pose is drawn live from them (sam.js makeSortingScene).
    @route("GET", "/api/avatar/(?P<slot>sitting|sitting-work)")
    def get_avatar_sitting(body: dict, query: dict, slot: str) -> Any:
        return services.avatar.load(slot)

    @route("POST", "/api/avatar/(?P<slot>sitting|sitting-work)")
    def set_avatar_sitting(body: dict, query: dict, slot: str) -> Any:
        try:
            kind = services.avatar.set_from(str(body.get("path") or ""), slot)
        except AvatarError as error:
            raise ApiError(400, str(error)) from error
        services.audit.record("avatar_sitting_set", slot=slot, kind=kind)
        return services.avatar.load(slot)

    @route("DELETE", "/api/avatar/(?P<slot>sitting|sitting-work)")
    def remove_avatar_sitting(body: dict, query: dict, slot: str) -> Any:
        services.avatar.remove(slot)
        services.audit.record("avatar_sitting_removed", slot=slot)
        return services.avatar.load(slot)

    # Her full-body motion clips (idle, talk, sit), played in the panel in full body.
    @route("GET", "/api/avatar/mouths")
    def get_avatar_mouths(body: dict, query: dict) -> Any:
        return {"mouths": services.avatar.mouths()}

    @route("GET", "/api/avatar/clips")
    def list_avatar_clips(body: dict, query: dict) -> Any:
        return {"clips": services.avatar.clips()}

    @route("GET", "/api/avatar/clips/(?P<name>idle|shift|work|work2|work3|work4|sit|sit-shift|talk|explain|emphasis|question|concern|warm|count)")
    def get_avatar_clip(body: dict, query: dict, name: str) -> Any:
        data = services.avatar.clip(name)
        if data is None:
            raise ApiError(404, "No such clip.")
        return RawResponse(data, "video/mp4")

    @route("POST", "/api/avatar/clips/(?P<name>idle|shift|work|work2|work3|work4|sit|sit-shift|talk|explain|emphasis|question|concern|warm|count)")
    def set_avatar_clip(body: dict, query: dict, name: str) -> Any:
        try:
            services.avatar.set_clip(name, str(body.get("path") or ""))
        except AvatarError as error:
            raise ApiError(400, str(error)) from error
        services.audit.record("avatar_clip_set", clip=name)
        return {"clips": services.avatar.clips()}

    @route("DELETE", "/api/avatar/clips/(?P<name>idle|shift|work|work2|work3|work4|sit|sit-shift|talk|explain|emphasis|question|concern|warm|count)")
    def remove_avatar_clip(body: dict, query: dict, name: str) -> Any:
        services.avatar.remove_clip(name)
        services.audit.record("avatar_clip_removed", clip=name)
        return {"clips": services.avatar.clips()}

    def face_session(body: dict, query: dict) -> str:
        value = body.get("session") if body else (query.get("session") or [""])[0]
        if not isinstance(value, str) or not re.fullmatch(r"f[0-9a-f]{16}", value):
            raise ApiError(400, "Unknown face session.")
        return value

    def face_call(function: Callable[[], Any]) -> Any:
        try:
            return function()
        except FaceError as error:
            raise ApiError(409, str(error)) from error

    @route("GET", "/api/face/status")
    def face_status(body: dict, query: dict) -> Any:
        settings = services.settings.load()
        return {**services.face.status(), "enabled": settings["avatar_face"], "runtime": settings["avatar_face_runtime"]}

    @route("POST", "/api/face/start")
    def face_start(body: dict, query: dict) -> Any:
        settings = services.settings.load()
        if not settings["avatar_face"]:
            raise ApiError(409, "Sam's live face is off. Turn it on in Settings > Avatar.")
        if services.arbiter.busy_with():
            raise ApiError(409, "A job is using the graphics card. Sam's face comes back when it is done.")
        status = face_call(lambda: services.face.start(settings))
        services.audit.record("face_started")
        return status

    @route("POST", "/api/face/stop")
    def face_stop(body: dict, query: dict) -> Any:
        services.face.stop()
        services.audit.record("face_stopped")
        return services.face.status()

    @route("GET", "/api/face/still")
    def face_still(body: dict, query: dict) -> Any:
        still = services.face.still
        if not still:
            raise ApiError(409, "Sam's face is not ready yet.")
        return RawResponse(still, "image/jpeg")

    @route("GET", "/api/face/idle")
    def face_idle(body: dict, query: dict) -> Any:
        frames = list(services.face.idle)
        return RawResponse(b"".join(struct.pack("<I", len(jpg)) + jpg for jpg in frames), "application/octet-stream")

    @route("POST", "/api/face/begin")
    def face_begin(body: dict, query: dict) -> Any:
        services.last_activity = time.monotonic()
        return {"session": face_call(services.face.begin)}

    @route("POST", "/api/face/end")
    def face_end(body: dict, query: dict) -> Any:
        session = face_session(body, query)
        pieces = body.get("pieces")
        if pieces is not None and (not isinstance(pieces, int) or isinstance(pieces, bool) or not 0 <= pieces <= 10000):
            raise ApiError(400, "pieces must be a whole number.")
        face_call(lambda: services.face.end(session, pieces))
        return {"ok": True}

    @route("POST", "/api/face/cancel")
    def face_cancel(body: dict, query: dict) -> Any:
        session = face_session(body, query) if body.get("session") else ""
        face_call(lambda: services.face.cancel(session))
        return {"ok": True}

    @route("POST", "/api/face/clock")
    def face_clock(body: dict, query: dict) -> Any:
        session = face_session(body, query)
        try:
            seconds = float(body.get("t", 0))
        except (TypeError, ValueError) as error:
            raise ApiError(400, "t must be a number.") from error
        if not math.isfinite(seconds) or seconds < 0:
            raise ApiError(400, "t must be a number.")
        face_call(lambda: services.face.clock(session, seconds))
        return {"ok": True}

    @route("POST", "/api/face/report")
    def face_report(body: dict, query: dict) -> Any:
        # How well her voice and face kept together in one reply: numbers only, kept in
        # face-sync.log in the data folder for checking lip sync.
        session = face_session(body, query)
        fields = ("speaking", "held", "worstLag", "stalls", "stalledMs")
        values = {}
        for name in fields:
            value = body.get(name, 0)
            if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 10**7:
                raise ApiError(400, f"{name} must be a whole number.")
            values[name] = value
        services.face.log_sync(session, values)
        return {"ok": True}

    @route("GET", "/api/face/frames")
    def face_frames(body: dict, query: dict) -> Any:
        session = face_session({}, query)
        try:
            after = int((query.get("after") or ["-1"])[0])
        except ValueError as error:
            raise ApiError(400, "after must be a whole number.") from error
        data, info = face_call(lambda: services.face.frames(session, after))
        return RawResponse(data, "application/octet-stream", {
            "X-Face-Done": "1" if info["done"] else "0", "X-Face-Total": str(info["total"]), "X-Face-Planned": str(info["planned"])})

    @route("GET", "/api/tests")
    def tests_overview(body: dict, query: dict) -> Any:
        return services.tests_overview()

    @route("POST", "/api/tests/run")
    def tests_run(body: dict, query: dict) -> Any:
        ids = body.get("ids") or None
        if ids is not None and (not isinstance(ids, list) or len(ids) > 500):
            raise ApiError(400, "ids must be a list of test ids.")
        return services.run_tests(ids, str(body.get("label") or ""))

    @route("POST", "/api/tests/stop")
    def tests_stop(body: dict, query: dict) -> Any:
        return services.evals.stop()

    @route("GET", "/api/tests/results/(?P<result_id>\\d{8}T\\d{6}Z)")
    def tests_result(body: dict, query: dict, result_id: str) -> Any:
        try:
            return services.evals.result(result_id)
        except EvalError as error:
            raise ApiError(404, str(error)) from error

    @route("GET", "/api/hardware")
    def get_hardware(body: dict, query: dict) -> Any:
        return services.hardware()

    @route("POST", "/api/settings")
    def post_settings(body: dict, query: dict) -> Any:
        before = services.settings.load()
        try:
            saved = services.settings.update(body)
        except SettingsError as error:
            raise ApiError(400, str(error)) from error
        try:
            services.prefsync.publish(before, saved)  # your other computers pick it up
        except OSError as error:
            services.audit.record("preferences_sync_failed", error=type(error).__name__)
        if saved["voice_tts"] != "voicea":
            # Your own voice holds several GB of memory while it runs; free it when unused.
            services.tts.voicea.stop()
        if "memory_vault" in body:
            services.audit.record("memory_vault_set", on=bool(saved["memory_vault"]))
            services.brain.poke()  # index the new vault (or forget the old one) now
        if saved.get("remote_model_url"):
            services.remote.start()
        services.remote.recheck()
        for other in services.folders.others:
            other.recheck()
        return saved

    @route("GET", "/api/selfcheck")
    def selfcheck_status(body: dict, query: dict) -> Any:
        status = services.selfcheck.status()
        # The list shows summaries; a report's test answers stay in its eval result.
        status["reports"] = [{key: report.get(key) for key in ("id", "trigger", "started", "tests", "previous_score", "change", "lesson", "improvement", "stopped", "error", "health")}
                             for report in services.selfcheck.reports()[:20]]
        return status

    @route("POST", "/api/selfcheck/run")
    def selfcheck_run(body: dict, query: dict) -> Any:
        why = services.idle_for_self_check()
        if why and why != "used in the last 20 minutes":
            raise ApiError(409, f"Not now: {why}.")
        return services.selfcheck.start("manual")

    @route("POST", "/api/selfcheck/stop")
    def selfcheck_stop(body: dict, query: dict) -> Any:
        services.selfcheck.give_way()
        return services.selfcheck.status()

    @route("POST", "/api/selfcheck/undo")
    def selfcheck_undo(body: dict, query: dict) -> Any:
        try:
            return services.selfcheck.undo(str(body.get("change_id") or ""))
        except ValueError as error:
            raise ApiError(400, str(error)) from error

    @route("POST", "/api/model-key")
    def post_model_key(body: dict, query: dict) -> Any:
        """Set (or, with an empty key, clear) the key a model server asks for. The key is
        never sent back, shown or logged: only whether one is set."""
        try:
            services.model_key.set(str(body.get("key") or ""))
        except ValueError as error:
            raise ApiError(400, str(error)) from error
        services.audit.record("model_key_set", on=services.model_key.is_set())
        services.remote.recheck()
        return {"model_key_set": services.model_key.is_set()}

    @route("GET", "/api/search-key")
    def get_search_key(body: dict, query: dict) -> Any:
        return {"set": services.search_key.is_set()}

    @route("POST", "/api/search-key")
    def post_search_key(body: dict, query: dict) -> Any:
        """Set (or, when empty, forget) the search service's key. Never sent back, shown or logged."""
        try:
            services.search_key.set(str(body.get("key") or ""))
        except ValueError as error:
            raise ApiError(400, str(error)) from error
        services.audit.record("search_key_set", on=services.search_key.is_set())
        return {"set": services.search_key.is_set()}

    @route("GET", "/api/meters")
    def get_meters(body: dict, query: dict) -> Any:
        return services.meters()

    @route("POST", "/api/remote-model/check")
    def check_remote_model(body: dict, query: dict) -> Any:
        """Check the other computer now, step by step (cable, model server port, model and key)."""
        return services.remote.diagnose()

    @route("POST", "/api/remote-model/wake")
    def wake_remote_model(body: dict, query: dict) -> Any:
        """Wake the other computer when it is asleep (a wake signal on its own cable only)."""
        return services.wake_other_computer()

    @route("POST", "/api/pairing-code")
    def post_pairing_code(body: dict, query: dict) -> Any:
        """Set (or, when empty, forget) the code the helper on another computer showed. Never sent back or logged."""
        at = next((at for at, other in enumerate(services.folders.others) if other.id == str(body.get("computer") or OTHER_ID)), None)
        if at is None:
            raise ApiError(400, "Unknown computer.")
        stored = services.pairing_codes[at]
        try:
            stored.set(str(body.get("code") or ""))
        except ValueError as error:
            raise ApiError(400, str(error)) from error
        services.audit.record("pairing_code_set", computer=services.folders.others[at].id, on=stored.is_set())
        services.folders.others[at].recheck()
        return {"code_set": stored.is_set()}

    @route("GET", "/api/claude-line")
    def claude_line_status(body: dict, query: dict) -> Any:
        return services.claude.status()

    @route("POST", "/api/claude-line")
    def claude_line_set_up(body: dict, query: dict) -> Any:
        """Set or clear the address, token and answers folder. The token is never sent back."""
        services.claude.set_up(**{key: str(body[key] or "") for key in ("url", "token", "folder") if key in body})
        status = services.claude.status()
        services.audit.record("claude_line_set_up", on=status["ready"])
        return status

    @route("GET", "/api/security-report")
    def security_report_status(body: dict, query: dict) -> Any:
        return services.security.status()

    @route("POST", "/api/security-report")
    def security_report_set_up(body: dict, query: dict) -> Any:
        """Set or clear the address and key. The key is never sent back."""
        try:
            services.security.set_up(**{key: str(body[key] or "") for key in ("url", "key") if key in body})
        except ReportError as error:
            raise ApiError(400, str(error)) from error
        status = services.security.status()
        if status["ready"]:  # one read now, so a wrong address or key shows here and not in a chat
            status["problem"] = services.security.check()
        services.audit.record("security_report_set_up", on=status["ready"])
        return status

    # ---- the security wall (wall.py). Not in LOCKED_ROUTES: locked means off ------------
    @route("GET", "/api/wall")
    def wall_view(body: dict, query: dict) -> Any:
        return services.wall.view()

    @route("POST", "/api/wall/check")
    def wall_check(body: dict, query: dict) -> Any:
        services.wall.check()
        services.audit.record("security_wall_check")
        return services.wall.view()

    @route("POST", "/api/wall/say")
    def wall_say(body: dict, query: dict) -> Any:
        services.wall.say(str(body.get("device") or ""), str(body.get("check") or ""), body.get("done") is True)
        return services.wall.view()

    @route("POST", "/api/wall/open")
    def wall_open(body: dict, query: dict) -> Any:
        check = str(body.get("check") or "")
        services.wall.open_page(check)
        services.audit.record("security_wall_page", check=check)
        return {"opened": True}

    @route("POST", "/api/wall/phones")
    def wall_add_phone(body: dict, query: dict) -> Any:
        added = services.wall.add_phone(str(body.get("name") or ""))
        return {**services.wall.view(), "added": added}

    @route("DELETE", "/api/wall/phones/(?P<device>phone-[0-9a-f]{8})")
    def wall_remove_phone(body: dict, query: dict, device: str) -> Any:
        services.wall.remove_phone(device)
        return services.wall.view()

    # What goes online from this computer (traffic.py). It watches; it can't block anything.
    @route("GET", "/api/wall/traffic")
    def traffic_view(body: dict, query: dict) -> Any:
        return services.traffic.view()

    @route("POST", "/api/wall/traffic")
    def traffic_switch(body: dict, query: dict) -> Any:
        on = body.get("on") is True
        services.traffic.switch(on)
        services.audit.record("traffic_watch", on=on)
        return services.traffic.view()

    @route("DELETE", "/api/wall/traffic")
    def traffic_forget(body: dict, query: dict) -> Any:
        services.traffic.forget()
        services.audit.record("traffic_forgotten")
        return services.traffic.view()

    @route("GET", "/api/sealed-browser")
    def sealed_status(body: dict, query: dict) -> Any:
        return services.sealed.status()

    @route("POST", "/api/sealed-browser/(?P<action>setup|update|remove|cancel|close|open)")
    def sealed_action(body: dict, query: dict, action: str) -> Any:
        try:
            if action == "open":
                services.sealed.open(clean_url(body.get("url", "")))
                services.audit.record("sealed_browser", action="open", ok=True)
            elif action == "close":
                services.sealed.close()
                services.audit.record("sealed_browser", action="close", ok=True)
            elif action == "cancel":
                services.sealed.cancel()
            else:
                services.sealed.begin(action)
        except (SealedError, NetError, DesktopError) as error:
            raise ApiError(409, str(error)) from error
        return services.sealed.status()

    @route("GET", "/api/claude-line/messages")
    def claude_line_messages(body: dict, query: dict) -> Any:
        return {"ready": services.claude.ready(), "messages": services.claude.messages()}

    # The room with outside models (room.py). Not in LOCKED_ROUTES: only the owner, while the
    # window is unlocked. The door has a few routes of its own for the owner's phone (door.py).
    @route("GET", "/api/room")
    def room_status(body: dict, query: dict) -> Any:
        return {**services.room.status(check=True), "rooms": services.room.list(), "shareable": services.room.shareable()}

    @route("GET", "/api/room/progress")
    def room_progress(body: dict, query: dict) -> Any:
        return {**services.room.status(), "room": services.room.view(services.room.get((query.get("id") or [""])[0]))}

    @route("POST", "/api/room/seat")
    def room_seat(body: dict, query: dict) -> Any:
        services.room.switch(str(body.get("seat") or ""), body.get("on") is True)
        return services.room.status()

    @route("POST", "/api/room/model")
    def room_model(body: dict, query: dict) -> Any:
        services.room.choose(str(body.get("seat") or ""), str(body.get("model") or ""), str(body.get("level") or ""))
        return services.room.status()

    @route("POST", "/api/room/stop")
    def room_stop(body: dict, query: dict) -> Any:
        services.room.stop()
        return services.room.status()

    # Keeping or rejecting a proposal is the owner's: only this window and the owner's phone get here.
    @route("GET", "/api/room/plan")
    def room_plan(body: dict, query: dict) -> Any:
        return services.room.view_plan()

    @route("POST", "/api/room/plan")
    def room_plan_edit(body: dict, query: dict) -> Any:
        return services.room.edit_plan(str(body.get("text") or ""), str(body.get("version") or ""))

    @route("POST", "/api/room/(?P<room_id>m[0-9a-f]{12})/proposal")
    def room_proposal(body: dict, query: dict, room_id: str) -> Any:
        if not isinstance(body.get("keep"), bool):
            raise ApiError(400, "Keep it or reject it.")
        return services.room.view(services.room.decide(room_id, str(body.get("proposal") or ""), body["keep"], str(body.get("reason") or "")))

    @route("POST", "/api/room/new")
    def room_new(body: dict, query: dict) -> Any:
        return services.room.view(services.room.create())

    @route("POST", "/api/room/document")
    def room_document(body: dict, query: dict) -> Any:
        """A document for one room. Nothing leaves this computer until the owner presses Send."""
        name = clean_file_name((query.get("name") or [""])[0])
        refused = services.folders.computer.secret_name(name)
        if refused:
            raise ApiError(400, f"{name}: {refused}")
        return services.room.view(services.room.add_document((query.get("room") or [""])[0], name, body.get("file") or b""))

    @route("DELETE", "/api/room/(?P<room_id>m[0-9a-f]{12})")
    def room_delete(body: dict, query: dict, room_id: str) -> Any:
        services.room.delete(room_id)
        return {"rooms": services.room.list()}

    @route("POST", "/api/room/(?P<room_id>m[0-9a-f]{12})/share")
    def room_share(body: dict, query: dict, room_id: str) -> Any:
        name = str(body.get("name") or "")
        return services.room.view(services.room.unshare(room_id, name) if body.get("remove") is True else services.room.share(room_id, name))

    @route("POST", "/api/room/(?P<room_id>m[0-9a-f]{12})/messages")
    def room_send(body: dict, query: dict, room_id: str) -> Any:
        seats, rounds = body.get("seats"), body.get("rounds", 1)
        if not isinstance(seats, list) or not isinstance(rounds, int) or isinstance(rounds, bool):
            raise ApiError(400, "Pick who should answer, and how many rounds.")
        services.last_activity = time.monotonic()
        return services.room.view(services.room.send(room_id, str(body.get("text") or ""), [str(seat) for seat in seats], rounds))

    # Phones and other people (door.py). Not in LOCKED_ROUTES, and the door has no such routes:
    # the list changes only here, in the owner's own window, while it is unlocked.
    @route("GET", "/api/door")
    def door_status(body: dict, query: dict) -> Any:
        return services.door.status()

    @route("POST", "/api/door")
    def door_set_up(body: dict, query: dict) -> Any:
        services.people.set_up(on=body.get("on") is True, address=str(body.get("address") or ""))
        services.door.apply()
        services.audit.record("door_switched", on=body.get("on") is True)
        return services.door.status()

    @route("POST", "/api/door/site")
    def door_site(body: dict, query: dict) -> Any:
        services.people.set_site(str(body.get("site") or ""))
        services.audit.record("door_site", on=bool(services.people.site()))
        return services.door.status()

    @route("POST", "/api/door/people")
    def door_add(body: dict, query: dict) -> Any:
        person, code = services.people.add(body.get("name"), body.get("login"), str(body.get("role") or "member"))
        services.audit.record("door_person_added", person=person["id"], role=person["role"])
        return {"code": code, **services.door.status()}

    @route("POST", "/api/door/people/(?P<person_id>u[0-9a-f]{10})/code")
    def door_new_code(body: dict, query: dict, person_id: str) -> Any:
        code = services.people.reset(person_id)
        services.audit.record("door_person_reset", person=person_id)
        return {"code": code, **services.door.status()}

    @route("DELETE", "/api/door/people/(?P<person_id>u[0-9a-f]{10})")
    def door_remove(body: dict, query: dict, person_id: str) -> Any:
        services.people.remove(person_id)
        services.door.forget(person_id)
        services.audit.record("door_person_removed", person=person_id)
        return services.door.status()

    @route("POST", "/api/engine/start")
    def engine_start(body: dict, query: dict) -> Any:
        return services.engine.start(services.settings.load())

    @route("GET", "/api/engine/external-models")
    def external_models(body: dict, query: dict) -> Any:
        url = services.settings.load()["external_url"]
        try:
            return {"url": url, "models": list_external_models(url, services.model_key.get())}
        except EngineError as error:
            raise ApiError(400, str(error)) from error

    # ---- courses Sam can teach (courses.py) ----------------------------------------
    @route("GET", "/api/courses")
    def courses_list(body: dict, query: dict) -> Any:
        return services.courses.summary()

    @route("POST", "/api/courses/start")
    def course_start(body: dict, query: dict) -> Any:
        """A new chat that teaches this course to this learner, from where they stopped."""
        try:
            course = services.courses.course(str(body.get("course") or ""))
            session = services.courses.begin(course["id"], str(body.get("learner") or ""), str(body.get("lesson") or ""))
        except CourseError as error:
            raise ApiError(400, str(error)) from error
        name = next(learner["name"] for learner in services.courses.learners() if learner["key"] == session["learner"])
        conversation = services.conversations.create()
        services.audit.record("course_started", conversation_id=conversation["id"], course=course["id"])
        return services.conversations.set_course(conversation["id"], session, f"{course['title']}: {name}")

    @route("POST", "/api/courses/share")
    def course_share(body: dict, query: dict) -> Any:
        """Whether people who sign in from their own device may take this course."""
        try:
            services.courses.share(str(body.get("course") or ""), body.get("on") is True)
        except CourseError as error:
            raise ApiError(400, str(error)) from error
        services.audit.record("course_shared", course=str(body.get("course")), on=body.get("on") is True)
        return services.courses.summary()

    @route("POST", "/api/courses/sign-off")
    def course_sign_off(body: dict, query: dict) -> Any:
        """The owner signs a finished lesson off, from the page. Sam has no way to do this."""
        try:
            record = services.courses.sign_off(str(body.get("learner") or ""), str(body.get("course") or ""), str(body.get("lesson") or ""), str(body.get("note") or ""))
        except CourseError as error:
            raise ApiError(400, str(error)) from error
        services.audit.record("course_signed_off", course=str(body.get("course") or ""), lesson=str(body.get("lesson") or ""))
        return record

    @route("POST", "/api/courses/review")
    def course_review(body: dict, query: dict) -> Any:
        """A person's verdict on a hands-on test's report, from the page. Sam has no way to do this."""
        met = body.get("met")
        try:
            verdict = services.courses.review(str(body.get("learner") or ""), str(body.get("course") or ""), str(body.get("lesson") or ""), str(body.get("reviewer") or ""), met if isinstance(met, list) else [], body.get("live") is True, str(body.get("note") or ""))
        except CourseError as error:
            raise ApiError(400, str(error)) from error
        services.audit.record("course_report_reviewed", course=str(body.get("course")), lesson=str(body.get("lesson")), passed=verdict["passed"])
        return verdict

    @route("POST", "/api/courses/certificate")
    def course_certificate(body: dict, query: dict) -> Any:
        """Makes a certificate, from the page. Sam has no way to do this."""
        try:
            facts = services.courses.certify(str(body.get("learner") or ""), str(body.get("course") or ""), str(body.get("name") or ""), str(body.get("signer") or ""))
        except CourseError as error:
            raise ApiError(400, str(error)) from error
        services.audit.record("certificate_made", course=facts["course"], number=facts["number"])
        return facts

    @route("GET", "/api/courses/certificates/(?P<number>[A-Za-z0-9-]{1,24})")
    def certificate_check(body: dict, query: dict, number: str) -> Any:
        try:
            return services.courses.certificate(number)
        except CourseError as error:
            raise ApiError(404, str(error)) from error

    @route("POST", "/api/courses/certificates/(?P<number>[A-Za-z0-9-]{1,24})/open")
    def certificate_open(body: dict, query: dict, number: str) -> Any:
        """Opens the certificate's page in this computer's browser, where it can be printed."""
        try:
            path = services.courses.certificate_file(number)
        except CourseError as error:
            raise ApiError(404, str(error)) from error
        return {"file": str(path), "opened": webbrowser.open(path.as_uri())}

    @route("GET", r"/api/courses/(?P<course_id>[a-z0-9][a-z0-9-]{0,39})/pictures/(?P<name>[A-Za-z0-9_-]{1,81}\.(?:png|jpg))")
    def course_picture(body: dict, query: dict, course_id: str, name: str) -> Any:
        try:
            data, kind = services.courses.picture(course_id, name)
        except CourseError as error:
            raise ApiError(404, str(error)) from error
        return RawResponse(data, kind)

    @route("GET", "/api/extensions")
    def extensions(body: dict, query: dict) -> Any:
        return {"skills": services.skills.as_dicts(), "skills_folder": str(services.skills.folder),
                "plugins": [asdict(plugin) for plugin in services.plugins.list()]}

    @route("POST", "/api/skills/(?P<name>[a-z0-9][a-z0-9-]{0,39})")
    def skill_toggle(body: dict, query: dict, name: str) -> Any:
        try:
            skill = services.skills.set_enabled(name, bool(body.get("enabled")))
        except SkillError as error:
            raise ApiError(400, str(error)) from error
        services.audit.record("skill_switched", skill=name, enabled=skill.enabled)
        return asdict(skill)

    def lesson_errors(work: Callable[[], Any]) -> Any:
        try:
            work()
        except (LessonError, SkillError) as error:
            raise ApiError(400, str(error)) from error
        return services.lessons.overview()

    @route("GET", "/api/lessons")
    def lessons_overview(body: dict, query: dict) -> Any:
        return services.lessons.overview()

    @route("POST", "/api/lessons")
    def lesson_propose(body: dict, query: dict) -> Any:
        """A coached lesson, put on the same card. It still waits for the person."""
        return lesson_errors(lambda: services.lessons.propose(body.get("lesson"), body.get("when"), body.get("triggers"), playbook=str(body.get("playbook") or ""),
                                                              origin="coached", learned_from=str(body.get("learned_from") or "")))

    @route("POST", "/api/lessons/drafts/(?P<draft_id>d[0-9a-f]{8})")
    def lesson_decide(body: dict, query: dict, draft_id: str) -> Any:
        """The person's decision. Sam has no tool that reaches this."""
        if body.get("keep") is True:
            return lesson_errors(lambda: services.lessons.approve(draft_id, lesson=body.get("lesson"), triggers=body.get("triggers")))
        if body.get("keep") is False:
            return lesson_errors(lambda: services.lessons.reject(draft_id))
        raise ApiError(400, "Say whether to keep it.")

    @route("POST", "/api/lessons/(?P<name>lesson-[0-9a-f]{8})")
    def lesson_switch(body: dict, query: dict, name: str) -> Any:
        return lesson_errors(lambda: services.lessons.switch(name, body.get("enabled") is True))

    @route("DELETE", "/api/lessons/(?P<name>lesson-[0-9a-f]{8})")
    def lesson_remove(body: dict, query: dict, name: str) -> Any:
        return lesson_errors(lambda: services.lessons.remove(name))

    @route("POST", "/api/plugins")
    def plugin_add(body: dict, query: dict) -> Any:
        args = body.get("args") or []
        if isinstance(args, str):
            args = args.split()
        try:
            plugin = services.plugins.add(str(body.get("name") or ""), str(body.get("command") or ""), [str(item) for item in args if isinstance(item, (str, int))],
                                          [str(item) for item in body.get("permissions") or []], str(body.get("description") or ""))
        except PluginError as error:
            raise ApiError(400, str(error)) from error
        services.audit.record("plugin_added", plugin=plugin.id, name=plugin.name)
        return asdict(plugin)

    @route("POST", "/api/plugins/(?P<plugin_id>[a-z][a-z0-9]{1,12})")
    def plugin_update(body: dict, query: dict, plugin_id: str) -> Any:
        try:
            plugin = services.plugins.update(plugin_id, enabled=body.get("enabled") if "enabled" in body else None, ask=body.get("ask") if "ask" in body else None)
        except PluginError as error:
            raise ApiError(400, str(error)) from error
        services.audit.record("plugin_switched", plugin=plugin_id, enabled=plugin.enabled, ask=plugin.ask)
        return asdict(plugin)

    @route("DELETE", "/api/plugins/(?P<plugin_id>[a-z][a-z0-9]{1,12})")
    def plugin_remove(body: dict, query: dict, plugin_id: str) -> Any:
        try:
            return {"removed": services.plugins.remove(plugin_id)}
        except PluginError as error:
            raise ApiError(400, str(error)) from error

    @route("GET", "/api/models/choices")
    def model_choices(body: dict, query: dict) -> Any:
        return services.model_choices()

    @route("POST", "/api/engine/use")
    def engine_use(body: dict, query: dict) -> Any:
        return services.use_model(str(body.get("model_id") or ""), str(body.get("path") or ""))

    @route("POST", "/api/engine/stop")
    def engine_stop(body: dict, query: dict) -> Any:
        return services.engine.stop()

    @route("POST", "/api/models")
    def add_model(body: dict, query: dict) -> Any:
        try:
            return asdict(services.library.add(str(body.get("path") or "")))
        except ModelError as error:
            raise ApiError(400, str(error)) from error

    @route("DELETE", "/api/models/(?P<model_id>m[0-9a-f]{8})")
    def remove_model(body: dict, query: dict, model_id: str) -> Any:
        return {"removed": services.library.remove(model_id)}

    @route("POST", "/api/models/scan")
    def scan_models(body: dict, query: dict) -> Any:
        folder = str(body.get("folder") or "").strip()
        folders = [Path(folder)] if folder else default_search_folders()
        found = []
        for item in folders:
            if item.is_dir():
                found.extend(find_gguf_files(item))
        return {"searched": [str(item) for item in folders], "files": found}

    @route("POST", "/api/folders")
    def add_folder(body: dict, query: dict) -> Any:
        try:
            grant = services.folders.add(str(body.get("path") or ""), str(body.get("mode") or "read"), str(body.get("label") or ""))
        except FolderError as error:
            raise ApiError(400, str(error)) from error
        services.audit.record("folder_added", folder_id=grant.id, mode=grant.mode)
        services.brain.poke()
        return asdict(grant)

    @route("DELETE", "/api/folders/(?P<folder_id>f[0-9a-f]{8})")
    def remove_folder(body: dict, query: dict, folder_id: str) -> Any:
        removed = services.folders.remove(folder_id)
        services.audit.record("folder_removed", folder_id=folder_id)
        services.brain.poke()
        return {"removed": removed}

    def project_or_none(value: Any) -> str | None:
        if value in (None, ""):
            return None
        if not isinstance(value, str) or not services.projects.exists(value):
            raise ApiError(400, "That project doesn't exist.")
        return value

    @route("POST", "/api/conversations")
    def new_conversation(body: dict, query: dict) -> Any:
        if services.guard.locked():
            return services.conversations.create(safe=True)
        if body.get("osap") is True:
            return services.conversations.create(osap=True)
        return services.conversations.create(project_id=project_or_none(body.get("project_id")))

    @route("POST", "/api/conversations/(?P<conversation_id>c[0-9a-f]{12})")
    def update_conversation(body: dict, query: dict, conversation_id: str) -> Any:
        changes: dict[str, Any] = {}
        if "title" in body:
            changes["title"] = body["title"]
        if "project_id" in body:
            changes["project_id"] = project_or_none(body["project_id"])
        if "section" in body:
            if body["section"] is not None and not isinstance(body["section"], str):
                raise ApiError(400, "A section is a name.")
            changes["section"] = body["section"]
        for flag in CHAT_FLAGS:
            if flag in body:
                if not isinstance(body[flag], bool):
                    raise ApiError(400, f"{flag} is true or false.")
                changes[flag] = body[flag]
        if not changes:
            raise ApiError(400, "Nothing to change.")
        conversation = services.conversations.update(conversation_id, **changes)
        services.audit.record("chat_updated", conversation_id=conversation_id, renamed="title" in changes, project_id=conversation.get("project_id"), changed=sorted(changes))
        return {"id": conversation["id"], "title": conversation["title"], "project_id": conversation.get("project_id"), "section": conversation.get("section"), **{flag: bool(conversation.get(flag)) for flag in CHAT_FLAGS}}

    @route("POST", "/api/projects")
    def new_project(body: dict, query: dict) -> Any:
        project = services.projects.create(body.get("name"))
        services.audit.record("project_created", project_id=project["id"])
        return project

    @route("POST", "/api/projects/(?P<project_id>p[0-9a-f]{10})")
    def rename_project(body: dict, query: dict, project_id: str) -> Any:
        return services.projects.rename(project_id, body.get("name"))

    @route("DELETE", "/api/projects/(?P<project_id>p[0-9a-f]{10})")
    def delete_project(body: dict, query: dict, project_id: str) -> Any:
        if not services.projects.delete(project_id):
            raise KeyError("Unknown project.")
        moved = services.conversations.clear_project(project_id)
        services.audit.record("project_deleted", project_id=project_id, chats_kept=moved)
        return {"deleted": True, "chats_kept": moved}

    @route("GET", "/api/conversations/(?P<conversation_id>c[0-9a-f]{12})")
    def get_conversation(body: dict, query: dict, conversation_id: str) -> Any:
        conversation = services.conversations.get(conversation_id)
        conversation.pop("history", None)
        active = services.active_by_conversation.get(conversation_id)
        conversation["active_run"] = active if active and not services.runs[active].done else None
        return conversation

    @route("POST", "/api/conversations/(?P<conversation_id>c[0-9a-f]{12})/memory")
    def set_chat_memory(body: dict, query: dict, conversation_id: str) -> Any:
        text = services.conversations.set_memory(conversation_id, body.get("text"))
        services.audit.record("memory_edited", conversation_id=conversation_id, scope="chat", chars=len(text))
        return {"memory": text}

    @route("POST", "/api/memory")
    def set_memory(body: dict, query: dict) -> Any:
        text = services.memory.merge(body.get("text")) if body.get("merge") is True else services.memory.save(body.get("text"))
        services.audit.record("memory_edited", scope="always", chars=len(text))
        return {"memory": text}

    @route("DELETE", "/api/conversations/(?P<conversation_id>c[0-9a-f]{12})")
    def delete_conversation(body: dict, query: dict, conversation_id: str) -> Any:
        deleted = services.conversations.delete(conversation_id)
        if deleted:
            services.audit.record("chat_deleted", conversation_id=conversation_id)
        return {"deleted": deleted}

    @route("POST", "/api/conversations/(?P<conversation_id>c[0-9a-f]{12})/restore")
    def restore_conversation(body: dict, query: dict, conversation_id: str) -> Any:
        if not services.conversations.restore(conversation_id):
            raise KeyError("That chat is no longer in the trash.")
        services.audit.record("chat_restored", conversation_id=conversation_id)
        return {"restored": True}

    # Artifacts (artifacts.py). None of these are in LOCKED_ROUTES: locked means none.
    ARTIFACT = "/api/conversations/(?P<conversation_id>c[0-9a-f]{12})/artifacts"

    def version_wanted(value: Any) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool) or not str(value).isdigit():
            raise ApiError(400, "A version is a number.")
        return int(value)

    @route("GET", ARTIFACT)
    def list_artifacts(body: dict, query: dict, conversation_id: str) -> Any:
        return {"artifacts": services.artifacts.list(conversation_id)}

    @route("POST", ARTIFACT + "/(?P<artifact_id>a[0-9]{1,3})/view")
    def view_artifact(body: dict, query: dict, conversation_id: str, artifact_id: str) -> Any:
        """One version: its source, and a one-off address for the walled-off frame."""
        about, version = services.artifacts.get(conversation_id, artifact_id, version_wanted(body.get("version")))
        page = render(about, version["content"], services.settings.load().get("theme", "light"))
        return {**about, "showing": version["n"], "source": version["content"], "url": services.artifact_pages.view(page)}

    @route("POST", ARTIFACT + "/(?P<artifact_id>a[0-9]{1,3})/restore")
    def restore_artifact(body: dict, query: dict, conversation_id: str, artifact_id: str) -> Any:
        number = version_wanted(body.get("version"))
        if number is None:
            raise ApiError(400, "Say which version.")
        about = services.artifacts.restore(conversation_id, artifact_id, number)
        services.audit.record("artifact_restored", conversation_id=conversation_id, artifact=artifact_id, version=number)
        return about

    @route("POST", ARTIFACT + "/(?P<artifact_id>a[0-9]{1,3})/save")
    def save_artifact(body: dict, query: dict, conversation_id: str, artifact_id: str) -> Any:
        """The person's own click: a new file in a folder's "AI drafts", never over another."""
        if services.conversations.get(conversation_id).get("private"):
            raise ApiError(400, "This chat holds things from your own website, so what is made in it stays here.")
        about, version = services.artifacts.get(conversation_id, artifact_id, version_wanted(body.get("version")))
        name, text = file_for(about, version["content"], checked=body.get("checked") is True)
        stem, dot, ending = name.rpartition(".")
        for number in range(1, 100):
            try:
                saved = services.files.write_draft(str(body.get("folder_id") or ""), f"{stem} ({number}){dot}{ending}" if number > 1 else name, text)
                break
            except FolderError as error:
                if "already exists" not in str(error):
                    raise ApiError(400, str(error)) from error
        else:
            raise ApiError(400, "There are too many files with that name already.")
        services.audit.record("artifact_saved", conversation_id=conversation_id, artifact=artifact_id, version=version["n"], path=saved["path"], **({"checked": body.get("checked") is True} if about["kind"] == "sitrep" else {}))
        return saved

    @route("POST", "/api/conversations/(?P<conversation_id>c[0-9a-f]{12})/messages")
    def send_message(body: dict, query: dict, conversation_id: str) -> Any:
        run = services.start_chat(conversation_id, str(body.get("text") or ""), voice=body.get("voice") is True, assist=body.get("assist") is True, files=body.get("files"), osap_layers=body.get("osap_layers"))
        return {"run_id": run.id}

    @route("POST", "/api/attachments")
    def add_attachment(body: dict, query: dict) -> Any:
        """A file for the next message. Only its text is kept, and nothing reads it until it is sent."""
        name = clean_file_name((query.get("name") or [""])[0])
        refused = services.folders.computer.secret_name(name)
        if refused:
            raise ApiError(400, f"{name}: {refused}")
        item = services.attachments.add(name, body.get("file") or b"")
        # Sizes only: never the name, never the words.
        services.audit.record("file_added", kind=Path(name).suffix.lower()[:10], bytes=len(body.get("file") or b""), chars=item["chars"])
        return {key: item[key] for key in ("id", "name", "chars", "cut")}

    @route("DELETE", "/api/attachments/(?P<attachment_id>a[0-9a-f]{12})")
    def remove_attachment(body: dict, query: dict, attachment_id: str) -> Any:
        return {"removed": services.attachments.discard(attachment_id)}

    @route("GET", "/api/photo")
    def photo_state(body: dict, query: dict) -> Any:
        return {"on": bool(services.settings.load().get("photo_places")), **services.photos.state()}

    @route("POST", "/api/photo")
    def photo_read(body: dict, query: dict) -> Any:
        """One photo, for the one reader the person pressed the button for (photo.py)."""
        if not services.settings.load().get("photo_places"):
            raise ApiError(403, "Photo places is switched off. Turn it on in Settings > Computer and network.")
        by = str(body.get("by") or "")
        if by == "sam" and services.answering():
            raise ApiError(409, "Sam is answering something. Try again when she is done.")
        try:
            photo = base64.b64decode(str(body.get("photo") or ""), validate=True)
            number = services.photos.start(photo, by=by, view=str(body.get("view") or ""), hint=str(body.get("hint") or ""), photo_sha256=str(body.get("sha256") or ""))
        except ValueError as error:
            raise ApiError(400, str(error) if isinstance(error, PhotoError) else "That isn't a photo Sam can read.") from error
        services.audit.record("photo_read", by=by, bytes=len(photo))  # never what it shows or where
        return {"id": number}

    @route("POST", "/api/photo/stop")
    def photo_stop(body: dict, query: dict) -> Any:
        services.photos.clear()
        return {"ok": True}

    # The terminal window: only to watch and to stop. Commands start from a chat, after Allow.
    @route("GET", "/api/terminal")
    def terminal(_body, query):
        after = (query.get("after") or ["0"])[0]
        return services.commands.terminal.since(int(after) if after.isdigit() else 0)

    @route("POST", "/api/terminal/stop")
    def terminal_stop(_body, _query):
        return {"stopped": services.commands.terminal.stop()}

    @route("POST", "/api/terminal/clear")
    def terminal_clear(_body, _query):
        services.commands.terminal.clear()
        return {"ok": True}

    @route("GET", "/api/runs/(?P<run_id>r[0-9a-f]{12})/events")
    def run_events(body: dict, query: dict, run_id: str) -> Any:
        run = services.run(run_id)
        after = int((query.get("after") or ["0"])[0] or 0)
        wait = min(25.0, float((query.get("wait") or ["0"])[0] or 0))
        events = run.events_after(after, wait)
        return {"events": events, "done": run.done, "tasks": run.tasks}

    @route("POST", "/api/runs/(?P<run_id>r[0-9a-f]{12})/stop")
    def stop_run(body: dict, query: dict, run_id: str) -> Any:
        run = services.run(run_id)
        run.stop.set()
        run.emit("note", agent="app", text="Stop pressed. Finishing the current step.")
        return {"stopping": True}

    @route("POST", "/api/runs/(?P<run_id>r[0-9a-f]{12})/approvals/(?P<approval_id>a[0-9a-f]{10})")
    def answer_approval(body: dict, query: dict, run_id: str, approval_id: str) -> Any:
        run = services.run(run_id)
        decision = str(body.get("decision") or "")
        if not run.answer(approval_id, decision):
            raise ApiError(400, "That request was already answered or has expired.")
        services.audit.record("command_decision", run_id=run_id, approval_id=approval_id, decision=decision)
        return {"ok": True}

    @route("POST", "/api/runs/(?P<run_id>r[0-9a-f]{12})/map/(?P<map_id>m[0-9a-f]{10})")
    def map_moved(body: dict, query: dict, run_id: str, map_id: str) -> Any:
        if not services.run(run_id).map_answer(map_id, body.get("ok") is True, str(body.get("text") or "")):
            raise ApiError(400, "That move was already answered or has expired.")
        return {"ok": True}

    @route("GET", "/api/runs/(?P<run_id>r[0-9a-f]{12})/changes")
    def run_changes(body: dict, query: dict, run_id: str) -> Any:
        return {"changes": services.files.list_changes(run_id)}

    @route("POST", "/api/changes/(?P<change_id>c\\d+[0-9a-f]{6})/undo")
    def undo_change(body: dict, query: dict, change_id: str) -> Any:
        try:
            result = services.files.undo_change(change_id)
        except FolderError as error:
            raise ApiError(400, str(error)) from error
        services.audit.record("change_undone", change_id=change_id)
        return result

    @route("GET", "/api/voice/status")
    def voice_status(body: dict, query: dict) -> Any:
        settings = services.settings.load()
        return {
            "speech_in": services.stt.status(),
            "speech_in_ready_to_start": bool(settings["voice_stt_path"] and settings["voice_stt_model"]),
            "speech_out": settings["voice_tts"],
            "kokoro_installed": kokoro_available(),
            "kokoro_voices": services.tts.kokoro_voices(settings) if settings["voice_tts"] == "kokoro" else [],
        }

    @route("POST", "/api/voice/transcribe")
    def voice_transcribe(body: dict, query: dict) -> Any:
        services.last_activity = time.monotonic()
        services.selfcheck.give_way()
        try:
            # Remembered names help speech recognition spell them the way the person does.
            hints = services.memory.load()
            chat = str((query.get("conversation") or [""])[0])
            if chat:
                try:
                    hints = "\n".join(part for part in (hints, services.conversations.memory(chat)) if part)
                except KeyError:
                    pass
            # "aside" is a word said over her: heard in the chat's language, but no turn of its own.
            return services.hear(body.get("audio") or b"", hints=hints, chat=chat, held=services.spoken_language, turns=services.turn_language, aside=query.get("aside") == ["1"])
        except VoiceError as error:
            raise ApiError(400, str(error)) from error

    @route("POST", "/api/voice/turn")
    def voice_turn(body: dict, query: dict) -> Any:
        """Does what was just said sound finished? Only an opinion; the window decides."""
        settings = services.settings.load()
        if not settings["voice_smart_turn"]:
            raise ApiError(409, "Smart Turn is off.")
        started = time.monotonic()
        try:
            result = services.turn.check(body.get("audio") or b"", settings)
        except VoiceError as error:
            raise ApiError(400, str(error)) from error
        services.audit.record("voice_turn", done=result["done"], chance=result["chance"], took_ms=round((time.monotonic() - started) * 1000))
        return result

    @route("POST", "/api/voice/talkover")
    def voice_talkover(body: dict, query: dict) -> Any:
        """Is someone cutting in on her? Only an opinion; the window decides."""
        settings = services.settings.load()
        if not settings["voice_smart_talkover"]:
            raise ApiError(409, "The talk-over check is off.")
        try:
            result = services.talkover.listen(body.get("audio") or b"", settings, start=query.get("start") == ["1"])
        except VoiceError as error:
            raise ApiError(400, str(error)) from error
        if result["stop"]:
            services.audit.record("voice_talkover", chance=result["chance"])
        return result

    @route("POST", "/api/voice/warm")
    def voice_warm(body: dict, query: dict) -> Any:
        """Start speech recognition ahead of time, so the first thing said in
        conversation mode is not slowed down by loading the speech model."""
        settings = services.settings.load()
        if settings["voice_tts"] in ("kokoro", "piper"):
            # Her own voice too: loading it added 2 to 4 seconds to the first answer.
            def load_voice() -> None:
                try:
                    services.tts.synthesize("Hi.", settings)
                except VoiceError:
                    pass  # said when she has something to say
            threading.Thread(target=load_voice, name="warm-voice", daemon=True).start()
        try:
            services.stt.ensure_started(settings)
            # Tiny transcriptions as well: the first one on a graphics card can take half
            # a minute while it prepares, and each audio size it uses costs about a second
            # the first time. That should not happen mid-sentence.
            for size in ([512, 768, 0] if settings["voice_fast_stt"] else [0]):
                services.stt.transcribe(silent_wav(0.6), settings, audio_ctx=size)
        except VoiceError as error:
            raise ApiError(400, str(error)) from error
        conversation_id = str(body.get("conversation_id") or "")
        if conversation_id:
            services.prime_chat(conversation_id, assist=body.get("assist") is True)
        status = dict(services.stt.status())
        if settings["voice_smart_turn"]:
            try:
                services.turn.check(silent_wav(0.6), settings)
            except VoiceError as error:
                status["turn_error"] = str(error)  # listening still works, with the ordinary pause
        if settings["voice_smart_talkover"]:
            try:
                services.talkover.listen(bytes(4 * 3200), settings, start=True)
            except VoiceError as error:
                status["talkover_error"] = str(error)  # talking over her still works, by loudness
        return status

    @route("POST", "/api/voice/stop")
    def voice_stop(body: dict, query: dict) -> Any:
        services.stt.stop()
        return services.stt.status()

    @route("POST", "/api/voice/script")
    def voice_script(body: dict, query: dict) -> Any:
        return {"chunks": speech_chunks(str(body.get("text") or "")[:200_000])}

    @route("GET", "/api/voice/voices")
    def voice_list(body: dict, query: dict) -> Any:
        settings = services.settings.load()
        kokoro_ready = bool(settings["voice_kokoro_model"] and settings["voice_kokoro_voices"]) and kokoro_available()
        names = services.tts.kokoro_voices(settings) if kokoro_ready else []
        return {
            "current": {"voice_tts": settings["voice_tts"], "voice_kokoro_voice": settings["voice_kokoro_voice"], "voice_indonesian_model": settings["voice_indonesian_model"]},
            "kokoro": {"ready": bool(names), "voices": [describe_kokoro_voice(name) for name in names]},
            "voicea": {"configured": bool(settings["voice_voicea_python"] and settings["voice_voicea_folder"]), **services.tts.voicea.status()},
        }

    @route("POST", "/api/voice/speak")
    def voice_speak(body: dict, query: dict) -> Any:
        settings = services.settings.load()
        # "try": hear a voice before picking it, without saving anything.
        trial = body.get("try")
        if trial is not None:
            if not isinstance(trial, dict):
                raise ApiError(400, "try must be an object.")
            mode = trial.get("voice_tts", settings["voice_tts"])
            if mode not in ("kokoro", "piper", "voicea"):
                raise ApiError(400, "Only Kokoro, Piper or your own voice can be tried here.")
            settings = {**settings, "voice_tts": mode}
            if "voice_kokoro_voice" in trial:
                name = str(trial["voice_kokoro_voice"] or "")
                if not KOKORO_NAME.match(name):
                    raise ApiError(400, "Kokoro voice names look like 'af_heart'.")
                settings["voice_kokoro_voice"] = name
        face = body.get("face")
        if face is not None and (not isinstance(face, dict) or not isinstance(face.get("session"), str) or not isinstance(face.get("seq"), int)):
            raise ApiError(400, "face must be {session, seq}.")
        try:
            started = time.monotonic()
            language = str(body.get("language") or services.speaking_language or "")[:3] or None
            audio = services.tts.synthesize(str(body.get("text") or ""), settings, language)
            services.audit.record("voice_made", chars=len(str(body.get("text") or "")), took_ms=round((time.monotonic() - started) * 1000))
        except VoiceError as error:
            if face:
                services.face.skip(face["session"], face["seq"])
            raise ApiError(400, str(error)) from error
        gesture = {"X-Sam-Gesture": gesture_header(str(body.get("text") or ""), audio)}
        if not face:
            return RawResponse(audio, "audio/wav", gesture)
        # Sam's face: pad the sound to whole video frames and hand it to her, in order.
        # If her face can't take it, the voice still plays.
        try:
            text = str(body.get("text") or "")
            strength = float(settings.get("avatar_face_moods") or 0)
            padded, start, frames = services.face.feed(face["session"], face["seq"], audio, mood=mood_for(text) if strength > 0 else "", strength=strength)
        except FaceError:
            services.face.skip(face["session"], face["seq"])
            return RawResponse(audio, "audio/wav", gesture)
        return RawResponse(padded, "audio/wav", {"X-Face-Start": str(start), "X-Face-Frames": str(frames), **gesture})

    @route("GET", "/api/jobs")
    def list_jobs(body: dict, query: dict) -> Any:
        return {"jobs": services.jobs.list(), "gpu_busy_with": services.arbiter.busy_with()}

    @route("GET", "/api/jobs/(?P<job_id>j[0-9a-f]{12})")
    def get_job(body: dict, query: dict, job_id: str) -> Any:
        return services.jobs.get(job_id)

    @route("POST", "/api/jobs/(?P<job_id>j[0-9a-f]{12})/cancel")
    def cancel_job(body: dict, query: dict, job_id: str) -> Any:
        job = services.jobs.cancel(job_id)
        services.audit.record("job_cancel", job_id=job_id, kind=job["kind"])
        return job

    @route("GET", "/api/audit")
    def audit_tail(body: dict, query: dict) -> Any:
        return {"entries": services.audit.tail()}

    class Handler(BaseHTTPRequestHandler):
        server_version = "AxiomAIEngine"
        sys_version = ""

        def log_message(self, format: str, *args: Any) -> None:  # keep the console quiet
            return

        def _send(self, status: int, payload: bytes, content_type: str, extra: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            for name, value in {**SECURITY_HEADERS, **(extra or {})}.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(payload)

        def _json(self, status: int, value: Any) -> None:
            self._send(status, json.dumps(value, ensure_ascii=False, default=str).encode("utf-8"), "application/json; charset=utf-8")

        def _host_ok(self) -> bool:
            port = port_holder["port"]
            return self.headers.get("Host", "") in {f"127.0.0.1:{port}", f"localhost:{port}"}

        def _dispatch(self, method: str) -> None:
            if not self._host_ok():
                self._json(HTTPStatus.FORBIDDEN, {"error": "Wrong host."})
                return
            parts = urlsplit(self.path)
            if method == "GET" and parts.path in STATIC_FILES:
                name, kind = STATIC_FILES[parts.path]
                data = resources.files("axiom_ai_engine").joinpath("ui", name).read_bytes()
                if name in ("index.html", "assist.html", "terminal.html", "osap.html"):
                    data = data.replace(b"__AXIOM_TOKEN__", token.encode("ascii"))
                    theme = services.settings.load().get("theme", "light")
                    data = data.replace(b'data-theme="light"', f'data-theme="{theme}"'.encode("ascii"), 1)
                extra = None
                if name == "index.html":
                    # The one page that shows artifacts. Naming only their address also stops a
                    # page in the frame from going anywhere else.
                    extra = {"Content-Security-Policy": f"{SECURITY_HEADERS['Content-Security-Policy']}; frame-src {services.artifact_pages.origin}"}
                self._send(HTTPStatus.OK, data, kind, extra)
                return
            if not parts.path.startswith("/api/"):
                self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})
                return
            supplied = self.headers.get("X-Axiom-Token", "")
            if not hmac.compare_digest(supplied.encode("utf-8"), token.encode("utf-8")):
                self._json(HTTPStatus.FORBIDDEN, {"error": "Missing or wrong session token."})
                return
            if services.guard.locked():
                if not services.allowed_while_locked(method, parts.path):
                    self._json(423, {"error": "Sam is locked in safe mode. Ask a grown-up to unlock her.", "locked": True})
                    return
            elif parts.path not in BACKGROUND_ROUTES and self.headers.get("X-Axiom-Background") != "1":
                # Background: the assist window hearing the room. That alone must not keep
                # the app unlocked after the owner has walked away.
                services.guard.seen()
            body: dict[str, Any] = {}
            raw = RAW_UPLOAD_ROUTES.get(parts.path) if method == "POST" else None
            if raw is not None:
                kind, limit = raw
                length = int(self.headers.get("Content-Length") or 0)
                if length > limit:
                    self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "That file is too big." if parts.path in DOCUMENT_ROUTES else "That recording is too long."})
                    return
                if not self.headers.get("Content-Type", "").startswith(kind):
                    self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": f"Send {kind}."})
                    return
                body = {"file" if parts.path in DOCUMENT_ROUTES else "audio": self.rfile.read(length) if length else b""}
            elif method in ("POST", "DELETE"):
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY_BYTES:
                    self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Request too large."})
                    return
                if length:
                    if not self.headers.get("Content-Type", "").startswith("application/json"):
                        self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "Send JSON."})
                        return
                    try:
                        body = json.loads(self.rfile.read(length).decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        self._json(HTTPStatus.BAD_REQUEST, {"error": "Body is not valid JSON."})
                        return
                    if not isinstance(body, dict):
                        self._json(HTTPStatus.BAD_REQUEST, {"error": "Body must be a JSON object."})
                        return
            query = parse_qs(parts.query)
            for route_method, pattern, function in routes:
                if route_method != method:
                    continue
                match = pattern.match(parts.path)
                if match:
                    try:
                        answer = function(body, query, **match.groupdict())
                        if isinstance(answer, RawResponse):
                            self._send(HTTPStatus.OK, answer.payload, answer.content_type, answer.headers)
                        else:
                            self._json(HTTPStatus.OK, answer)
                    except ApiError as error:
                        self._json(error.status, {"error": error.message})
                    except KeyError as error:
                        self._json(HTTPStatus.NOT_FOUND, {"error": str(error).strip("'")})
                    except (ValueError, LLMError, JobError) as error:
                        self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
                    return
            self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})

        def do_GET(self) -> None:
            self._dispatch("GET")

        def do_POST(self) -> None:
            self._dispatch("POST")

        def do_DELETE(self) -> None:
            self._dispatch("DELETE")

    return Handler


class AppServer:
    def __init__(self, services: Services, port: int = 0) -> None:
        self.services = services
        self.token = secrets.token_urlsafe(32)
        self._port = {"port": 0}
        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(services, self.token, self._port))
        self.httpd.daemon_threads = True
        self._port["port"] = int(self.httpd.server_address[1])
        services.artifact_pages = ArtifactServer(self._port["port"], services.guard.locked)
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return self._port["port"]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def start(self) -> None:
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()
        panel.announce(self.services.home, self.port)
        self.services.artifact_pages.start()
        self.services.traffic.start()

    def stop(self) -> None:
        panel.withdraw(self.services.home, self.port)
        self.services.face.stop()
        for other in self.services.folders.others:
            other.stop()
        self.services.prefsync.stop()
        self.services.traffic.stop()
        self.services.sealed.app_closing()
        self.services.artifact_pages.stop()
        self.httpd.shutdown()
        self.httpd.server_close()
