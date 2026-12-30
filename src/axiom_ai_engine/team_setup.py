"""Set the app up on a teammate's own computer, with a chat model that runs there.

Run by the installers in ``team/`` (one line on Windows or a Mac), after they put Python and the
app in place. It downloads what the app needs from the projects that publish it, checks every file,
fills in the settings, and then has the assistant answer once to prove that it works:

- the engine (llama.cpp) and, on Windows, speech recognition (whisper.cpp), from their GitHub
  releases, checked against the SHA-256 GitHub publishes for each file;
- the chat model, the speech model and the Kokoro voice, from Hugging Face, checked against the
  SHA-256 written below.

Nothing of the owner's is in here or copied from anywhere: no vault, chats, playbooks, sign-ins or
keys. Everything that reaches further (the whole computer, network scans, recordings, other
computers, phones) stays off, as in any fresh install. A computer where the app was set up by hand
is left alone.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import sys
import tarfile
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .config import SettingsStore, data_home
from .fileio import atomic_write_json, sha256_file
from .hardware import detect
from .models import ModelLibrary

MARKER = "team-setup.json"
GB = 1000 ** 3
SPARE_BYTES = 3 * GB  # left free on the disk after everything is downloaded
MIN_RAM_GB = 6.5  # a "7 GB" or "8 GB" computer reports a little less than its label


class SetupError(RuntimeError):
    """Something the person can act on; shown as is."""


@dataclass(frozen=True)
class Download:
    url: str
    name: str
    bytes: int
    sha256: str


@dataclass(frozen=True)
class Release:
    """A program published as a GitHub release: a fixed version, and the file for each system."""

    repo: str
    tag: str
    program: str
    files: dict[str, str]  # system -> pattern of the file name


def _hf(repo: str, revision: str, name: str, size: int, digest: str) -> Download:
    return Download(f"https://huggingface.co/{repo}/resolve/{revision}/{name}", name, size, digest)


# Both models: Qwen3.5 by Alibaba, Apache-2.0, 4-bit files by LM Studio's community page.
MODEL_9B = _hf("lmstudio-community/Qwen3.5-9B-GGUF", "1379f25c6b505a3fc737bd7818cb09389cf807c1", "Qwen3.5-9B-Q4_K_M.gguf", 5627044256, "cd76ec205963b3b33350093e6904d9de16c4e666fd104e1f632d25c7f15f2a13")
MODEL_4B = _hf("lmstudio-community/Qwen3.5-4B-GGUF", "f9f88ac3e234be915e23811a6d28ea287bdb927e", "Qwen3.5-4B-Q4_K_M.gguf", 2707513696, "25082a7dd3776cc3c741c6347d3bd04523f05796607b3fbc32fa3a25dfa1418c")
# Kokoro voice (model Apache-2.0) and Whisper small.en (MIT).
KOKORO_MODEL = _hf("fastrtc/kokoro-onnx", "8d07950c9b6c87ce6809e9bba7bd494336217c2a", "kokoro-v1.0.onnx", 325532387, "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5")
KOKORO_VOICES = _hf("fastrtc/kokoro-onnx", "8d07950c9b6c87ce6809e9bba7bd494336217c2a", "voices-v1.0.bin", 28214398, "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d")
WHISPER_MODEL = _hf("ggerganov/whisper.cpp", "5359861c739e955e79d9a303bcbc70fb988958b1", "ggml-small.en-q8_0.bin", 264477561, "67a179f608ea6114bd3fdb9060e762b588a3fb3bd00c4387971be4d177958067")

# llama.cpp (MIT). Vulkan on Windows: one file for NVIDIA, AMD and Intel cards, and it falls back to
# the processor. The Mac file uses the Mac's own graphics.
ENGINE = Release("ggml-org/llama.cpp", "b12909", "llama-server", {"windows": r"-bin-win-vulkan-x64\.zip$", "mac": r"-bin-macos-arm64\.(zip|tar\.gz)$"})
# whisper.cpp (MIT) puts its programs under build tags (b5454 is v1.9.5), and has none ready-made for the Mac.
HEARING = Release("ggml-org/whisper.cpp", "b5454", "whisper-server", {"windows": r"^whisper-([bv][\d.]+-)?bin-(win-)?(cpu-)?x64\.zip$"})


def this_system() -> str:
    machine = platform.machine().lower()
    if sys.platform == "win32" and machine in ("amd64", "x86_64"):
        return "windows"
    if sys.platform == "darwin" and machine == "arm64":
        return "mac"
    raise SetupError("This works on a 64-bit Windows computer (Intel or AMD) and on a Mac with an Apple chip (M1 or newer). This computer is neither.")


def pick_model(hardware: dict[str, Any]) -> Download:
    """The 9B model where it fits in graphics memory (on a Mac: in the part of its memory that the
    graphics may use), otherwise the 4B one."""
    if hardware["ram_gb"] < MIN_RAM_GB:
        raise SetupError(f"This computer has {hardware['ram_gb']} GB of memory. At least 8 GB is needed to run a chat model.")
    return MODEL_9B if hardware["vram_gb"] >= 7 else MODEL_4B


# ---- downloads ----------------------------------------------------------------------------


def _open(url: str, headers: dict[str, str] | None = None, timeout: float = 60) -> Any:
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "axiom-ai-engine-setup", **(headers or {})}), timeout=timeout)  # noqa: S310 - https addresses written in this file or given by GitHub


def fetch(item: Download, folder: Path, *, say: Callable[[str], None] = print, attempts: int = 5, wait: float = 3) -> Path:
    """Download one file and check it. A file already there and right is kept; a broken-off
    download goes on where it stopped."""
    folder.mkdir(parents=True, exist_ok=True)
    target, part = folder / item.name, folder / f"{item.name}.part"
    if target.is_file() and target.stat().st_size == item.bytes and sha256_file(target) == item.sha256:
        say(f"  {item.name}: already here")
        return target
    trouble: Exception | None = None
    for attempt in range(attempts):
        if attempt:
            say(f"  The connection broke off ({trouble}). Trying again...")
            time.sleep(wait * attempt)
        have = part.stat().st_size if part.is_file() else 0
        if have > item.bytes:
            part.unlink()
            have = 0
        try:
            if have < item.bytes:
                _download(item, part, have, say)
        except (OSError, urllib.error.URLError) as error:  # URLError covers HTTP errors too
            trouble = error
            continue
        if part.stat().st_size < item.bytes:
            trouble = OSError("the file is not complete yet")
            continue
        if part.stat().st_size == item.bytes and sha256_file(part) == item.sha256:
            os.replace(part, target)
            return target
        part.unlink()
        raise SetupError(f"{item.name} did not match its published fingerprint, so it was thrown away. Run the setup again; if this keeps happening, tell the person who gave you this.")
    raise SetupError(f"Could not download {item.name} ({trouble}). Check the internet connection and run the setup again. It goes on where it stopped.")


def _download(item: Download, part: Path, have: int, say: Callable[[str], None]) -> None:
    size = f"{item.bytes / GB:.1f} GB" if item.bytes >= GB else f"{max(1, item.bytes // 1000 ** 2)} MB"
    with _open(item.url, {"Range": f"bytes={have}-"} if have else None) as response:
        if have and response.status != 206:
            have = 0  # the server sends the whole file again
        shown = -1
        with part.open("ab" if have else "wb") as stream:
            while block := response.read(1024 * 1024):
                stream.write(block)
                have += len(block)
                if have > item.bytes:
                    return  # more than was published: the check refuses it
                step = have * 10 // item.bytes
                if step != shown:
                    shown = step
                    say(f"  {item.name}: {step * 10}% of {size}")


def release_file(release: Release, system: str) -> Download:
    """The file of a GitHub release for this system, with the SHA-256 GitHub publishes for it."""
    url = f"https://api.github.com/repos/{release.repo}/releases/tags/{release.tag}"
    token = os.environ.get("GITHUB_TOKEN", "")  # only for automatic tests, which share an address
    try:
        with _open(url, {"Accept": "application/vnd.github+json", **({"Authorization": f"Bearer {token}"} if token else {})}) as response:
            assets = json.load(response).get("assets") or []
    except (OSError, ValueError) as error:
        raise SetupError(f"GitHub didn't answer for {release.repo} ({error}). Wait a few minutes and run the setup again.") from error
    return choose_asset(assets, release, system)


def choose_asset(assets: list[dict[str, Any]], release: Release, system: str) -> Download:
    found = [asset for asset in assets if re.search(release.files[system], str(asset.get("name")))]
    if len(found) != 1:
        raise SetupError(f"{release.repo} {release.tag} has no single file for this computer. It offers: {', '.join(str(asset.get('name')) for asset in assets) or 'nothing'}.")
    kind, _, digest = str(found[0].get("digest") or "").partition(":")
    if kind != "sha256" or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise SetupError(f"{found[0]['name']} has no published fingerprint, so it can't be checked.")
    return Download(str(found[0]["browser_download_url"]), str(found[0]["name"]), int(found[0]["size"]), digest)


def unpack(archive: Path, folder: Path) -> None:
    """Unpack into a new folder that then takes the old one's place, so nothing old is left between."""
    fresh = folder.with_name(folder.name + ".new")
    shutil.rmtree(fresh, ignore_errors=True)
    fresh.mkdir(parents=True)
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(fresh)  # zipfile itself keeps every name inside the folder
            if os.name != "nt":
                for info in bundle.infolist():
                    mode = info.external_attr >> 16 & 0o777
                    if mode and not info.is_dir():
                        (fresh / info.filename).chmod(mode)
    else:
        with tarfile.open(archive) as bundle:
            bundle.extractall(fresh, filter="data")
    if folder.exists():
        try:
            shutil.rmtree(folder)
        except OSError as error:
            raise SetupError("The assistant is still open. Close it and run the setup again.") from error
    fresh.rename(folder)


