"""Start and stop the local model server (llama.cpp's llama-server).

The app never downloads anything. The person points it at llama-server.exe (from the
official llama.cpp releases) and at a GGUF model in the library. The server only
listens on 127.0.0.1, on a free port picked at start.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from .models import ModelError, ModelLibrary

START_TIMEOUT_SECONDS = 600


class EngineError(RuntimeError):
    pass


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _get(url: str, timeout: float = 3, headers: dict[str, str] | None = None) -> tuple[int, Any]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(urllib.request.Request(url, headers=headers or {}), timeout=timeout) as response:
            body = response.read().decode("utf-8", errors="replace")
            try:
                return response.status, json.loads(body)
            except json.JSONDecodeError:
                return response.status, body
    except urllib.error.HTTPError as error:
        return error.code, None
    except (urllib.error.URLError, OSError, TimeoutError):
        return 0, None


def external_model_ids(payload: Any) -> list[str]:
    """Model ids from an OpenAI-style /v1/models answer, skipping embedding models."""

    items = payload.get("data") if isinstance(payload, dict) else None
    names = []
    for item in items or []:
        if isinstance(item, dict) and item.get("id"):
            name = str(item["id"])
            if "embed" not in name.lower():
                names.append(name)
    return names


def list_external_models(url: str, key: str = "") -> list[str]:
    code, payload = _get(f"{url}/v1/models", **({"headers": {"Authorization": f"Bearer {key}"}} if key else {}))
    if code != 200:
        raise EngineError("No model server answered at that address. Start it (for example in LM Studio) and try again.")
    return external_model_ids(payload)


_FIT_SUPPORT: dict[str, bool] = {}


def supports_fit(engine_path: str) -> bool:
    """True when this llama-server can size the GPU/CPU split itself (--fit)."""
    if engine_path not in _FIT_SUPPORT:
        kwargs: dict[str, Any] = {"capture_output": True, "text": True, "timeout": 20}
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            result = subprocess.run([engine_path, "--help"], **kwargs)
            _FIT_SUPPORT[engine_path] = "--fit" in (result.stdout + result.stderr)
        except (OSError, subprocess.SubprocessError):
            _FIT_SUPPORT[engine_path] = False
    return _FIT_SUPPORT[engine_path]


def estimate_gpu_layers(model_bytes: int, block_count: int, free_vram_gb: float, reserve_gb: float = 2.5) -> int:
    """Fallback split for older llama.cpp builds: how many layers fit in free graphics memory.

    reserve_gb covers the context cache and working buffers. Returns 999 (all) when the
    whole model fits, 0 when no card memory is known.
    """
    if free_vram_gb <= 0 or block_count <= 0:
        return 0
    budget = (free_vram_gb - reserve_gb) * 1024**3
    if model_bytes <= budget:
        return 999
    per_layer = model_bytes / (block_count + 2)
    return max(0, int(budget // per_layer))


def build_args(engine_path: str, model_path: str, port: int, settings: dict[str, Any], *, auto_layers: int | None = None) -> list[str]:
    """auto_layers: when gpu_layers is -1, None means llama.cpp fits the split itself (--fit on);
    a number is the engine's own estimate for builds without --fit."""
    slots = int(settings.get("parallel_agents", 1))
    layers = int(settings["gpu_layers"])
    args = [
        engine_path,
        "--model", model_path,
        "--host", "127.0.0.1",
        "--port", str(port),
        # llama-server shares the context between slots, so give each slot the full size.
        "--ctx-size", str(int(settings["context_size"]) * slots),
        "--parallel", str(slots),
        "--jinja",
        "--alias", "local",
    ]
    if layers >= 0:
        args += ["--n-gpu-layers", str(layers)]
    elif auto_layers is None:
        args += ["--fit", "on"]
    else:
        args += ["--n-gpu-layers", str(auto_layers)]
    if int(settings.get("cpu_moe_layers") or 0) > 0:
        args += ["--n-cpu-moe", str(int(settings["cpu_moe_layers"]))]
    if int(settings.get("threads") or 0) > 0:
        args += ["--threads", str(int(settings["threads"]))]
    eyes = vision_file(model_path) if settings.get("photo_places") else None
    if eyes:
        # Kept off the graphics card: the chat model already fills an 8 GB one.
        args += ["--mmproj", str(eyes), "--no-mmproj-offload"]
    return args


def vision_file(model_path: str) -> Path | None:
    """The file that lets this model take in pictures: LM Studio and Unsloth put it in the same folder."""
    try:
        found = sorted(path for path in Path(model_path).parent.glob("*.gguf") if "mmproj" in path.name.lower())
    except OSError:
        return None
    name = Path(model_path).stem.lower()
    # A folder with several models: only the one that carries this model's name.
    named = [path for path in found if name.rsplit("-", 1)[0] in path.name.lower()]
    models = [path for path in Path(model_path).parent.glob("*.gguf") if "mmproj" not in path.name.lower()]
    return named[0] if named else found[0] if found and len(models) == 1 else None


