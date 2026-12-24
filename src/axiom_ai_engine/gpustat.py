"""Read-only graphics-card check: load, memory and temperature, on this computer and on the
other computer whose chat model Sam uses.

Nothing here changes anything. Locally it asks nvidia-smi for four numbers. For the other
computer, that computer runs a tiny report server (``python -m axiom_ai_engine.gpustat
serve``) that answers ONE question, GET /gpu, with the same four numbers, only to a caller
that sends the model key, and only on a numbered home-network or Tailscale address. It has
no other route, takes no input and runs no command anyone else can choose.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from .remote import private_host

DEFAULT_PORT = 8090
QUERY = "name,utilization.gpu,memory.used,memory.total,temperature.gpu"
CACHE_SECONDS = 2.0


def _nvidia_smi() -> str | None:
    tool = shutil.which("nvidia-smi")
    if not tool and sys.platform == "win32":
        candidate = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe")
        tool = candidate if os.path.exists(candidate) else None
    return tool


def parse(output: str) -> list[dict[str, Any]]:
    cards = []
    for line in output.strip().splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 5:
            continue

        def number(text: str) -> int | None:
            try:
                return int(float(text))
            except ValueError:
                return None  # "[N/A]" on some laptops

        cards.append({"name": parts[0][:80], "load_percent": number(parts[1]), "memory_used_mb": number(parts[2]),
                      "memory_total_mb": number(parts[3]), "temperature_c": number(parts[4])})
    return cards


def local_gpus(run: Callable[[list[str]], str] | None = None) -> dict[str, Any]:
    tool = _nvidia_smi()
    if run is None:
        if not tool:
            return {"gpus": [], "note": "No NVIDIA graphics card tool (nvidia-smi) on this computer."}

        def run(command: list[str]) -> str:
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            return subprocess.run(command, capture_output=True, text=True, timeout=8, creationflags=flags).stdout
    try:
        cards = parse(run([tool or "nvidia-smi", f"--query-gpu={QUERY}", "--format=csv,noheader,nounits"]))
    except (OSError, subprocess.SubprocessError) as error:
        return {"gpus": [], "note": f"Could not read the graphics card ({type(error).__name__})."}
    return {"gpus": cards} if cards else {"gpus": [], "note": "nvidia-smi reported no graphics card."}


def computer_name() -> str:
    """The short name for this computer in the top bar: "ROG" on a ROG laptop, else "This computer"."""
    if sys.platform != "win32":
        return "This computer"
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS") as bios:
            model = str(winreg.QueryValueEx(bios, "SystemProductName")[0])
    except OSError:
        return "This computer"
    return "ROG" if "ROG" in model.upper().split() else "This computer"


def report_url(remote_model_url: str, port: int) -> str:
    """Where the other computer's report server is: same address as its model, its own port."""
    parts = urlsplit(remote_model_url or "")
    if not port or parts.scheme != "http" or not private_host(parts.hostname):
        return ""
    return f"http://{parts.hostname}:{int(port)}/gpu"


def remote_gpus(url: str, key: str, timeout: float = 3.0) -> dict[str, Any]:
    if not url:
        return {"gpus": [], "note": "No other computer is set up (Settings > Chat model on another computer)."}
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        with urlopen(Request(url, headers=headers), timeout=timeout) as response:
            data = json.loads(response.read(65536).decode("utf-8"))
    except HTTPError as error:
        why = "it refused the model key" if error.code == 401 else f"it answered {error.code}"
        return {"gpus": [], "note": f"The other computer's graphics report didn't answer: {why}."}
    except (URLError, OSError, ValueError):
        return {"gpus": [], "note": "The other computer's graphics report isn't reachable (it may be away, or its report isn't running)."}
    cards = data.get("gpus") if isinstance(data, dict) else None
    if not isinstance(cards, list):
        return {"gpus": [], "note": "The other computer sent an answer that isn't a graphics report."}
    # Keep only the four numbers and a name: nothing else from the other side reaches the model.
    keep = ("name", "load_percent", "memory_used_mb", "memory_total_mb", "temperature_c")
    clean = [{field: card.get(field) for field in keep if isinstance(card.get(field), (int, float, str))} for card in cards[:4] if isinstance(card, dict)]
    for card in clean:
        card["name"] = str(card.get("name", ""))[:80]
    return {"gpus": clean, "computer": str(data.get("computer") or "")[:60]}


# ---- the report server on the other computer ---------------------------------------------
class GpuReportServer:
    def __init__(self, host: str, port: int, key: Callable[[], str], read: Callable[[], dict[str, Any]] = local_gpus) -> None:
        if not private_host(host):
            raise ValueError("The graphics report only listens on a numbered home-network or Tailscale address.")
        self.key, self.read = key, read
        self._cache: tuple[float, dict[str, Any]] | None = None
        self._lock = threading.Lock()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:  # no request logging (keeps keys out of logs)
                return

            def _send(self, code: int, body: dict[str, Any]) -> None:
                data = json.dumps(body).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802
                if self.path != "/gpu":
                    return self._send(404, {"error": "not found"})
                expected = owner.key()
                given = self.headers.get("Authorization", "")
                if not expected or not hmac.compare_digest(given.encode(), f"Bearer {expected}".encode()):
                    return self._send(401, {"error": "model key needed"})
                self._send(200, owner.snapshot())

            def do_POST(self) -> None:  # noqa: N802
                self._send(405, {"error": "read only"})

            do_PUT = do_DELETE = do_PATCH = do_POST

        self.httpd = ThreadingHTTPServer((host, port), Handler)
        self.port = self.httpd.server_address[1]

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            if self._cache is None or now - self._cache[0] > CACHE_SECONDS:
                self._cache = (now, {**self.read(), "computer": platform.node()[:60]})
            return self._cache[1]

    def serve_forever(self) -> None:
        self.httpd.serve_forever()

    def start(self) -> None:
        threading.Thread(target=self.httpd.serve_forever, name="gpu-report", daemon=True).start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m axiom_ai_engine.gpustat", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="Answer GET /gpu (load, memory, temperature) for Sam on your other computer.")
    serve.add_argument("--host", required=True, help="This computer's home-network or Tailscale address, e.g. 192.168.1.50")
    serve.add_argument("--port", type=int, default=DEFAULT_PORT)
    serve.add_argument("--key-file", required=True, help="File holding the same model key the chat server uses.")
    sub.add_parser("local", help="Print this computer's numbers once.")
    args = parser.parse_args(argv)
    if args.command == "local":
        print(json.dumps(local_gpus(), indent=2))
        return 0
    key_file = Path(args.key_file)

    def key() -> str:
        try:
            return key_file.read_text(encoding="utf-8").strip()
        except OSError:
            return ""
    if not key():
        print("The key file is empty or missing.", file=sys.stderr)
        return 2
    # The address can be missing for a while (cable out at sign-in): keep trying, quietly.
    while True:
        try:
            server = GpuReportServer(args.host, args.port, key)
            break
        except OSError:
            time.sleep(10)
        except KeyboardInterrupt:
            return 0
    print(f"Graphics report on http://{args.host}:{server.port}/gpu (model key required). Ctrl+C stops it.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