def install_program(release: Release, system: str, parts: Path, *, say: Callable[[str], None] = print) -> Path:
    folder = parts / f"{release.program}-{release.tag}"
    program = f"{release.program}.exe" if system == "windows" else release.program
    if not (folder.is_dir() and any(folder.rglob(program))):
        archive = fetch(release_file(release, system), parts, say=say)
        unpack(archive, folder)
        archive.unlink()
    found = sorted(folder.rglob(program))
    if not found:
        raise SetupError(f"{release.program} is missing from {release.repo} {release.tag}.")
    for old in parts.glob(f"{release.program}-*"):  # an earlier version
        if old != folder and old.is_dir():
            shutil.rmtree(old, ignore_errors=True)
    return found[0]


# ---- settings -----------------------------------------------------------------------------


def check_not_set_up_by_hand(home: Path) -> bool:
    """True when an earlier run of this setup was here (so this is an update)."""
    if (home / MARKER).is_file():
        return True
    if (home / "settings.json").exists() or (home / "models.json").exists():
        raise SetupError(f"The assistant is already set up on this computer, and not by this setup (its settings are in {home}). Nothing was changed.")
    return False


def write_settings(home: Path, paths: dict[str, Path], *, update: bool, context_size: int = 16384) -> dict[str, Any]:
    """First time: everything below. An update only renews what this setup itself put there and the
    person hasn't pointed somewhere else since."""
    store, library = SettingsStore(home), ModelLibrary(home)
    marker = home / MARKER
    try:
        before = json.loads(marker.read_text(encoding="utf-8")).get("set") or {} if update else {}
    except (OSError, ValueError, AttributeError):
        before = {}
    model_path = paths["model"].resolve()
    entry = next((item for item in library.list() if Path(item.path) == model_path and item.status == "ready"), None) or library.add(str(model_path), background=False)
    values: dict[str, Any] = {"engine_path": str(paths["engine"]), "active_model_id": entry.id, "voice_kokoro_model": str(paths["kokoro_model"]), "voice_kokoro_voices": str(paths["kokoro_voices"])}
    if "hearing" in paths:
        values |= {"voice_stt_path": str(paths["hearing"]), "voice_stt_model": str(paths["hearing_model"])}
    if update:
        now = store.load()
        changes = {key: value for key, value in values.items() if not now.get(key) or now[key] == before.get(key)}
    else:
        changes = {**values, "context_size": context_size, "voice_tts": "kokoro", "voice_kokoro_voice": "af_sky", "voice_language": "en"}
    settings = store.update(changes)
    atomic_write_json(marker, {"set": {**before, **{key: values[key] for key in values if key in changes}}})
    return settings


