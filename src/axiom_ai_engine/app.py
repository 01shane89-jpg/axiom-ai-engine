"""Start Axiom AI Engine: the local server plus its own window."""

from __future__ import annotations

import argparse
import re
import sys
import threading
import time
import webbrowser

from pathlib import Path
from urllib.parse import urlsplit

from . import APP_NAME, __version__
from .config import data_home
from .doorstep import let_go
from .server import AppServer, Services

CHAT_ID = re.compile(r"^c[0-9a-f]{12}$")

APP_USER_MODEL_ID = "AxiomIntelligenceSystems.AxiomAIEngine"
OWN_ICON = Path(__file__).parent / "ui" / "icon.ico"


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


def window_icon(settings: dict) -> str:
    """The .ico chosen in Settings, or the engine's own when none is (or the file is gone)."""
    chosen = str(settings.get("app_icon") or "")
    return chosen if chosen and Path(chosen).is_file() else str(OWN_ICON)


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


ASSIST_WIDTH, ASSIST_HEIGHT, ASSIST_FOLDED_HEIGHT, ASSIST_MARGIN = 350, 580, 62, 12


def assist_place(work: tuple[int, int, int, int], scale: float, side: str, folded: bool) -> tuple[int, int, int, int]:
    """Where the assist window goes: (x, y, width, height) at the bottom of the chosen side
    of the usable screen (work = left, top, right, bottom without the taskbar)."""
    left, top, right, bottom = work
    margin = round(ASSIST_MARGIN * scale)
    width = min(round(ASSIST_WIDTH * scale), right - left - 2 * margin)
    height = min(round((ASSIST_FOLDED_HEIGHT if folded else ASSIST_HEIGHT) * scale), bottom - top - 2 * margin)
    x = left + margin if side == "left" else right - margin - width
    return x, bottom - margin - height, width, height


def dock_window(window, side: str, folded: bool) -> bool:
    """Put the assist window at the side of the screen it is on, above other windows (Windows only)."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    class MonitorInfo(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

    try:
        user32 = ctypes.WinDLL("user32")
        user32.MonitorFromWindow.restype = wintypes.HANDLE
        user32.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
        user32.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.POINTER(MonitorInfo))
        user32.GetDpiForWindow.argtypes = (wintypes.HWND,)
        user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT)
        hwnd = int(window.native.Handle.ToInt64())
        info = MonitorInfo(cbSize=ctypes.sizeof(MonitorInfo))
        if not user32.GetMonitorInfoW(user32.MonitorFromWindow(hwnd, 2), ctypes.byref(info)):
            return False
        area = info.rcWork
        place = assist_place((area.left, area.top, area.right, area.bottom), (user32.GetDpiForWindow(hwnd) or 96) / 96, side, folded)
        return bool(user32.SetWindowPos(hwnd, -1, *place, 0x0010 | 0x0040))  # topmost; don't take the focus; show
    except (AttributeError, OSError):
        return False


class WindowApi:
    """Folder and file pickers for the page, through the native window."""

    def __init__(self) -> None:
        # Private on purpose: pywebview exposes every public attribute of js_api to the
        # page and walks it, and walking the window object recurses without end.
        self._window = None
        self._url = ""
        self._title = ""
        self._windows: list = []
        self._assist = None
        self._terminal = None
        self._terminal_closed = False  # the person closed it: it doesn't come back by itself

    def open_terminal(self) -> bool:
        """The assistant's terminal: her commands and their output, live. Only to watch."""
        import webview

        if not self._url:
            return False
        self._terminal_closed = False
        if self._terminal is not None:
            self._terminal.restore()
            self._terminal.show()  # to the front
            return True
        window = webview.create_window(f"{self._title} terminal", f"{self._url}terminal.html", width=820, height=460, min_size=(420, 220), background_color="#10151B")
        self._terminal = window
        window.events.closed += self._terminal_gone
        return True

    def _close_terminal(self) -> None:
        if self._terminal is not None:
            self._terminal.destroy()  # it must not keep the app running on its own

    def _terminal_gone(self) -> None:
        self._terminal = None
        self._terminal_closed = True

    def _command_started(self) -> None:
        if self._terminal is None and not self._terminal_closed:
            self.open_terminal()

    def open_assist(self, side: str = "right") -> bool:
        """Assist mode: a small window that stays on top at the side of the screen. The full
        window is put away meanwhile and comes back when assist mode ends."""
        import webview

        if not self._url:
            return False
        side = "left" if side == "left" else "right"
        if self._assist is None:
            window = webview.create_window(f"{self._title} assist", f"{self._url}assist.html", width=ASSIST_WIDTH, height=ASSIST_HEIGHT, min_size=(200, 50), frameless=True, easy_drag=False, on_top=True, js_api=self)
            self._assist = window
            allow_own_microphone(window, f"{self._url}assist.html")
            window.events.shown += lambda: dock_window(window, side, False)
            window.events.closed += self._assist_closed
        if self._window:
            self._window.minimize()
        return True

    def _assist_closed(self) -> None:
        self._assist = None
        if self._window:
            try:
                self._window.restore()
            except Exception:  # noqa: BLE001  - the full window was closed too
                pass

    def assist_layout(self, side: str = "right", folded: bool = False) -> bool:
        return self._assist is not None and dock_window(self._assist, "left" if side == "left" else "right", folded is True)

    def close_assist(self) -> bool:
        if self._assist is None:
            return False
        self._assist.destroy()
        return True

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

    # Told first, so a phone can't open a second copy while this one is still starting.
    threading.Thread(target=let_go, name="let-go", daemon=True).start()
    services = Services(data_home())
    server = AppServer(services, args.port)
    server.start()
    services.brain.start()  # the file brain indexes approved folders in the background
    services.shadow.start()  # the brain record, only if it is switched on
    services.prefsync.start()  # same voice and answers on all your computers (via the vault)
    autostart_engine(services)
    services.door.apply()  # phones and other people, only if switched on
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
                # Not over kids' safe mode, when the owner starts one from a phone.
                services.commands.terminal.on_start = lambda: None if services.guard.locked() else api._command_started()
                api._window = webview.create_window(title, server.url, width=1320, height=860, min_size=(900, 600), js_api=api)
                allow_own_microphone(api._window, server.url)
                api._window.events.closed += api._close_terminal
                webview.start(lambda: set_window_icon(title, window_icon(settings)), private_mode=True)
                return 0
        print(f"{APP_NAME} is running at {server.url} (press Ctrl+C to quit)")
        webbrowser.open(server.url)
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        return 0
    finally:
        services.stop_work()
        services.jobs.stop()
        services.brain.stop()
        services.shadow.stop()
        services.plugins.stop_all()
        services.engine.stop()
        services.owner_engine.stop()
        services.stt.stop()
        services.tts.voicea.stop()
        services.face.stop()
        server.stop()


if __name__ == "__main__":
    raise SystemExit(main())
