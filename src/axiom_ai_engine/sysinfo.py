"""Read-only look at this computer: what is running, what uses memory, processor and disk,
which services are on, and which program holds which network port.

Nothing here changes anything. On Windows it runs ONE fixed PowerShell script (no input from
the model or a person goes into it) and filters the answer in Python. It never returns command
lines (they can hold passwords or keys), window titles (assist mode asks before looking into
a window), user names, or addresses: only names, numbers and ports.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from typing import Any, Callable

VIEWS = ("overview", "processes", "services", "ports")
MAX_PROCESSES = 25
MAX_SERVICES = 60
MAX_PORTS = 60
CACHE_SECONDS = 3.0

# Fixed script. It reads only; every value is a name, a number or a port.
SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
$os = Get-CimInstance Win32_OperatingSystem
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
$cs = Get-CimInstance Win32_ComputerSystem
$disks = Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | ForEach-Object { @{ drive = $_.DeviceID; size = [int64]$_.Size; free = [int64]$_.FreeSpace } }
$procs = Get-Process | ForEach-Object { @{ pid = $_.Id; name = $_.ProcessName; mem = [int64]$_.WorkingSet64; cpu = [double]$_.CPU } }
$svcs = Get-Service | ForEach-Object { @{ name = $_.Name; display = $_.DisplayName; status = [string]$_.Status; start = [string]$_.StartType } }
$ports = Get-NetTCPConnection -State Listen | ForEach-Object { @{ address = $_.LocalAddress; port = $_.LocalPort; pid = $_.OwningProcess } }
@{
  os = @{ name = $os.Caption; version = $os.Version; boot = $os.LastBootUpTime.ToUniversalTime().ToString('o');
          mem_total_kb = [int64]$os.TotalVisibleMemorySize; mem_free_kb = [int64]$os.FreePhysicalMemory }
  cpu = @{ name = $cpu.Name; load = $cpu.LoadPercentage; threads = $cpu.NumberOfLogicalProcessors }
  model = $cs.Model; maker = $cs.Manufacturer
  disks = @($disks); processes = @($procs); services = @($svcs); ports = @($ports)
} | ConvertTo-Json -Depth 4 -Compress
"""


def _run_powershell() -> str:
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", SCRIPT],
                          capture_output=True, text=True, timeout=30, **kwargs)
    return done.stdout


def _app(name: str) -> str:
    """Program file name as assist mode names windows: lower case, with .exe."""
    name = str(name or "").strip().lower()
    return name if name.endswith(".exe") or not name else name + ".exe"


def _gb(value: Any) -> float:
    try:
        return round(int(value) / 1024**3, 1)
    except (TypeError, ValueError):
        return 0.0