# ---- proof --------------------------------------------------------------------------------


def try_out(home: Path, *, say: Callable[[str], None] = print) -> None:
    """Start the model with the saved settings and have it answer; then speak, and hear that back."""
    from .engine import EngineManager
    from .llm import ChatClient, LLMError
    from .voice import SpeechToText, TextToSpeech, VoiceError

    settings = SettingsStore(home).load()
    engine = EngineManager(home, ModelLibrary(home))
    say("Starting the chat model (this can take a minute)...")
    try:
        status = engine.start(settings, wait=True)
        if status["state"] != "ready":
            raise SetupError(f"The chat model did not start: {status['error']} The details are in {home / 'engine.log'}.")
        started = time.monotonic()
        try:
            answer = ChatClient(engine.base_url, max_tokens=60, temperature=0).chat([{"role": "user", "content": "What is the capital of Japan? Answer in one short sentence."}])
        except LLMError as error:
            raise SetupError(f"The chat model did not answer: {error}") from error
        text = str(answer.get("content") or "").strip()
        if "tokyo" not in text.lower():
            raise SetupError(f"The chat model gave an answer that makes no sense: {text[:200]!r}")
        say(f"  Asked for the capital of Japan. Answer after {time.monotonic() - started:.1f} seconds: {text}")
    finally:
        engine.stop()
    ears = SpeechToText(home)
    try:
        sound = TextToSpeech(home).synthesize("The quick brown fox jumps over the lazy dog.", settings)
        say("  The voice works.")
        if settings["voice_stt_path"]:
            heard = str(ears.transcribe(sound, settings).get("text") or "")
            if "fox" not in heard.lower():
                raise VoiceError(f"it heard {heard[:100]!r}")
            say("  Hearing works.")
    except VoiceError as error:
        # Typing still works, so this is told and not fatal here; the automatic test is strict.
        say(f"  WARNING: chat works, but speech does not yet: {error}")
        if os.environ.get("AXIOM_SETUP_STRICT"):
            raise SetupError("Speech failed.") from error
    finally:
        ears.stop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Set the assistant up on this computer, with a chat model that runs here.")
    parser.add_argument("--parts", type=Path, required=True, help="Folder for the engine and the models.")
    args = parser.parse_args(argv)
    try:
        system, home = this_system(), data_home()
        update = check_not_set_up_by_hand(home)
        hardware = detect()
        model = pick_model(hardware)
        card = hardware["best_gpu"]
        print(f"This computer: {hardware['ram_gb']} GB of memory, {card['name'] + ' graphics' if card else 'no separate graphics card'}.")
        print(f"Chat model for it: {model.name}.")
        if not card:
            print("Without a graphics card the answers come slowly.")
        parts: Path = args.parts.resolve()
        parts.mkdir(parents=True, exist_ok=True)
        wanted = [model, KOKORO_MODEL, KOKORO_VOICES] + ([WHISPER_MODEL] if system in HEARING.files else [])
        needed = sum(item.bytes for item in wanted if not (parts / item.name).is_file()) + SPARE_BYTES
        free = shutil.disk_usage(parts).free
        if free < needed:
            raise SetupError(f"Not enough room on the disk: {needed / GB:.0f} GB is needed and {free / GB:.0f} GB is free.")
        print("Downloading. If it breaks off, run the setup again and it goes on where it stopped.")
        paths = {"engine": install_program(ENGINE, system, parts)}  # the small ones first: trouble shows early
        if system in HEARING.files:
            paths["hearing"] = install_program(HEARING, system, parts)
        paths |= {"model": fetch(model, parts), "kokoro_model": fetch(KOKORO_MODEL, parts), "kokoro_voices": fetch(KOKORO_VOICES, parts)}
        if system in HEARING.files:
            paths["hearing_model"] = fetch(WHISPER_MODEL, parts)
        write_settings(home, paths, update=update, context_size=32768 if model is MODEL_9B else 16384)
        try_out(home)
    except SetupError as error:
        print(f"\nSetup stopped: {error}", file=sys.stderr)
        return 1
    print("Everything is in place.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
