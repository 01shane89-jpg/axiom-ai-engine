"""Start Axiom AI Engine: the local server plus its own window."""

from __future__ import annotations

import argparse
import sys
import time
import webbrowser

from . import APP_NAME, __version__
from .config import data_home
from .server import AppServer, Services


def autostart_engine(services: Services) -> bool:
    """Start the chat model when the app opens (setting engine_autostart), but only when
    one is set up, so a fresh install doesn't open with an error."""
    settings = services.settings.load()
    if not settings.get("engine_autostart"):
        return False
    ready_to_try = settings["engine_mode"] == "external" or (settings.get("engine_path") and settings.get("active_model_id"))
    if not ready_to_try:
        return False
    try:
        services.engine.start(settings)  # returns at once; the model loads in the background
    except Exception:  # noqa: BLE001  - the app must open even if the model can't start
        return False
    return True


class WindowApi:
    """Folder and file pickers for the page, through the native window."""

    def __init__(self) -> None:
        # Private on purpose: pywebview exposes every public attribute of js_api to the
        # page and walks it, and walking the window object recurses without end.
        self._window = None

    def pick_folder(self) -> str:
        import webview

        result = self._window.create_file_dialog(webview.FOLDER_DIALOG) if self._window else None
        return str(result[0]) if result else ""

    def pick_file(self) -> str:
        import webview

        result = self._window.create_file_dialog(webview.OPEN_DIALOG, file_types=("All files (*.*)", "Models (*.gguf;*.bin;*.onnx)", "Programs (*.exe)")) if self._window else None
        return str(result[0]) if result else ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="axiom-ai-engine", description=f"{APP_NAME} {__version__}")
    parser.add_argument("--no-window", action="store_true", help="Open in your web browser instead of the app window.")
    parser.add_argument("--port", type=int, default=0, help="Local port (default: pick a free one).")
    args = parser.parse_args(argv)

    services = Services(data_home())
    server = AppServer(services, args.port)
    server.start()
    services.brain.start()  # the file brain indexes approved folders in the background
    autostart_engine(services)
    try:
        if not args.no_window:
            try:
                import webview  # pywebview: uses the Edge WebView2 already in Windows
            except ImportError:
                print("pywebview is not installed, opening in your browser instead.", file=sys.stderr)
            else:
                api = WindowApi()
                api._window = webview.create_window(APP_NAME, server.url, width=1320, height=860, min_size=(900, 600), js_api=api)
                webview.start(private_mode=True)
                return 0
        print(f"{APP_NAME} is running at {server.url} (press Ctrl+C to quit)")
        webbrowser.open(server.url)
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        return 0
    finally:
        services.jobs.stop()
        services.brain.stop()
        services.plugins.stop_all()
        services.engine.stop()
        services.stt.stop()
        services.tts.voicea.stop()
        server.stop()


if __name__ == "__main__":
    raise SystemExit(main())