class SystemInfo:
    """Snapshot of this computer, cached for a few seconds. ``runner`` returns the script's JSON."""

    def __init__(self, runner: Callable[[], str] | None = None) -> None:
        self.runner = runner or (_run_powershell if sys.platform == "win32" else None)
        self._cache: tuple[float, dict[str, Any]] | None = None

    def snapshot(self) -> dict[str, Any] | None:
        if self.runner is None:
            return None
        if self._cache and time.monotonic() - self._cache[0] < CACHE_SECONDS:
            return self._cache[1]
        data = json.loads(self.runner() or "{}")
        self._cache = (time.monotonic(), data)
        return data

    def report(self, view: str = "overview", name: str = "") -> dict[str, Any]:
        if view not in VIEWS:
            view = "overview"
        try:
            data = self.snapshot()
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            return {"error": f"Could not read this computer's state: {type(error).__name__}."}
        if data is None:
            return {"error": "Checking this computer works on Windows only."}
        query = str(name or "").strip().lower()
        processes = [p for p in data.get("processes") or [] if isinstance(p, dict)]
        by_pid = {p.get("pid"): _app(p.get("name")) for p in processes}

        if view == "overview":
            os_info = data.get("os") or {}
            total, free = int(os_info.get("mem_total_kb") or 0), int(os_info.get("mem_free_kb") or 0)
            top = sorted(processes, key=lambda p: -int(p.get("mem") or 0))[:8]
            return {
                "computer": " ".join(str(data.get(k) or "") for k in ("maker", "model")).strip(),
                "windows": f"{os_info.get('name', '')} {os_info.get('version', '')}".strip(),
                "running_since": os_info.get("boot"),
                "processor": {"name": (data.get("cpu") or {}).get("name"), "load_percent": (data.get("cpu") or {}).get("load"),
                              "threads": (data.get("cpu") or {}).get("threads")},
                "memory_gb": {"total": round(total / 1024**2, 1), "used": round((total - free) / 1024**2, 1)},
                "disks": [{"drive": d.get("drive"), "size_gb": _gb(d.get("size")), "free_gb": _gb(d.get("free"))} for d in data.get("disks") or []],
                "process_count": len(processes),
                "services_running": sum(1 for s in data.get("services") or [] if s.get("status") == "Running"),
                "biggest_memory_users": [{"app": _app(p.get("name")), "pid": p.get("pid"), "memory_mb": int(p.get("mem") or 0) // 1024**2} for p in top],
            }

        if view == "processes":
            # several copies of one program (browsers) are added up, so one line per program
            groups: dict[str, dict[str, Any]] = {}
            for p in processes:
                app = _app(p.get("name"))
                if query and query not in app and str(p.get("pid")) != query:
                    continue
                group = groups.setdefault(app, {"app": app, "pids": [], "memory_mb": 0, "cpu_seconds": 0.0})
                group["pids"].append(p.get("pid"))
                group["memory_mb"] += int(p.get("mem") or 0) // 1024**2
                group["cpu_seconds"] += float(p.get("cpu") or 0)
            rows = sorted(groups.values(), key=lambda g: -g["memory_mb"])
            for row in rows:
                row["cpu_seconds"] = round(row["cpu_seconds"], 1)
                row["copies"] = len(row["pids"])
                row["pids"] = row["pids"][:10]
            return {"programs": rows[:MAX_PROCESSES], "programs_found": len(rows), "filter": query or None,
                    "note": "memory_mb = memory in use now; cpu_seconds = processor time since each copy started."}

        if view == "services":
            services = [s for s in data.get("services") or [] if isinstance(s, dict)]
            if query:
                services = [s for s in services if query in str(s.get("name", "")).lower() or query in str(s.get("display", "")).lower()]
            else:
                services = [s for s in services if s.get("status") == "Running"]
            rows = [{"name": s.get("name"), "display_name": s.get("display"), "status": s.get("status"), "starts": s.get("start")} for s in services]
            return {"services": rows[:MAX_SERVICES], "services_found": len(rows), "filter": query or None,
                    "note": None if query else "Running services only; give a name to look for a stopped one."}

        # one row per port and program; addresses are summed up, never listed (a port bound on
        # every network shows each local address, which says more about the setup than needed)
        merged: dict[tuple[Any, Any], dict[str, Any]] = {}
        for port in data.get("ports") or []:
            if not isinstance(port, dict):
                continue
            app = by_pid.get(port.get("pid"), "unknown")
            if query and query not in app and query != str(port.get("port")):
                continue
            row = merged.setdefault((port.get("port"), port.get("pid")), {"port": port.get("port"), "app": app, "pid": port.get("pid"), "local_only": True})
            if str(port.get("address") or "") not in ("127.0.0.1", "::1"):
                row["local_only"] = False
        rows = sorted(merged.values(), key=lambda r: int(r["port"] or 0))
        for row in rows:
            row["reach"] = "this computer only" if row.pop("local_only") else "other computers can reach it (if the firewall allows)"
        return {"listening_ports": rows[:MAX_PORTS], "ports_found": len(rows), "filter": query or None}
