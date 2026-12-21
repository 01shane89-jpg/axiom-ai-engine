"""Start Axiom AI Engine: the local server plus its own window."""

from __future__ import annotations

import argparse
import sys
import time
import webbrowser

from . import APP_NAME, __version__
from .config import data_home
from .server import AppServer, Services


class WindowApi:
    """Folder and file pickers for the page, through the native window."""

    def __init__(self) -> None:
        self.window = None

    def pick_folder(self) -> str:
        import webview

        result = self.window.create_file_dialog(webview.FOLDER_DIALOG) if self.window else None
        return str(result[0]) if result else ""

    def pick_file(self) -> str:
        import webview

        result = self.window.create_file_dialog(webview.OPEN_DIALOG, file_types=("All files (*.*)", "Models (*.gguf;*.bin;*.onnx)", "Programs (*.exe)")) if self.window else None
        return str(result[0]) if result else ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="axiom-ai-engine", description=f"{APP_NAME} {__version__}")
    parser.add_argument("--no-window", action="store_true", help="Open in your web browser instead of the app window.")
    parser.add_argument("--port", type=int, default=0, help="Local port (default: pick a free one).")
    args = parser.parse_args(argv)

    services = Services(data_home())
    server = AppServer(services, args.port)
    server.start()
    try:
        if not args.no_window:
            try:
                import webview  # pywebview: uses the Edge WebView2 already in Windows
            except ImportError:
                print("pywebview is not installed, opening in your browser instead.", file=sys.stderr)
            else:
                api = WindowApi()
                api.window = webview.create_window(APP_NAME, server.url, width=1320, height=860, min_size=(900, 600), js_api=api)
                webview.start(private_mode=True)
                return 0
        print(f"{APP_NAME} is running at {server.url} (press Ctrl+C to quit)")
        webbrowser.open(server.url)
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        return 0
    finally:
        services.engine.stop()
        services.stt.stop()
        server.stop()


if __name__ == "__main__":
    raise SystemExit(main())
