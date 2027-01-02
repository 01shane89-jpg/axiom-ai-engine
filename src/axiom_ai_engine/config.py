"""Where the app keeps its data, and its settings file.

Everything lives in one data folder on this computer. Nothing is sent anywhere.
"""

from __future__ import annotations

import json
import os
import re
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
    # Chat with a model on another computer of yours (for example a second laptop at
    # home): its numeric private address and port, e.g. http://192.168.1.50:8080. Empty =
    # off. When that computer is away, chat uses this computer's own model. The model key
    # is kept in its own file (Settings > Chat model on another computer), never here.
    "remote_model_url": "",
    "remote_model_name": "",
    # While the other computer answers, unload this computer's own chat model to free its
    # graphics card (for the face and hearing). It reloads by itself when that one is away.
    "remote_frees_gpu": True,
    # Keep personal choices (voice, names, how she answers) the same on every computer that
    # runs Sam, through a small file in the memory vault. Never keys, addresses or paths.
    "share_preferences": True,
    # Port of the other computer's read-only graphics report (python -m axiom_ai_engine.gpustat
    # serve). 0 = don't ask it. Same address as remote_model_url, same model key.
    "remote_gpu_port": 8090,
    "theme": "light",  # light | gray | dark, the same three as OSAP
    # The assistant's own name (empty = no name). Used in chat and told to the model.
    "assistant_name": "Sam",
    "assistant_full_name": "Axiom Synthetic Analyst Module",
    # A .ico file for the app window and taskbar (Windows). Empty = the engine's own icon.
    "app_icon": "",
    "active_model_id": "",
    "context_size": 16384,
    # -1 = auto: llama.cpp fits as many layers on the graphics card as its free memory
    # allows and keeps the rest in normal memory. A number forces that many layers.
    "gpu_layers": -1,
    # For mixture-of-experts models (Qwen3 Coder 30B A3B, gpt-oss): how many layers keep
    # their experts in normal memory instead of the graphics card. Lets a big model run
    # on an 8 GB card. 0 = everything on the card.
    "cpu_moe_layers": 0,
    "threads": 0,
    "temperature": 0.3,
    "max_output_tokens": 2048,
    # Let reasoning models think before answering. Slower, and the thinking uses up the
    # answer length.
    "model_thinking": False,
    "auto_context": True,
    # The brain record (shadow.py): ids, hashes and a log of searches, plus meaning search run
    # beside today's word search and only written down. It never changes an answer.
    "brain_record": False,
    "meaning_model": "",  # folder with multilingual-e5-small (model_quantized.onnx, tokenizer.json)
    # Load the chat model when the app opens, so chat and conversation mode answer at once.
    "engine_autostart": True,
    # Sam checks herself once a day while the computer is idle: her health, then her tests.
    "self_check": False,
    "self_check_hour": 3,  # local hour (0-23): the day's check may start in the 3 hours from then
    # After a check, she may try one better version of one of YOUR playbooks and keeps it
    # only if it clearly scores better (undo in Settings). App code never changes itself.
    "self_improve": True,
    # After a job you corrected, she may write one short lesson and show it to you (lessons.py).
    # Nothing is kept or used until you approve it. Private chats and coding jobs are left out.
    "learn_lessons": False,
    "memory_vault": "",
    # Sam's live face: a folder on this computer with the face runtime (Ditto, its model
    # files and her picture), for example C:\\AXIOM\\avatar-ditto. Nothing of it is in this
    # repository. Off by default: it needs about 1.3 GB of graphics memory.
    "avatar_face": False,
    "avatar_face_runtime": "",
    # Let Sam check the network and run nmap scans (network_safety_check, nmap_scan). Off by
    # default. Every scan shows the exact command and waits for the person's Allow, and the
    # risky ones (password, exploit, crash) pause and explain and are asked every time.
    "network_scan": False,
    # Let Sam record this computer's own network traffic with Wireshark and read capture files
    # (wireshark.py). Off by default. Every recording shows the exact command and waits for Allow.
    "wireshark": False,
    # Search the internet by herself when she doesn't know (lookup.py). Off: every search asks
    # first. On: it still asks when the search could carry something private.
    "web_lookup": False,
    # In the panel beside OSAP (panel.py): let Sam go to a place and put public layers on or off.
    # Off by default. The program lets her do it only in its sandbox, never on the real map.
    "osap_map": False,
    # Suggest where a photo was taken (photo.py), for OSAP's own photo tool to measure. Off by
    # default. Her own model then starts with its vision file, when there is one beside it.
    "photo_places": False,
    # The owner's own model for the owner's own chats on this computer (a second model from the
    # library, such as one with fewer refusals). Off by default. Never used in kids' safe mode,
    # private or recording chats, from the phone page, or for other people: those keep the usual
    # model. Only while the other computer answers, so this computer's card is free for it.
    "owner_model_id": "",
    "owner_model_on": False,
    # How much her face shows the mood of what she says (0 = today's calm face, 1 = full).
    "avatar_face_moods": 0.5,
    # How she rests in full body: "stand" (talks with a gesture) or "sit".
    "avatar_body_pose": "stand",
    # A note in the memory vault with standing rules: how the person wants work done.
    # Its text goes into the lead's instructions on every turn. Empty = no rules note.
    "rules_note": "Sam Rules.md",
    # A folder of test notes (see evals.py). Empty = <data home>/tests.
    "tests_folder": "",
    "max_steps_per_turn": 16,
    # How many helper agents may think at the same time. 1 = take turns (best on one
    # laptop graphics card). More needs more graphics memory.
    "parallel_agents": 1,
    "max_bytes_read_per_turn": 4 * 1024 * 1024,
    # ---- voice (all local; see voice.py) ----
    # Speech in: whisper.cpp's whisper-server.exe and a ggml model file (ggml-*.bin).
    "voice_stt_path": "",
    "voice_stt_model": "",
    "voice_language": "auto",
    # Speech recognition on the graphics card. Off by default: the chat model needs it.
    "voice_stt_gpu": False,
    # Speech out: "system" (Windows voices, no setup), "piper", "kokoro" or "off".
    "voice_tts": "system",
    "voice_system_voice": "",
    "voice_piper_path": "",
    "voice_piper_model": "",
    "voice_indonesian_model": "",
    "voice_kokoro_model": "",
    "voice_kokoro_voices": "",
    "voice_kokoro_voice": "af_heart",
    # Your own Qwen3-TTS voice: the python.exe of its environment, its folder (with
    # model\ in it), the speaker name of a fine-tuned model, and whether it may use the
    # graphics card (off: the chat model needs it).
    "voice_voicea_python": "",
    "voice_voicea_folder": "",
    "voice_voicea_speaker": "",
    "voice_voicea_gpu": False,
    "voice_speed": 1.0,
    # Read answers out loud when a turn finishes.
    "voice_speak_replies": False,
    # Send what you said as soon as it is turned into text.
    "voice_auto_send": True,
    # Conversation mode: how long a pause (seconds) means you have finished talking.
    "voice_conversation_pause": 0.8,
    "voice_fast_stt": True,
    # Conversation mode: answer sooner when a sentence clearly sounds finished (turn.py).
    "voice_smart_turn": False,
    "voice_turn_model": "",
    "voice_smart_talkover": False,
    "voice_talkover_model": "",
    # Conversation mode: talking over a spoken answer stops it and listens to you.
    "voice_barge_in": True,
    # ---- assist mode: the small window beside your work (see desktop.py) ----
    "assist_side": "right",  # right | left
    # "risky": ask before sending, deleting, buying, installing and the like.
    # "every": ask before each click and each bit of typing.
    "assist_autonomy": "risky",
    # Windows and websites to stay out of: words in a title, program name or web
    # address, separated by commas or new lines.
    "assist_blocked": "",
    # High-risk website endings and addresses (like .example or bad.example), the same way.
    # Assist mode never opens these, follows a link to them or works in a window showing one.
    "assist_risky_sites": "",
    # One website she uses with her own sign-in, in a browser window of her own, like
    # app.example.com. She then stays out of the person's own windows on that site.
    "assist_own_site": "",
    # The VPN's network adapter, as Windows names it. The sealed browser (sealed_vm.py) has
    # internet only through it.
    "sealed_vpn": "ProtonVPN",
    # Only act on what is said after her name (or right after she answered).
    "assist_need_name": True,
    # A glow around the screen and a pointer of her own while she works other apps.
    "assist_show": True,
    # And she herself, small, beside the window she works in (needs her full-body clips).
    # The whole computer as one more folder, under the rules in computer.py. Folder and file names
    # to keep out of there, separated by commas or new lines.
    "whole_computer": False,
    "computer_keep_out": "",
    # Another computer of yours that runs the helper (helper.py), as one more folder while it is
    # connected: its home-network address and port, and what to call it. The pairing code is in its own file.
    "other_computer": False,
    "other_computer_address": "",
    "other_computer_name": "",
    # And one more, the same way.
    "other_computer_2": False,
    "other_computer_address_2": "",
    "other_computer_name_2": "",
}

