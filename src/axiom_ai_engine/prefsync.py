"""Keep Sam's personal settings the same on every computer that runs her.

The shared file lives in the memory vault (which a cloud folder such as OneDrive already
copies between computers): ``<vault>/.axiom/sam-preferences.json``. It holds ONLY personal
choices: how she sounds, what she's called, how she answers. Nothing that belongs to one
computer ever goes in it: no model key, addresses, model files, graphics-card or face
settings, folders or paths.

Each change is per setting, and the newest change wins. A computer publishes only the
settings that were actually changed on it, so two computers never overwrite each other's
unrelated changes with stale copies. What arrived, from where, is shown in Settings and
written to the activity log.
"""

from __future__ import annotations

import json
import platform
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .config import SettingsError
from .fileio import atomic_write_json

# Personal choices that should follow the person. Keep this list free of anything that is
# about one computer (paths, addresses, keys, graphics card, face runtime, models).
SHARED_KEYS = (
    "assistant_name", "assistant_full_name", "theme",
    "temperature", "max_output_tokens", "model_thinking", "auto_context",
    "rules_note", "self_check", "self_check_hour", "self_improve",
    "voice_language", "voice_tts", "voice_kokoro_voice", "voice_speed",
    "voice_conversation_pause", "voice_auto_send", "voice_speak_replies",
    "voice_barge_in", "voice_fast_stt",
)
# A speech engine only works where its files are set up. Each needs these local settings.
TTS_NEEDS = {"kokoro": ("voice_kokoro_model", "voice_kokoro_voices"), "piper": ("voice_piper_model",),
             "voicea": ("voice_voicea_python", "voice_voicea_folder")}
FILE_NAME = Path(".axiom") / "sam-preferences.json"
CHECK_SECONDS = 60


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class PrefSync:
    def __init__(self, home: Path, settings: Any, record: Callable[..., None], machine: str | None = None,
                 clock: Callable[[], str] = _now) -> None:
        self.settings = settings  # SettingsStore
        self.record = record
        self.machine = machine or platform.node() or "this computer"
        self.clock = clock
        self.state_path = home / "prefsync.json"
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- where ----------------------------------------------------------------------
    def shared_path(self, settings: dict[str, Any] | None = None) -> Path | None:
        settings = settings or self.settings.load()
        vault = str(settings.get("memory_vault") or "")
        if not settings.get("share_preferences") or not vault or not Path(vault).is_dir():
            return None
        return Path(vault) / FILE_NAME

    def _read(self, path: Path) -> dict[str, Any]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict) or not isinstance(data.get("values"), dict):
            return {}
        data["values"] = {key: value for key, value in data["values"].items() if key in SHARED_KEYS}
        data["changed_at"] = data.get("changed_at") if isinstance(data.get("changed_at"), dict) else {}
        return data

    def _state(self) -> dict[str, Any]:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_state(self, state: dict[str, Any]) -> None:
        atomic_write_json(self.state_path, state)

    # ---- out -------------------------------------------------------------------------
    def publish(self, before: dict[str, Any], after: dict[str, Any]) -> list[str]:
        """Write the shared settings that changed on this computer (before -> after)."""
        path = self.shared_path(after)
        if path is None:
            return []
        changed = [key for key in SHARED_KEYS if before.get(key) != after.get(key)]
        with self._lock:
            data = self._read(path) if path.exists() else {}
            values, stamps = data.get("values", {}), data.get("changed_at", {})
            if not data:  # first computer to share: start the file with everything
                changed = list(SHARED_KEYS)
            changed = [key for key in changed if values.get(key) != after.get(key) or key not in values]
            if not changed:
                return []
            now = self.clock()
            for key in changed:
                values[key] = after.get(key)
                stamps[key] = {"at": now, "by": self.machine}
            atomic_write_json(path, {"version": 1, "values": values, "changed_at": stamps})
            state = self._state()
            seen = state.setdefault("seen", {})
            for key in changed:
                seen[key] = now
            self._save_state(state)
        return changed

    # ---- in --------------------------------------------------------------------------
    def pull(self) -> dict[str, Any]:
        """Take settings another computer changed since this one last looked."""
        settings = self.settings.load()
        path = self.shared_path(settings)
        if path is None:
            return {}
        with self._lock:
            if not path.exists():
                pass
            else:
                data = self._read(path)
                state = self._state()
                seen = state.setdefault("seen", {})
                take: dict[str, Any] = {}
                skipped: list[str] = []
                sources: set[str] = set()
                for key, value in data.get("values", {}).items():
                    stamp = data["changed_at"].get(key) or {}
                    at, by = str(stamp.get("at") or ""), str(stamp.get("by") or "")
                    if not at or at <= str(seen.get(key) or ""):
                        continue
                    seen[key] = at
                    if by == self.machine or settings.get(key) == value:
                        continue
                    if key == "voice_tts" and not all(settings.get(need) for need in TTS_NEEDS.get(str(value), ())):
                        skipped.append(key)  # that voice isn't set up on this computer
                        continue
                    take[key] = value
                    sources.add(by)
                applied: dict[str, Any] = {}
                for key, value in take.items():  # one at a time: one bad value never blocks the rest
                    try:
                        self.settings.update({key: value})
                        applied[key] = value
                    except SettingsError:
                        skipped.append(key)
                if applied or skipped:
                    state["last"] = {"at": self.clock(), "from": ", ".join(sorted(sources)) or "another computer",
                                     "keys": sorted(applied), "skipped": sorted(skipped)}
                    self.record("preferences_synced", keys=sorted(applied), skipped=sorted(skipped),
                                source=state["last"]["from"])
                self._save_state(state)
                return applied
        # No shared file yet: this computer starts it with its own choices.
        self.publish({}, settings)
        return {}

    def status(self) -> dict[str, Any]:
        settings = self.settings.load()
        path = self.shared_path(settings)
        reason = ""
        if not settings.get("share_preferences"):
            reason = "off"
        elif not settings.get("memory_vault"):
            reason = "needs a memory vault (Settings > Memory)"
        elif path is None:
            reason = "the memory vault folder isn't there"
        return {"on": path is not None, "why_not": reason, "machine": self.machine,
                "last": self._state().get("last"), "keys": list(SHARED_KEYS)}

    # ---- loop ------------------------------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="prefsync", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.pull()
            except Exception as error:  # never let a sync problem take the app down
                self.record("preferences_sync_failed", error=type(error).__name__)
            self._stop.wait(CHECK_SECONDS)
