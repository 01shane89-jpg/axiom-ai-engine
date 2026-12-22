"""Start Axiom AI Engine: the local server plus its own window."""

from __future__ import annotations

import argparse
import re
import sys
import time
import webbrowser

from pathlib import Path
from urllib.parse import urlsplit

from . import APP_NAME, __version__
from .config import data_home
from .server import AppServer, Services

CHAT_ID = re.compile(r"^c[0-9a-f]{12}$")

APP_USER_MODEL_ID = "AxiomIntelligenceSystems.AxiomAIEngine"


def window_title(settings: dict) -> str:
    name = str(settings.get("assistant_name") or "").strip()
    return f"{name} - {APP_NAME}" if name else APP_NAME


def use_own_taskbar_identity() -> None:
    """Windows groups the window under python.exe (and shows Python's icon) unless the
    process has its own app id. Must run before the window is created."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except (AttributeError, OSError):
        pass


def set_window_icon(title: str, icon: str, timeout: float = 15.0) -> bool:
    """Put a .ico on the app window and its taskbar button (Windows only).
    pywebview's own icon option does nothing on Windows, so this sends WM_SETICON."""
    if sys.platform != "win32" or not icon or not Path(icon).is_file():
        return False
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.FindWindowW.restype = wintypes.HWND
    user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.LoadImageW.argtypes = (wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT)
    user32.SendMessageW.restype = ctypes.c_ssize_t
    user32.SendMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    image_icon, load_from_file, wm_seticon = 1, 0x10, 0x80
    deadline = time.monotonic() + timeout
    hwnd = None
    while time.monotonic() < deadline and not hwnd:
        hwnd = user32.FindWindowW(None, title)
        if not hwnd:
            time.sleep(0.2)
    if not hwnd:
        return False
    done = False
    for which, metric in ((1, 11), (0, 49)):  # ICON_BIG / SM_CXICON, ICON_SMALL / SM_CXSMICON
        size = user32.GetSystemMetrics(metric)
        handle = user32.LoadImageW(None, str(icon), image_icon, size, size, load_from_file)
        if handle:
            user32.SendMessageW(hwnd, wm_seticon, which, handle)
            done = True
    return done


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


def same_origin(uri: str, own_url: str) -> bool:
    """True only when uri is on exactly the engine's own page: same scheme, loopback host and port."""
    try:
        theirs, ours = urlsplit(str(uri)), urlsplit(str(own_url))
        return bool(ours.port) and (theirs.scheme, theirs.hostname, theirs.port) == (ours.scheme, ours.hostname, ours.port) and ours.hostname in ("127.0.0.1", "localhost", "::1")
    except ValueError:
        return False


def allow_own_microphone(window, own_url: str) -> bool:
    """Answer the window's microphone prompt with Allow, but only for the engine's own page.
    The server picks a new port each launch (and the window runs in private mode), so the
    browser's own "remember" never sticks and the prompt came back every time. Any other
    site, or any other permission (camera, location...), still gets the normal prompt.
    Windows only (Edge WebView2); elsewhere nothing changes."""
    if sys.platform != "win32":
        return False
    hooked = {"done": False}

    def on_permission(sender, args) -> None:
        try:
            from Microsoft.Web.WebView2.Core import CoreWebView2PermissionKind, CoreWebView2PermissionState

            if args.PermissionKind == CoreWebView2PermissionKind.Microphone and same_origin(args.Uri, own_url):
                args.State = CoreWebView2PermissionState.Allow
        except Exception:  # noqa: BLE001  - fall back to the normal prompt
            pass

    def hook() -> None:
        if hooked["done"]:
            return
        core = window.native.browser.webview.CoreWebView2
        core.PermissionRequested += on_permission
        hooked["done"] = True

    def on_loaded() -> None:
        try:
            from System import Action

            window.native.Invoke(Action(hook))  # WebView2 events belong to the window's own thread
        except Exception:  # noqa: BLE001  - the prompt just keeps asking, as before
            pass

    window.events.loaded += on_loaded
    return True


class WindowApi:
    """Folder and file pickers for the page, through the native window."""

    def __init__(self) -> None:
        # Private on purpose: pywebview exposes every public attribute of js_api to the
        # page and walks it, and walking the window object recurses without end.
        self._window = None
        self._url = ""
        self._title = ""
        self._windows: list = []

    def open_chat_window(self, conversation_id: str) -> bool:
        """Open one chat in a second window of the app (same server, same sign-in)."""
        import webview

        if not isinstance(conversation_id, str) or not CHAT_ID.match(conversation_id) or not self._url:
            return False
        window = webview.create_window(self._title, f"{self._url}#chat={conversation_id}", width=900, height=820, min_size=(600, 480), js_api=self)
        allow_own_microphone(window, self._url)
        self._windows.append(window)
        return True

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
    services.prefsync.start()  # same voice and answers on all your computers (via the vault)
    autostart_engine(services)
    try:
        if not args.no_window:
            try:
                import webview  # pywebview: uses the Edge WebView2 already in Windows
            except ImportError:
                print("pywebview is not installed, opening in your browser instead.", file=sys.stderr)
            else:
                settings = services.settings.load()
                title = window_title(settings)
                use_own_taskbar_identity()
                api = WindowApi()
                api._url, api._title = server.url, title
                api._window = webview.create_window(title, server.url, width=1320, height=860, min_size=(900, 600), js_api=api)
                allow_own_microphone(api._window, server.url)
                webview.start(lambda: set_window_icon(title, settings.get("app_icon") or ""), private_mode=True)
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
        services.face.stop()
        server.stop()


if __name__ == "__main__":
    raise SystemExit(main())