VOICE_PATH_KEYS = ("voice_stt_path", "voice_stt_model", "voice_piper_path", "voice_piper_model", "voice_indonesian_model", "voice_kokoro_model", "voice_kokoro_voices", "voice_voicea_python", "voice_voicea_folder", "voice_turn_model", "voice_talkover_model")
VOICE_BOOL_KEYS = ("voice_stt_gpu", "voice_speak_replies", "voice_auto_send", "voice_barge_in", "voice_voicea_gpu", "voice_fast_stt", "voice_smart_turn", "voice_smart_talkover")
TTS_MODES = ("system", "piper", "kokoro", "voicea", "off")

SETTING_LIMITS: dict[str, tuple[int, int]] = {
    "context_size": (2048, 262144),
    "gpu_layers": (-1, 999),
    "cpu_moe_layers": (0, 200),
    "threads": (0, 256),
    "max_output_tokens": (64, 32768),
    "max_steps_per_turn": (1, 60),
    "parallel_agents": (1, 4),
    "max_bytes_read_per_turn": (64 * 1024, 64 * 1024 * 1024),
    "self_check_hour": (0, 23),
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
    from .remote import is_remote_model_url

    result["remote_model_url"] = str(result["remote_model_url"] or "").strip().rstrip("/")
    if result["remote_model_url"] and not is_remote_model_url(result["remote_model_url"]):
        raise SettingsError("The other computer's address must be http://, a home-network or Tailscale number (like 192.168.1.50 or 100.x.x.x), and a port, e.g. http://192.168.1.50:8080.")
    result["remote_model_name"] = str(result["remote_model_name"] or "").strip()
    if len(result["remote_model_name"]) > 300:
        raise SettingsError("That model name is too long.")
    result["engine_path"] = str(result["engine_path"] or "").strip()
    result["external_model"] = str(result["external_model"] or "").strip()
    if len(result["external_model"]) > 300:
        raise SettingsError("That model name is too long.")
    result["active_model_id"] = str(result["active_model_id"] or "").strip()
    result["owner_model_id"] = str(result.get("owner_model_id") or "").strip()
    if len(result["owner_model_id"]) > 300:
        raise SettingsError("That model id is too long.")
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
    if not isinstance(result["model_thinking"], bool):
        raise SettingsError("model_thinking must be true or false.")
    if not isinstance(result["auto_context"], bool):
        raise SettingsError("auto_context must be true or false.")
    if not isinstance(result["engine_autostart"], bool):
        raise SettingsError("engine_autostart must be true or false.")
    for key in ("brain_record", "self_check", "self_improve", "learn_lessons", "remote_frees_gpu", "share_preferences", "owner_model_on"):
        if not isinstance(result[key], bool):
            raise SettingsError(f"{key} must be true or false.")
    try:
        result["remote_gpu_port"] = int(result.get("remote_gpu_port") or 0)
    except (TypeError, ValueError):
        raise SettingsError("remote_gpu_port must be a port number (0 = off).") from None
    if not 0 <= result["remote_gpu_port"] <= 65535:
        raise SettingsError("remote_gpu_port must be a port number (0 = off).")
    if not isinstance(result["avatar_face"], bool):
        raise SettingsError("avatar_face must be true or false.")
    if not isinstance(result["network_scan"], bool):
        raise SettingsError("network_scan must be true or false.")
    if not isinstance(result["wireshark"], bool):
        raise SettingsError("wireshark must be true or false.")
    if not isinstance(result["web_lookup"], bool):
        raise SettingsError("web_lookup must be true or false.")
    if not isinstance(result["osap_map"], bool):
        raise SettingsError("osap_map must be true or false.")
    if not isinstance(result["photo_places"], bool):
        raise SettingsError("photo_places must be true or false.")
    runtime = str(result.get("avatar_face_runtime") or "").strip().strip('"')
    if len(runtime) > 1024 or "\x00" in runtime:
        raise SettingsError("avatar_face_runtime is not a valid path.")
    if runtime:
        folder = Path(runtime).expanduser()
        if not folder.is_absolute() or not folder.is_dir():
            raise SettingsError("The face runtime must be the full path of a folder that exists (for example C:\\AXIOM\\avatar-ditto).")
        runtime = str(folder)
    result["avatar_face_runtime"] = runtime
    try:
        moods = float(result.get("avatar_face_moods", 0.5))
    except (TypeError, ValueError):
        raise SettingsError("avatar_face_moods must be a number from 0 to 1.") from None
    if not 0 <= moods <= 1:
        raise SettingsError("avatar_face_moods must be a number from 0 to 1.")
    result["avatar_face_moods"] = moods
    if result.get("avatar_body_pose", "stand") not in ("stand", "sit"):
        raise SettingsError("avatar_body_pose must be stand or sit.")
    vault = str(result.get("memory_vault") or "").strip().strip('"')
    if len(vault) > 1024 or "\x00" in vault:
        raise SettingsError("memory_vault is not a valid path.")
    if vault:
        folder = Path(vault).expanduser()
        if not folder.is_absolute() or not folder.is_dir():
            raise SettingsError("The memory vault must be the full path of a folder that exists (your Obsidian vault).")
        if folder.resolve() == Path(folder.resolve().anchor):
            raise SettingsError("A whole drive cannot be the memory vault. Pick a folder.")
        vault = str(folder.resolve())
    result["memory_vault"] = vault
    rules = str(result.get("rules_note") or "").strip()
    if rules and (len(rules) > 120 or not rules.lower().endswith(".md") or re.search(r'[\\/:*?"<>|\x00]', rules) or rules.startswith(".")):
        raise SettingsError("The rules note is the name of a note in your vault, like 'Sam Rules.md'.")
    result["rules_note"] = rules
    meaning = str(result.get("meaning_model") or "").strip().strip('"')
    if meaning and (len(meaning) > 1024 or "\x00" in meaning or not Path(meaning).expanduser().is_absolute()):
        raise SettingsError("The meaning model must be a full folder path.")
    result["meaning_model"] = meaning
    tests = str(result.get("tests_folder") or "").strip().strip('"')
    if tests and (len(tests) > 1024 or "\x00" in tests or not Path(tests).expanduser().is_absolute()):
        raise SettingsError("The tests folder must be a full folder path.")
    result["tests_folder"] = tests
    if result.get("theme") not in {"light", "gray", "dark"}:
        result["theme"] = "light"
    name = " ".join(str(result["assistant_name"] or "").split())
    if len(name) > 40 or not re.fullmatch(r"[^\W\d_][\w .'-]*|", name):
        raise SettingsError("The assistant's name can be up to 40 letters (spaces, - and ' allowed).")
    result["assistant_name"] = name
    full = " ".join(str(result["assistant_full_name"] or "").split())
    if len(full) > 80 or "\x00" in full:
        raise SettingsError("The assistant's full name can be up to 80 characters.")
    result["assistant_full_name"] = full
    icon = str(result["app_icon"] or "").strip()
    if icon and (len(icon) > 1024 or "\x00" in icon or not icon.lower().endswith(".ico") or not Path(icon).is_absolute()):
        raise SettingsError("The app icon must be the full path to a .ico file.")
    result["app_icon"] = icon
    _validate_voice(result)
    if result["assist_side"] not in ("left", "right"):
        raise SettingsError("The assist window goes on the left or the right.")
    if result["assist_autonomy"] not in ("risky", "every"):
        raise SettingsError("Assist mode asks before risky steps or before every step.")
    for key in ("assist_need_name", "assist_show", "whole_computer", "other_computer", "other_computer_2"):
        if not isinstance(result[key], bool):
            raise SettingsError(f"{key} must be true or false.")
    result["assist_blocked"] = str(result["assist_blocked"] or "").strip()
    if len(result["assist_blocked"]) > 4000:
        raise SettingsError("The keep-out list is too long.")
    result["computer_keep_out"] = str(result["computer_keep_out"] or "").strip()
    if len(result["computer_keep_out"]) > 4000:
        raise SettingsError("The list of folders to keep out of is too long.")
    from .other_computer import is_cable_address

    for slot in ("", "_2"):
        address = result[f"other_computer_address{slot}"] = str(result[f"other_computer_address{slot}"] or "").strip()
        if address and not is_cable_address(address):
            raise SettingsError("The other computer's address must be a home-network or Tailscale number and a port, like 192.168.50.2:8095, or ssh:name:8095.")
        name = result[f"other_computer_name{slot}"] = " ".join(str(result[f"other_computer_name{slot}"] or "").split())
        if not re.fullmatch(r"[\w .'-]{0,40}", name):
            raise SettingsError("The other computer's name can be up to 40 letters and digits.")
    for what in ("address", "name"):
        if result[f"other_computer_{what}"] and result[f"other_computer_{what}"].lower() == result[f"other_computer_{what}_2"].lower():
            raise SettingsError(f"Your two other computers can't have the same {what}.")
    result["assist_risky_sites"] = str(result["assist_risky_sites"] or "").strip()
    if len(result["assist_risky_sites"]) > 4000:
        raise SettingsError("The high-risk website list is too long.")
    site = re.sub(r"^https?://", "", str(result["assist_own_site"] or "").strip().lower()).rstrip("/")
    if site and not re.fullmatch(r"(?=.{4,253}$)([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]", site):
        raise SettingsError("Give her own website as a plain address, like app.example.com.")
    result["assist_own_site"] = site
    result["sealed_vpn"] = str(result["sealed_vpn"] or "").strip()
    if len(result["sealed_vpn"]) > 200 or not result["sealed_vpn"].isprintable():
        raise SettingsError("Give the VPN adapter's name as Windows shows it.")
    return result


def _validate_voice(result: dict[str, Any]) -> None:
    import re

    for key in VOICE_PATH_KEYS:
        value = str(result[key] or "").strip()
        if len(value) > 1024 or "\x00" in value:
            raise SettingsError(f"{key} is not a valid path.")
        result[key] = value
    for key in VOICE_BOOL_KEYS:
        if not isinstance(result[key], bool):
            raise SettingsError(f"{key} must be true or false.")
    if result["voice_tts"] not in TTS_MODES:
        raise SettingsError("Spoken replies must be system, piper, kokoro, voicea or off.")
    speaker = str(result["voice_voicea_speaker"] or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_\-]{0,40}", speaker):
        raise SettingsError("The voice's speaker name can only use letters, numbers, - and _.")
    result["voice_voicea_speaker"] = speaker
    language = str(result["voice_language"] or "auto").strip().lower()
    if not re.fullmatch(r"auto|[a-z]{2,3}", language):
        raise SettingsError("Language must be 'auto' or a code like 'en' or 'ja'.")
    result["voice_language"] = language
    voice = str(result["voice_kokoro_voice"] or "af_heart").strip()
    if not re.fullmatch(r"[a-z]{2}_[a-z0-9]{1,24}", voice):
        raise SettingsError("Kokoro voice names look like 'af_heart'.")
    result["voice_kokoro_voice"] = voice
    system_voice = str(result["voice_system_voice"] or "").strip()
    if len(system_voice) > 200:
        raise SettingsError("That system voice name is too long.")
    result["voice_system_voice"] = system_voice
    try:
        speed = float(result["voice_speed"])
    except (TypeError, ValueError) as error:
        raise SettingsError("voice_speed must be a number.") from error
    if not 0.5 <= speed <= 2.0:
        raise SettingsError("voice_speed must be between 0.5 and 2.")
    result["voice_speed"] = speed
    try:
        pause = float(result["voice_conversation_pause"])
    except (TypeError, ValueError) as error:
        raise SettingsError("voice_conversation_pause must be a number of seconds.") from error
    if not 0.4 <= pause <= 4:
        raise SettingsError("The conversation pause must be between 0.4 and 4 seconds.")
    result["voice_conversation_pause"] = round(pause, 2)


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