class EngineManager:
    def __init__(self, home: Path, library: ModelLibrary) -> None:
        self.home = home
        self.library = library
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self._log = None
        self.state = "stopped"  # stopped | starting | ready | failed
        self.error = ""
        self.port = 0
        self.model_name = ""
        self.mode = "managed"
        self.external_url = ""
        self._last_settings: dict[str, Any] | None = None
        # The model key, for a server that asks for one (never stored here).
        self.key: Callable[[], str] = lambda: ""
        self.paused_for_job = False
        self.sees_pictures = False  # started with its vision file

    @property
    def base_url(self) -> str:
        if self.mode == "external":
            return self.external_url
        return f"http://127.0.0.1:{self.port}"

    def status(self) -> dict[str, Any]:
        if self.mode == "managed" and self.state == "ready" and self._process is not None and self._process.poll() is not None:
            self.state, self.error = "failed", f"The engine stopped unexpectedly (code {self._process.returncode}). See engine.log."
        return {"state": self.state, "error": self.error, "mode": self.mode, "model": self.model_name, "url": self.base_url if self.state == "ready" else ""}

    def yield_gpu(self) -> bool:
        """Unload the chat model so a job can use the graphics card. True if it was loaded."""

        if self.mode != "managed" or self.state not in ("starting", "ready"):
            return False
        self.stop()
        self.paused_for_job = True
        self.state = "paused"
        return True

    def resume_after_gpu(self) -> None:
        if not self.paused_for_job:
            return
        self.paused_for_job = False
        self.state = "stopped"
        if self._last_settings is not None:
            self.start(self._last_settings)

    def start(self, settings: dict[str, Any], *, wait: bool = False) -> dict[str, Any]:
        with self._lock:
            if self.state in ("starting", "ready"):
                return self.status()
            if self.state == "paused":
                self.error = "The graphics card is busy with a job. Chat comes back when it finishes."
                return self.status()
            self._last_settings = dict(settings)
            self.mode = settings["engine_mode"]
            self.error = ""
            if self.mode == "external":
                self.external_url = settings["external_url"]
                key = self.key()
                code, payload = _get(f"{self.external_url}/v1/models", **({"headers": {"Authorization": f"Bearer {key}"}} if key else {}))
                if code == 401:
                    self.state, self.error = "failed", "The model server refused the model key. Check it in Settings."
                    return self.status()
                if code != 200:
                    self.state, self.error = "failed", "No model server answered at that address. Start it (for example in LM Studio) and try again."
                    return self.status()
                names = external_model_ids(payload)
                wanted = settings.get("external_model") or ""
                if wanted and wanted not in names:
                    self.state, self.error = "failed", f"The server has no model called {wanted!r}. It has: {', '.join(names) or 'none'}."
                    return self.status()
                self.model_name = wanted or (names[0] if names else "local")
                self.state = "ready"
                return self.status()
            engine = Path(settings["engine_path"])
            if not settings["engine_path"] or not engine.is_file():
                self.state, self.error = "failed", "Set the path to llama-server.exe in Settings first."
                return self.status()
            if engine.stem.lower() != "llama-server":
                self.state, self.error = "failed", "The engine path must point to llama-server (from llama.cpp)."
                return self.status()
            try:
                model = self.library.verify_for_load(settings["active_model_id"])
            except ModelError as error:
                self.state, self.error = "failed", str(error) if settings["active_model_id"] else "Pick a model in Settings first."
                return self.status()
            self.port = free_port()
            self.model_name = model.name
            auto_layers = None
            if int(settings["gpu_layers"]) < 0 and not supports_fit(str(engine)):
                from .hardware import free_vram_gb
                from .models import gguf_block_count
                auto_layers = estimate_gpu_layers(model.bytes, gguf_block_count(Path(model.path)), free_vram_gb())
            args = build_args(str(engine), model.path, self.port, settings, auto_layers=auto_layers)
            self.sees_pictures = "--mmproj" in args
            self._log = (self.home / "engine.log").open("ab")
            kwargs: dict[str, Any] = {"stdout": self._log, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL, "cwd": str(engine.parent)}
            if sys.platform == "win32":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                self._process = subprocess.Popen(args, **kwargs)
            except OSError as error:
                self.state, self.error = "failed", f"Could not start the engine: {error}"
                return self.status()
            self.state = "starting"
        watcher = threading.Thread(target=self._wait_ready, daemon=True)
        watcher.start()
        if wait:
            watcher.join()
        return self.status()

    def _wait_ready(self) -> None:
        deadline = time.monotonic() + START_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            process = self._process
            if process is None or self.state != "starting":
                return
            if process.poll() is not None:
                self.state, self.error = "failed", f"The engine closed while loading (code {process.returncode}). The model may be too big for this computer; see engine.log."
                return
            code, _ = _get(f"http://127.0.0.1:{self.port}/health", timeout=2)
            if code == 200:
                self.state = "ready"
                return
            time.sleep(0.5)
        self.state, self.error = "failed", "The engine took too long to load the model."
        self.stop()
        self.state = "failed"

    def stop(self) -> dict[str, Any]:
        with self._lock:
            process, self._process = self._process, None
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
            if self._log is not None:
                self._log.close()
                self._log = None
            self.state, self.error = "stopped", ""
            self.paused_for_job = False
            return self.status()
