"""Where the app keeps its data, and its settings file.

Everything lives in one data folder on this computer. Nothing is sent anywhere.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from .fileio import atomic_write_json

DEFAULT_SETTINGS: dict[str, Any] = {
    "schema_version": 1,
    # Path to llama.cpp's llama-server executable. The app never downloads it.
    "engine_path": "",
    # "managed": the app starts llama-server itself. "external": use an OpenAI-compatible
    # server that is already running on this computer (for example LM Studio).
    "engine_mode": "managed",
    "external_url": "http://127.0.0.1:1234",
    # Which model to use on the external server (its id, e.g. "qwen3.5-9b"). Empty = the
    # first one the server lists.
    "external_model": "",
    "active_model_id": "",
    "context_size": 16384,
    "gpu_layers": 99,
    # For mixture-of-experts models (Qwen3 Coder 30B A3B, gpt-oss): how many layers keep
    # their experts in normal memory instead of the graphics card. Lets a big model run
    # on an 8 GB card. 0 = everything on the card.
    "cpu_moe_layers": 0,
    "threads": 0,
    "temperature": 0.3,
    "max_output_tokens": 2048,
    "max_steps_per_turn": 16,
    # How many helper agents may think at the same time. 1 = take turns (best on one
    # laptop graphics card). More needs more graphics memory.
    "parallel_agents": 1,
    "max_bytes_read_per_turn": 4 * 1024 * 1024,
}

SETTING_LIMITS: dict[str, tuple[int, int]] = {
    "context_size": (2048, 262144),
    "gpu_layers": (0, 999),
    "cpu_moe_layers": (0, 200),
    "threads": (0, 256),
    "max_output_tokens": (64, 32768),
    "max_steps_per_turn": (1, 60),
    "parallel_agents": (1, 4),
    "max_bytes_read_per_turn": (64 * 1024, 64 * 1024 * 1024),
}


class SettingsError(ValueError):
    pass


def data_home() -> Path:
    """The app's data folder: AXIOM_AI_ENGINE_HOME, else %LOCALAPPDATA%, else ~/.axiom-ai-engine."""

    override = os.environ.get("AXIOM_AI_ENGINE_HOME", "").strip()
    if override:
        root = Path(override)
    elif os.environ.get("LOCALAPPDATA"):
        root = Path(os.environ["LOCALAPPDATA"]) / "AxiomAIEngine"
    else:
        root = Path.home() / ".axiom-ai-engine"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _is_loopback_url(url: str) -> bool:
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    return parts.scheme == "http" and parts.hostname in {"127.0.0.1", "localhost", "::1"}


def validate_settings(value: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SettingsError("Settings must be an object.")
    result = dict(DEFAULT_SETTINGS)
    for key in DEFAULT_SETTINGS:
        if key in value:
            result[key] = value[key]
    if result["engine_mode"] not in {"managed", "external"}:
        raise SettingsError("Engine mode must be 'managed' or 'external'.")
    result["external_url"] = str(result["external_url"]).strip().rstrip("/")
    if not _is_loopback_url(result["external_url"]):
        # The app is offline by design: an engine on another computer would send your files
        # over the network.
        raise SettingsError("The external engine must run on this computer (127.0.0.1).")
    result["engine_path"] = str(result["engine_path"] or "").strip()
    result["external_model"] = str(result["external_model"] or "").strip()
    if len(result["external_model"]) > 300:
        raise SettingsError("That model name is too long.")
    result["active_model_id"] = str(result["active_model_id"] or "").strip()
    for key, (low, high) in SETTING_LIMITS.items():
        try:
            number = int(result[key])
        except (TypeError, ValueError) as error:
            raise SettingsError(f"{key} must be a whole number.") from error
        if not low <= number <= high:
            raise SettingsError(f"{key} must be between {low} and {high}.")
        result[key] = number
    try:
        temperature = float(result["temperature"])
    except (TypeError, ValueError) as error:
        raise SettingsError("temperature must be a number.") from error
    if not 0.0 <= temperature <= 2.0:
        raise SettingsError("temperature must be between 0 and 2.")
    result["temperature"] = temperature
    return result


class SettingsStore:
    def __init__(self, home: Path) -> None:
        self.path = home / "settings.json"
        self._lock = threading.Lock()

    def load(self) -> dict[str, Any]:
        with self._lock:
            if not self.path.exists():
                return dict(DEFAULT_SETTINGS)
            try:
                return validate_settings(json.loads(self.path.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError, SettingsError):
                # A damaged settings file must not stop the app from opening.
                return dict(DEFAULT_SETTINGS)

    def update(self, changes: dict[str, Any]) -> dict[str, Any]:
        current = self.load()
        merged = validate_settings({**current, **changes})
        with self._lock:
            atomic_write_json(self.path, merged)
        return merged
