"""The Windows side of assist mode: UI Automation (what screen readers use) plus, only
when an app gives no other way, the real mouse and keyboard. See desktop.py for the rules;
nothing here decides what is allowed."""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
from ctypes import wintypes
from typing import Any

from .desktop import BROWSERS, DIGITS, TAKES_TEXT, TERMINAL_NAME, Control, DesktopError, Window, wait_until

KINDS = {
    50000: "button", 50002: "checkbox", 50003: "drop-down", 50004: "box", 50005: "link", 50007: "list item", 50011: "menu item",
    50013: "option", 50019: "tab", 50024: "tree item", 50029: "row", 50030: "document", 50031: "button",
}
TEXT_TYPE = 50020
# UI Automation property ids
P_TYPE, P_NAME, P_ENABLED, P_PASSWORD, P_OFFSCREEN, P_VALUE, P_READONLY = 30003, 30005, 30010, 30019, 30022, 30045, 30046
P_CAN_SCROLL, P_SCROLLS_DOWN = 30034, 30058
P_AUTOMATION_ID = 30011
P_BOX = 30001  # left, top, width, height on the screen
CALCULATOR = {**{str(n): f"num{n}Button" for n in range(10)}, "+": "plusButton", "-": "minusButton", "*": "multiplyButton", "/": "divideButton", "=": "equalButton", ".": "decimalSeparatorButton"}
INVOKE, VALUE, EXPAND, SELECT, TEXT, TOGGLE, LEGACY, SCROLL = 10000, 10002, 10005, 10010, 10014, 10015, 10018, 10004
DESCENDANTS = 4
MAX_ELEMENTS = 4000
IDLE_SECONDS = 1.2
KEY_CODES = {
    "enter": "{Enter}", "ctrl+enter": "{Ctrl}{Enter}", "space": "{Space}", "delete": "{Delete}", "backspace": "{Back}", "tab": "{Tab}",
    "shift+tab": "{Shift}{Tab}", "ctrl+tab": "{Ctrl}{Tab}", "esc": "{Esc}", "up": "{Up}", "down": "{Down}", "left": "{Left}", "right": "{Right}",
    "pageup": "{PageUp}", "pagedown": "{PageDown}", "home": "{Home}", "end": "{End}", "ctrl+home": "{Ctrl}{Home}", "ctrl+end": "{Ctrl}{End}", "f5": "{F5}",
}


