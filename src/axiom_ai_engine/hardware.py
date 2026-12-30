"""Read this computer's graphics card and memory, and suggest a model size.

Only local commands are used (nvidia-smi, PowerShell); nothing is sent anywhere.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
from typing import Any

GIB = 1024 ** 3

# Ordered best first. "file_gb" is the usual 4-bit file size.
SUGGESTIONS: list[dict[str, Any]] = [
    {"name": "Qwen3 Coder 30B A3B (Q4_K_M)", "file_gb": 18.6, "min_vram_gb": 22, "min_ram_gb": 0, "why": "Strongest local coder that fits a laptop. Fits fully on a 24 GB card."},
    {"name": "Qwen3 Coder 30B A3B (Q4_K_M), split across card and memory", "file_gb": 18.6, "min_vram_gb": 6, "min_ram_gb": 32, "cpu_moe_layers": 48, "why": "Only about 3B of its 30B parameters work on each word, so the engine keeps the busy part on the graphics card and the rest in normal memory (Settings: experts in memory = 48)."},
    {"name": "gpt-oss-20b (MXFP4)", "file_gb": 12.1, "min_vram_gb": 15, "min_ram_gb": 0, "why": "Fast and good at using tools. Fits fully on a 16 GB card."},
    {"name": "Qwen3 14B (Q4_K_M)", "file_gb": 9.0, "min_vram_gb": 11, "min_ram_gb": 0, "why": "Good all-rounder for a 12 GB card."},
    {"name": "Qwen3 8B (Q4_K_M)", "file_gb": 5.0, "min_vram_gb": 7, "min_ram_gb": 0, "why": "Quick on an 8 GB card; fine for reading and simple code."},
    {"name": "Qwen3 4B (Q4_K_M)", "file_gb": 2.5, "min_vram_gb": 0, "min_ram_gb": 8, "why": "Runs on almost anything, including without a graphics card."},
]


def _run(command: list[str], timeout: float = 10) -> str:
    kwargs: dict[str, Any] = {"capture_output": True, "text": True, "timeout": timeout}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(command, **kwargs)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout if result.returncode == 0 else ""


def _nvidia_gpus() -> list[dict[str, Any]]:
    tool = shutil.which("nvidia-smi")
    if not tool and sys.platform == "win32":
        candidate = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe")
        tool = candidate if os.path.exists(candidate) else None
    if not tool:
        return []
    output = _run([tool, "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"])
    gpus = []
    for line in output.strip().splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) >= 2:
            try:
                gpus.append({"name": parts[0], "vram_gb": round(int(parts[1]) / 1024, 1), "driver": parts[2] if len(parts) > 2 else "", "source": "nvidia-smi"})
            except ValueError:
                continue
    return gpus


def free_vram_gb() -> float:
    """Free memory on the first NVIDIA card right now (0 when unknown)."""
    tool = shutil.which("nvidia-smi")
    if not tool and sys.platform == "win32":
        candidate = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe")
        tool = candidate if os.path.exists(candidate) else None
    if not tool:
        return 0.0
    for line in _run([tool, "--query-gpu=memory.free", "--format=csv,noheader,nounits"]).strip().splitlines():
        try:
            return round(int(line.strip()) / 1024, 2)
        except ValueError:
            continue
    return 0.0


def _windows_gpus() -> list[dict[str, Any]]:
    if sys.platform != "win32":
        return []
    # The registry value holds the real size; Win32_VideoController caps at 4 GB.
    script = (
        "$k='HKLM:\\SYSTEM\\ControlSet001\\Control\\Class\\{4d36e968-e325-11ce-bfc1-08002be10318}\\0*';"
        "Get-ItemProperty -Path $k -ErrorAction SilentlyContinue | "
        "Where-Object { $_.'HardwareInformation.qwMemorySize' } | "
        "ForEach-Object { [pscustomobject]@{name=$_.DriverDesc; bytes=[int64]$_.'HardwareInformation.qwMemorySize'} } | ConvertTo-Json -Compress"
    )
    output = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=15)
    try:
        data = json.loads(output) if output.strip() else []
    except json.JSONDecodeError:
        return []
    if isinstance(data, dict):
        data = [data]
    return [{"name": str(item.get("name")), "vram_gb": round(int(item.get("bytes") or 0) / GIB, 1), "source": "registry"} for item in data if item.get("name")]


def _apple_gpu(ram_gb: float) -> list[dict[str, Any]]:
    """A Mac with an Apple chip has one memory for everything; macOS lets the graphics part use
    about two thirds of it."""
    if sys.platform != "darwin" or platform.machine() != "arm64" or not ram_gb:
        return []
    name = _run(["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"]).strip() or "Apple chip"
    return [{"name": name, "vram_gb": round(ram_gb * 2 / 3, 1), "source": "shared memory"}]


def total_ram_gb() -> float:
    if sys.platform == "win32":
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong), ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]

        status = MemoryStatus()
        status.dwLength = ctypes.sizeof(MemoryStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
            return round(status.ullTotalPhys / GIB, 1)
        return 0.0
    try:
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / GIB, 1)
    except (ValueError, OSError, AttributeError):
        return 0.0


def suggest(vram_gb: float, ram_gb: float) -> dict[str, Any]:
    for option in SUGGESTIONS:
        if vram_gb >= option["min_vram_gb"] and ram_gb >= option["min_ram_gb"]:
            return option
    return SUGGESTIONS[-1]


def detect() -> dict[str, Any]:
    ram = total_ram_gb()
    gpus = _nvidia_gpus() or _windows_gpus() or _apple_gpu(ram)
    best = max(gpus, key=lambda gpu: gpu["vram_gb"], default=None)
    vram = best["vram_gb"] if best else 0.0
    return {"gpus": gpus, "best_gpu": best, "vram_gb": vram, "ram_gb": ram, "cpu_threads": os.cpu_count() or 0, "suggestion": suggest(vram, ram)}