class _LastInput(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def text_box(places: list[tuple[int, tuple[float, ...]]], chars: int, frame: tuple[int, int, int, int]) -> tuple[int, int, int, int] | None:
    """The box around the texts that fit in so many characters, inside the window's frame.
    A text that is cut off part way (a long document) can't be outlined truthfully: None."""
    boxes, used = [], 0
    for size, box in places:
        if used + size - 1 > chars:
            if not boxes:
                return None
            break
        used += size
        if len(box) == 4 and box[2] > 0 and box[3] > 0:
            left, top, right, bottom = max(box[0], frame[0]), max(box[1], frame[1]), min(box[0] + box[2], frame[2]), min(box[1] + box[3], frame[3])
            if right > left and bottom > top:
                boxes.append((left, top, right, bottom))
    if not boxes:
        return None
    return round(min(b[0] for b in boxes)), round(min(b[1] for b in boxes)), round(max(b[2] for b in boxes)), round(max(b[3] for b in boxes))


class WindowsBackend:
    """Made and used on one thread (desktop.OneThread)."""

    def __init__(self) -> None:
        # Free-threaded COM, set before comtypes loads: this must never touch the app
        # window's own thread, which is why uiautomation is imported here and not above.
        sys.coinit_flags = 0  # type: ignore[attr-defined]
        import uiautomation as auto

        self.auto = auto
        auto.InitializeUIAutomationInCurrentThread()
        self.uia = auto.uiautomation._AutomationClient.instance().IUIAutomation if hasattr(auto, "uiautomation") else auto._AutomationClient.instance().IUIAutomation
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.dwmapi = ctypes.WinDLL("dwmapi")
        self.user32.GetForegroundWindow.restype = wintypes.HWND
        self.user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        self.user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        self.user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        self.user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
        self.user32.IsWindowVisible.argtypes = self.user32.IsIconic.argtypes = (wintypes.HWND,)
        self.user32.IsWindow.argtypes = (wintypes.HWND,)
        self.dwmapi.DwmGetWindowAttribute.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
        self.kernel32.OpenProcess.restype = wintypes.HANDLE
        self.kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        self.kernel32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
        self.kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        self._callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        self.user32.EnumWindows.argtypes = (self._callback, wintypes.LPARAM)
        self.user32.EnumChildWindows.argtypes = (wintypes.HWND, self._callback, wintypes.LPARAM)
        self.user32.FindWindowExW.restype = wintypes.HWND
        self.user32.FindWindowExW.argtypes = (wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR)
        self.user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        self.kernel32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
        self._apps: list[tuple[str, str]] = []
        self._apps_at = 0.0
        self._page_parts = 0
        self._places: list[tuple[int, tuple[float, ...]]] = []  # (characters, box) of each text in the last read

    # ---- windows ---------------------------------------------------------------------
    def _pid(self, handle: int) -> int:
        pid = wintypes.DWORD()
        self.user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        return pid.value

    def _program(self, pid: int) -> str:
        process = self.kernel32.OpenProcess(0x1000, False, pid)  # query limited information
        if not process:
            return ""
        try:
            size = wintypes.DWORD(1024)
            path = ctypes.create_unicode_buffer(size.value)
            return os.path.basename(path.value).lower() if self.kernel32.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size)) else ""
        finally:
            self.kernel32.CloseHandle(process)

    def _text_of(self, getter: Any, handle: int) -> str:
        buffer = ctypes.create_unicode_buffer(512)
        getter(handle, buffer, 512)
        return buffer.value

    def _store_app_pid(self, frame: int, host_pid: int) -> int:
        """Store apps (Settings, Calculator) sit inside a shared frame; find the app itself."""
        found = [host_pid]

        def child(handle: int, _data: int) -> bool:
            pid = self._pid(handle)
            if pid != host_pid:
                found[0] = pid
                return False
            return True

        self.user32.EnumChildWindows(frame, self._callback(child), 0)
        return found[0]

    def windows(self) -> list[Window]:
        found: list[Window] = []

        def each(handle: int, _data: int) -> bool:
            if not self.user32.IsWindowVisible(handle):
                return True
            menu = self._text_of(self.user32.GetClassNameW, handle) == "#32768"
            title = self._text_of(self.user32.GetWindowTextW, handle) or ("Menu" if menu else "")
            if not title or title == "Program Manager":
                return True
            if self.user32.GetWindowLongW(handle, -20) & 0x80 and not menu:  # tool window
                return True
            cloaked = wintypes.DWORD()
            self.dwmapi.DwmGetWindowAttribute(handle, 14, ctypes.byref(cloaked), 4)
            if cloaked.value:  # on another desktop, or a suspended store app
                return True
            pid = self._pid(handle)
            app = self._program(pid)
            if app == "applicationframehost.exe":
                pid = self._store_app_pid(handle, pid)
                app = self._program(pid)
            found.append(Window(id="", title=title, app=app, pid=pid, handle=int(handle), minimized=bool(self.user32.IsIconic(handle))))
            return True

        self.user32.EnumWindows(self._callback(each), 0)
        return found

    def _element(self, window: Window) -> Any:
        return self.uia.ElementFromHandle(window.handle)

    def _find(self, root: Any, conditions: list[tuple[int, Any]], properties: tuple[int, ...]) -> Any:
        request = self.uia.CreateCacheRequest()
        for prop in properties:
            request.AddProperty(prop)
        condition = self.uia.CreatePropertyCondition(*conditions[0])
        for extra in conditions[1:]:
            condition = self.uia.CreateAndCondition(condition, self.uia.CreatePropertyCondition(*extra))
        return root.FindAllBuildCache(DESCENDANTS, condition, request)

    def address(self, window: Window) -> str | None:
        """Every web address open in this browser window's pages (a page's own value is its address).
        A new browser window starts describing its page only once it is asked, so ask again for a moment."""
        seen: list[str] = []

        def answered() -> bool:
            pages = self._find(self._element(window), [(P_TYPE, 50030)], (P_VALUE,))
            seen[:] = [value for i in range(pages.Length) if ":" in (value := str(pages.GetElement(i).GetCachedPropertyValue(P_VALUE) or ""))]
            return bool(seen)

        wait_until(answered, 1.5, 0.2)
        return "\n".join(seen) or None

    # ---- reading ---------------------------------------------------------------------
    def read(self, window: Window) -> tuple[list[Control], str]:
        if window.minimized:
            raise DesktopError("That window is minimized. Use switch_window first if the person wants it open.")
        controls, text = self._read_once(window)
        if window.app in BROWSERS:
            # A page that is still loading shows only part of itself: read until two reads agree.
            # One that has just been opened may show nothing yet but the browser's own buttons.
            started = time.monotonic()
            while time.monotonic() - started < (3 if self._page_parts else 8):
                size = (len(controls), len(text))
                time.sleep(0.4)
                controls, text = self._read_once(window)
                if self._page_parts and size == (len(controls), len(text)) and self.address(window):
                    break
        return controls, text

    def _read_once(self, window: Window) -> tuple[list[Control], str]:
        properties = (P_TYPE, P_NAME, P_ENABLED, P_PASSWORD, P_VALUE, P_READONLY, P_BOX)
        found = self._find(self._element(window), [(P_OFFSCREEN, False)], properties)
        controls: list[Control] = []
        text: list[str] = []
        size = 0
        page_at = None
        self._places = []
        self._page_parts = 0  # named things inside a browser's page, which come after the page itself
        for i in range(min(found.Length, MAX_ELEMENTS)):
            element = found.GetElement(i)
            kind_id = element.GetCachedPropertyValue(P_TYPE)
            if page_at is None and KINDS.get(kind_id) == "document":
                page_at = i
            elif page_at is not None and element.GetCachedPropertyValue(P_NAME):
                self._page_parts += 1
            name = " ".join(str(element.GetCachedPropertyValue(P_NAME) or "").split())
            if kind_id == TEXT_TYPE:
                if name and size < 6000 and (not text or text[-1] != name):
                    text.append(name)
                    size += len(name)
                    self._places.append((len(name) + 1, tuple(element.GetCachedPropertyValue(P_BOX) or ())))
                continue
            kind = KINDS.get(kind_id)
            if not kind:
                continue
            password = bool(element.GetCachedPropertyValue(P_PASSWORD))
            value = "" if password else str(element.GetCachedPropertyValue(P_VALUE) or "")
            if kind == "document":
                if window.app in BROWSERS:
                    continue  # the page itself; its parts are listed one by one
                body = value or self._document_text(element)
                if body:
                    text.append(body[:4000])
                    self._places.append((len(body[:4000]) + 1, tuple(element.GetCachedPropertyValue(P_BOX) or ())))
                value = body
            if not name and kind in ("list item", "row", "tree item"):
                continue
            controls.append(Control(kind=kind, name=name, value=value, password=password, enabled=bool(element.GetCachedPropertyValue(P_ENABLED)), ref=element))
        return controls, "\n".join(text)

    def _pattern(self, element: Any, pattern_id: int) -> Any:
        control = self.auto.Control.CreateControlFromElement(element)
        return control.GetPattern(pattern_id) if control else None

    def _document_text(self, element: Any) -> str:
        pattern = self._pattern(element, TEXT)
        return str(pattern.DocumentRange.GetText(4000)) if pattern else ""

    def refresh(self, control: Control) -> Control | None:
        return self._live(control.ref)

    def _live(self, element: Any) -> Control | None:
        try:
            kind = KINDS.get(element.GetCurrentPropertyValue(P_TYPE), "")
            password = bool(element.GetCurrentPropertyValue(P_PASSWORD))
            return Control(
                kind=kind, name=" ".join(str(element.GetCurrentPropertyValue(P_NAME) or "").split()), password=password,
                value="" if password else str(element.GetCurrentPropertyValue(P_VALUE) or ""), enabled=bool(element.GetCurrentPropertyValue(P_ENABLED)), ref=element,
            )
        except Exception:  # noqa: BLE001  - the control is gone
            return None

    def focused(self, window: Window) -> Control | None:
        """Where the cursor is, only when that window is the one in front."""
        if int(self.user32.GetForegroundWindow() or 0) != window.handle:
            return None
        # Asking can fail for a moment while windows change. Not knowing isn't the same as
        # safe (it could be a password box), so no answer means no keys.
        for _ in range(8):
            try:
                live = self._live(self.uia.GetFocusedElement())
            except Exception:  # noqa: BLE001
                live = None
            if live is not None:
                return live
            time.sleep(0.1)
        raise DesktopError("I can't tell where the cursor is in that window, so I'm not pressing keys there.")

    def spot(self, window: Window, control: Control | None) -> tuple[int, int, bool] | None:
        """The middle of a control (or window) in real screen pixels, and whether some other
        program's window covers it there. None when it isn't on the screen."""
        user32 = self.user32
        user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        user32.SetThreadDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
        user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        user32.WindowFromPoint.restype = user32.GetAncestor.restype = wintypes.HWND
        user32.WindowFromPoint.argtypes = (wintypes.POINT,)
        user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        user32.MonitorFromPoint.restype = ctypes.c_void_p
        user32.MonitorFromPoint.argtypes = (wintypes.POINT, wintypes.DWORD)
        before = user32.SetThreadDpiAwarenessContext(-4)
        try:
            frame = wintypes.RECT()
            if user32.IsIconic(window.handle) or not user32.GetWindowRect(window.handle, ctypes.byref(frame)):
                return None
            rect = control.ref.CurrentBoundingRectangle if control is not None else frame
            left, top, right, bottom = max(rect.left, frame.left), max(rect.top, frame.top), min(rect.right, frame.right), min(rect.bottom, frame.bottom)
            if right <= left or bottom <= top:
                return None
            point = wintypes.POINT((left + right) // 2, (top + bottom) // 2)
            if not user32.MonitorFromPoint(point, 0):
                return None
            top_window = int(user32.GetAncestor(user32.WindowFromPoint(point), 2) or 0)
            return point.x, point.y, top_window != window.handle and self._pid(top_window) != window.pid
        finally:
            if before:
                user32.SetThreadDpiAwarenessContext(before)

    def frame(self, window: Window) -> tuple[int, int, int, int] | None:
        """Where the window is, in real screen pixels, without its invisible resize border."""
        rect = wintypes.RECT()
        if self.user32.IsIconic(window.handle) or self.dwmapi.DwmGetWindowAttribute(window.handle, 9, ctypes.byref(rect), ctypes.sizeof(rect)):
            return None
        return rect.left, rect.top, rect.right, rect.bottom

    def text_area(self, window: Window, chars: int) -> tuple[int, int, int, int] | None:
        frame = self.frame(window)
        return text_box(self._places, chars, frame) if frame else None

    # ---- acting without the mouse or keyboard ------------------------------------------
    def press(self, window: Window, control: Control) -> None:
        if control.kind in ("box", "document"):
            control.ref.SetFocus()
            return
        order = {"checkbox": (TOGGLE, INVOKE), "option": (SELECT, INVOKE), "tab": (SELECT, INVOKE), "drop-down": (EXPAND, INVOKE), "list item": (INVOKE, SELECT), "tree item": (SELECT, EXPAND)}
        for pattern_id in order.get(control.kind, (INVOKE, SELECT, TOGGLE, EXPAND)):
            pattern = self._pattern(control.ref, pattern_id)
            if pattern is None:
                continue
            if pattern_id == INVOKE:
                pattern.Invoke(0.2)
            elif pattern_id == SELECT:
                pattern.Select(0.2)
            elif pattern_id == TOGGLE:
                pattern.Toggle(0.2)
            else:
                pattern.Expand(0.2) if pattern.ExpandCollapseState == 0 else pattern.Collapse(0.2)
            return
        pattern = self._pattern(control.ref, LEGACY)
        if pattern is not None and pattern.DefaultAction:
            pattern.DoDefaultAction(0.2)
            return
        self._take_over(window)
        rect = control.ref.CurrentBoundingRectangle
        if rect.right <= rect.left or rect.bottom <= rect.top:
            raise DesktopError("That control isn't on the screen. Scroll to it first.")
        before = self.auto.GetCursorPos()
        self.auto.Click((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2, 0.1)
        self.auto.SetCursorPos(*before)

    def type_text(self, window: Window, control: Control, text: str, replace: bool) -> None:
        pattern = self._pattern(control.ref, VALUE)
        if pattern is not None and not pattern.IsReadOnly:
            before = str(pattern.Value or "")
            if not before.strip("\r\n"):
                before = ""  # an empty document reads as one line break
            wanted = text if replace else before + text
            try:
                pattern.SetValue(wanted, 0.1)
            except Exception:  # noqa: BLE001  - some boxes say yes and then refuse
                pass
            after = str(pattern.Value or "")
            after = after if after.strip("\r\n") else ""
            if after != before or wanted == before:
                return
        self._take_over(window)
        control.ref.SetFocus()
        time.sleep(0.1)
        self._safe_focus(window)
        focused = self.focused(window)
        if focused is not None and focused.kind and focused.kind not in TAKES_TEXT:
            raise DesktopError("The cursor didn't go into that box, so I did not type.")
        self.auto.SendKeys("{Ctrl}a" if replace else "{Ctrl}{End}", 0, 0.05)
        # Enter would send the message in a chat box, so a new line is Shift+Enter outside Word.
        new_line = "{Enter}" if window.app in ("winword.exe", "notepad.exe") else "{Shift}{Enter}"
        for done, char in enumerate(text.replace("\r\n", "\n")):
            if done % 10 == 0 and int(self.user32.GetForegroundWindow() or 0) != window.handle:
                raise DesktopError(f"Another window came to the front, so I stopped typing after {done} characters.")
            if char == "\n":
                self.auto.SendKeys(new_line, 0, 0.01)
            else:
                units = char.encode("utf-16-le")
                for at in range(0, len(units), 2):
                    self.auto.SendUnicodeChar(chr(int.from_bytes(units[at : at + 2], "little")))
                time.sleep(0.002)

    def scroll(self, window: Window, direction: str) -> None:
        areas = self._find(self._element(window), [(P_CAN_SCROLL, True), (P_SCROLLS_DOWN, True), (P_OFFSCREEN, False)], (P_NAME,))
        best, best_size = None, 0
        for i in range(areas.Length):
            element = areas.GetElement(i)
            rect = element.CurrentBoundingRectangle
            size = (rect.right - rect.left) * (rect.bottom - rect.top)
            if size > best_size:
                best, best_size = element, size
        pattern = self._pattern(best, SCROLL) if best is not None else None
        if pattern is not None:
            pattern.Scroll(2, 0 if direction == "up" else 3, 0.2)  # no sideways; one page
            return
        self.keys(window, "pageup" if direction == "up" else "pagedown")

    # ---- acting with the real keyboard --------------------------------------------------
    def _idle(self) -> float:
        info = _LastInput(ctypes.sizeof(_LastInput), 0)
        self.user32.GetLastInputInfo(ctypes.byref(info))
        return ((self.kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000

    def _take_over(self, window: Window) -> None:
        """Bring the window to the front, but never while the person is typing or moving the mouse."""
        if not wait_until(lambda: self._idle() >= IDLE_SECONDS, 10):
            raise DesktopError("This app needs the real mouse or keyboard and the person is using them. Use press on its buttons if it has them: that works meanwhile. Otherwise ask them to let go for a moment.")
        self.bring_to_front(window)

    def bring_to_front(self, window: Window) -> None:
        if not self.user32.IsWindow(window.handle):
            raise DesktopError("That window is gone. Call list_windows again.")
        if self.user32.IsIconic(window.handle):
            self.auto.ShowWindow(window.handle, 9)
        in_front = lambda: int(self.user32.GetForegroundWindow() or 0) == window.handle  # noqa: E731
        self.auto.SetForegroundWindow(window.handle)
        if wait_until(in_front, 0.3):
            return
        # Windows only lets the program that had the last input change the front window.
        # A mouse "move" of nothing counts, and changes nothing else.
        self.auto.mouse_event(0x0001, 0, 0, 0, 0)
        self.auto.SetForegroundWindow(window.handle)
        if wait_until(in_front, 0.5):
            return
        # Otherwise share the front window's input queue for a moment.
        ours = self.kernel32.GetCurrentThreadId()
        theirs = self.user32.GetWindowThreadProcessId(self.user32.GetForegroundWindow(), None)
        joined = bool(theirs and theirs != ours and self.user32.AttachThreadInput(ours, theirs, True))
        try:
            self.auto.BringWindowToTop(window.handle)
            self.auto.SetForegroundWindow(window.handle)
        finally:
            if joined:
                self.user32.AttachThreadInput(ours, theirs, False)
        if not wait_until(in_front, 1):
            raise DesktopError("Windows didn't let me bring that window to the front. If it has buttons for this, use press on them; otherwise ask the person to click on it.")

    def _safe_focus(self, window: Window) -> None:
        focused = self.focused(window)
        if int(self.user32.GetForegroundWindow() or 0) != window.handle:
            raise DesktopError("Another window came to the front, so I did not type.")
        if focused is not None and (focused.password or TERMINAL_NAME.search(focused.name)):
            raise DesktopError("The cursor is in a password box or a terminal, so I'm not pressing keys there.")

    def _calculator(self, window: Window, combo: str) -> bool:
        """A sum on the Windows Calculator goes in through its own buttons, so it works in the
        background while the person keeps typing somewhere else."""
        if window.app != "calculatorapp.exe" or not DIGITS.fullmatch(combo) or any(char not in CALCULATOR for char in combo):
            return False
        root = self._element(window)
        buttons = {}
        for char in set(combo):
            element = root.FindFirst(DESCENDANTS, self.uia.CreatePropertyCondition(P_AUTOMATION_ID, CALCULATOR[char]))
            pattern = self._pattern(element, INVOKE) if element else None
            if pattern is None:
                return False
            buttons[char] = pattern
        before = int(self.user32.GetForegroundWindow() or 0)
        for char in combo:
            buttons[char].Invoke(0.05)
        # Pressing its buttons can pull Calculator to the front. Hand the front back, so what
        # the person types next doesn't land in the sum.
        if before and before != window.handle and wait_until(lambda: int(self.user32.GetForegroundWindow() or 0) == window.handle, 0.3):
            try:
                self.bring_to_front(Window("", "", "", 0, before))
            except DesktopError:
                pass
        return True

    def keys(self, window: Window, combo: str) -> None:
        if self._calculator(window, combo):
            return
        self._take_over(window)
        self._safe_focus(window)
        if DIGITS.fullmatch(combo):
            for char in combo:
                self._safe_focus(window)
                self.auto.SendUnicodeChar(char)
                time.sleep(0.03)
            return
        self.auto.SendKeys(KEY_CODES.get(combo) or "{Ctrl}" + combo.removeprefix("ctrl+"), 0, 0.1)

    # ---- opening things ------------------------------------------------------------------
    def apps(self) -> list[tuple[str, str]]:
        if not self._apps or time.monotonic() - self._apps_at > 600:
            script = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"
            done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, timeout=20, creationflags=0x08000000)
            rows = json.loads(done.stdout.decode("utf-8", errors="replace") or "[]")
            rows = [rows] if isinstance(rows, dict) else rows
            self._apps = [(str(row["Name"]), str(row["AppID"])) for row in rows if row.get("Name") and row.get("AppID")]
            self._apps_at = time.monotonic()
        return self._apps

    def launch(self, app_id: str) -> None:
        os.startfile("shell:AppsFolder\\" + app_id)  # type: ignore[attr-defined]

    def open_url(self, url: str) -> None:
        os.startfile(url)  # type: ignore[attr-defined]

    # ---- her own browser window ------------------------------------------------------------
    def own_pid(self, profile: str) -> int:
        """The browser running on her profile folder. Chromium browsers keep one hidden window
        per profile folder, named after it; that is how they find themselves, too."""
        handle = self.user32.FindWindowExW(-3, None, "Chrome_MessageWindow", profile)  # -3: message-only windows
        return self._pid(handle) if handle else 0

    def _own_browser(self) -> str:
        """Chrome first: Edge can sign a new profile in with the person's Windows account."""
        import winreg

        for name in ("chrome.exe", "msedge.exe"):
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    path = winreg.QueryValue(hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}").strip('"')
                except OSError:
                    continue
                if os.path.isfile(path):
                    return path
        raise DesktopError("My own window needs Chrome or Edge, and I found neither on this computer.")

    def open_own(self, url: str, profile: str) -> None:
        browser = self._own_browser()
        os.makedirs(profile, exist_ok=True)
        subprocess.Popen([
            browser, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check", "--disable-sync",
            "--disable-extensions", "--disable-background-mode", "--disable-features=msImplicitSignin", "--force-renderer-accessibility",
        ], close_fds=True)

    def close_own(self, profile: str) -> None:
        pid = self.own_pid(profile)
        if not pid:
            return
        for window in self.windows():
            if window.pid == pid:
                self.user32.PostMessageW(window.handle, 0x0010, 0, 0)  # close
        if wait_until(lambda: self.own_pid(profile) != pid, 2):
            return
        process = self.kernel32.OpenProcess(0x0001, False, pid)  # a page asking "leave?" must not keep it open
        if process:
            self.kernel32.TerminateProcess(process, 0)
            self.kernel32.CloseHandle(process)
