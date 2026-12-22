"""What the person sees while she works their apps: a soft glow around the screen and a
pointer of her own that glides to whatever she clicks, types in or reads.

It is only a picture. Clicks and keys go straight through it, it never takes the focus, and
the person's own mouse is left alone. Plain Windows layered windows, so nothing to install.
The windows exist only while it is showing. Any trouble here means no picture, never a step
that fails: see desktop.py, which calls it.
"""

from __future__ import annotations

import ctypes
import math
import queue
import threading
import time
from collections.abc import Callable
from typing import Any

COLOR = (79, 179, 240)  # red, green, blue
DARK = (11, 22, 32)
WHITE = (255, 255, 255)
GLOW = 26  # sizes are for a screen at 100% and grow with it
HOT = 48  # where the tip of the pointer is in its picture
RIPPLE_FRAMES = 9
RIPPLE_SECONDS = 0.45
BREATH_SECONDS = 2.6
ARROW = ((0, 0), (0, 21.5), (5.2, 17), (9, 25.2), (13, 23.4), (9.2, 15.4), (16, 15))
QUIET_SECONDS = 300.0  # with no step for this long it goes away by itself; the next step brings it back
MAX_WAIT = 0.8  # the most a step is ever held up for the pointer to arrive


# ---- drawing (plain bytes: blue, green, red, alpha, already multiplied by alpha) -----------
def _pixel(color: tuple[int, int, int], alpha: float) -> tuple[float, float, float, float]:
    return color[2] * alpha, color[1] * alpha, color[0] * alpha, 255 * alpha


def _over(top: tuple[float, ...], below: tuple[float, ...]) -> tuple[float, ...]:
    left = 1 - top[3] / 255
    return tuple(a + b * left for a, b in zip(top, below, strict=True))


def _bytes(pixel: tuple[float, ...]) -> bytes:
    return bytes(min(255, max(0, round(part))) for part in pixel)


def _glow(distance: float, size: int) -> bytes:
    """The color at some pixels from the edge of the screen: a thin line, then a fade."""
    if distance >= size:
        return bytes(4)
    fade = 1 - distance / size
    return _bytes(_pixel(COLOR, max(0.95 if distance < size / 9 else 0.0, 0.6 * fade * fade)))


def edge_pictures(width: int, height: int, size: int) -> list[tuple[int, int, int, int, bytes]]:
    """(x, y, width, height, pixels) of the four strips around a screen."""
    shades = [_glow(i, size) for i in range(size)]
    top = b"".join(
        (corner := [shades[min(x, y)] for x in range(size)]) and b"".join(corner) + shades[y] * (width - 2 * size) + b"".join(reversed(corner))
        for y in range(size)
    )
    row = width * 4
    bottom = b"".join(top[i : i + row] for i in range(len(top) - row, -1, -row))
    left = b"".join(shades) * (height - 2 * size)
    right = b"".join(reversed(shades)) * (height - 2 * size)
    return [
        (0, 0, width, size, top), (0, height - size, width, size, bottom),
        (0, size, size, height - 2 * size, left), (width - size, size, size, height - 2 * size, right),
    ]


def _arrow_distance(x: float, y: float) -> float:
    """How far a point is from the edge of the arrow; below zero is inside."""
    nearest, inside = 1e9, False
    for (ax, ay), (bx, by) in zip(ARROW, ARROW[1:] + ARROW[:1], strict=True):
        dx, dy = bx - ax, by - ay
        along = min(1.0, max(0.0, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy)))
        nearest = min(nearest, math.hypot(x - ax - along * dx, y - ay - along * dy))
        if (ay > y) != (by > y) and x < dx * (y - ay) / dy + ax:
            inside = not inside
    return -nearest if inside else nearest


def pointer_pictures(scale: float, label: tuple[int, int, bytes] | None) -> tuple[int, int, list[bytes]]:
    """(width, height, pictures): the pointer at rest, then with a ring opening around its
    tip. The label is (width, height, one byte of ink per pixel)."""
    hot = round(HOT * scale)
    pad_x, pad_y = round(8 * scale), round(4 * scale)
    pill = (hot + round(15 * scale), hot + round(20 * scale), label[0] + 2 * pad_x, label[1] + 2 * pad_y) if label else (0, 0, 0, 0)
    width, height = max(2 * hot, pill[0] + pill[2] + 2), max(2 * hot, pill[1] + pill[3] + 2)
    blank = (0.0, 0.0, 0.0, 0.0)
    still: dict[int, tuple[float, ...]] = {}
    if label:
        x0, y0, w, h = pill
        radius = h / 2
        for y in range(h):
            for x in range(w):
                off = math.hypot(max(radius - x - 0.5, x + 0.5 - (w - radius), 0), y + 0.5 - radius)
                cover = min(1.0, max(0.0, radius - off + 0.5))
                if not cover:
                    continue
                pixel = _pixel(DARK, 0.88 * cover)
                lx, ly = x - pad_x, y - pad_y
                if 0 <= lx < label[0] and 0 <= ly < label[1]:
                    pixel = _over(_pixel(WHITE, label[2][ly * label[0] + lx] / 255), pixel)
                still[(y0 + y) * width + x0 + x] = pixel
    reach = 5  # the outline and a soft shadow around the arrow
    for y in range(hot - round(reach * scale), min(height, hot + round((26 + reach) * scale))):
        for x in range(hot - round(reach * scale), min(width, hot + round((17 + reach) * scale))):
            away = _arrow_distance((x + 0.5 - hot) / scale, (y + 0.5 - hot) / scale)
            if away >= reach:
                continue
            soft = 0.5 / scale  # half a pixel
            fill = min(1.0, max(0.0, (soft - away) / (2 * soft)))
            line = min(1.0, max(0.0, (1.8 + soft - away) / (2 * soft)))
            pixel = _over(_pixel(WHITE, line), _pixel(DARK, 0.35 * (1 - max(away, 0) / reach) ** 2))
            at = y * width + x
            still[at] = _over(_over(_pixel(COLOR, fill), pixel), still.get(at, blank))
    pictures = []
    for frame in range(RIPPLE_FRAMES + 1):
        pixels = bytearray(width * height * 4)
        if frame:
            done = frame / RIPPLE_FRAMES
            radius, thick, strength = hot * (0.2 + 0.72 * done), (4.5 - 2.5 * done) * scale, 1 - 0.85 * done
            for y in range(2 * hot):
                for x in range(2 * hot):
                    cover = min(1.0, thick / 2 + 0.5 - abs(math.hypot(x + 0.5 - hot, y + 0.5 - hot) - radius))
                    if cover > 0:
                        at = (y * width + x) * 4
                        pixels[at : at + 4] = _bytes(_pixel(COLOR, cover * strength))
        for at, pixel in still.items():
            under = tuple(pixels[at * 4 : at * 4 + 4])
            pixels[at * 4 : at * 4 + 4] = _bytes(_over(pixel, under) if under[3] else pixel)
        pictures.append(bytes(pixels))
    return width, height, pictures


def glide(start: tuple[int, int], end: tuple[int, int], done: float) -> tuple[int, int]:
    """Where the pointer is on its way: slow, quick, slow."""
    done = min(1.0, max(0.0, done))
    eased = done * done * (3 - 2 * done)
    return round(start[0] + (end[0] - start[0]) * eased), round(start[1] + (end[1] - start[1]) * eased)


# ---- the windows ---------------------------------------------------------------------------
class Overlay:
    """show() and point() from any thread; hide() when she is done. One thread of its own
    draws, and ends when hidden."""

    def __init__(self, name: Callable[[], str] = lambda: "Sam", screen: Callable[[], Any] | None = None) -> None:
        self._name = name
        self._screen = screen or WindowsScreen
        self._lock = threading.Lock()
        self._orders: queue.SimpleQueue[tuple[Any, ...]] | None = None  # None: not showing

    def show(self) -> None:
        with self._lock:
            if self._orders is not None:
                self._orders.put(("still here",))
            else:
                self._orders = queue.SimpleQueue()
                threading.Thread(target=self._draw, args=(self._orders, self._name()), name="overlay", daemon=True).start()

    def point(self, x: int, y: int, *, click: bool = False, covered: bool = False) -> None:
        """Glide there; comes back when the pointer has arrived."""
        self.show()
        arrived = threading.Event()
        with self._lock:
            if self._orders is None:
                return
            self._orders.put(("point", x, y, click, covered, arrived))
        arrived.wait(MAX_WAIT)

    def hide(self) -> None:
        with self._lock:
            if self._orders is not None:
                self._orders.put(("hide",))
                self._orders = None

    def _draw(self, orders: queue.SimpleQueue[tuple[Any, ...]], name: str) -> None:
        screen = None
        try:
            screen = self._screen()
            self._run(screen, orders, name or "Sam")
        except Exception:  # noqa: BLE001  - no picture this time; her work goes on
            pass
        finally:
            with self._lock:
                if self._orders is orders:
                    self._orders = None
            while not orders.empty():
                order = orders.get()
                if order[0] == "point":
                    order[5].set()
            if screen is not None:
                screen.close()

    def _run(self, screen: Any, orders: queue.SimpleQueue[tuple[Any, ...]], name: str) -> None:
        moves = screen.animated()
        began = last = time.monotonic()
        screen.frame(None)
        at: tuple[int, int] | None = None
        while True:
            now = time.monotonic()
            breath = 0.5 + 0.5 * math.cos((now - began) / BREATH_SECONDS * 2 * math.pi) if moves else 1.0
            screen.glow(round(165 + 90 * breath))
            screen.pump()
            try:
                order = orders.get(timeout=0.06 if moves else 0.25)
            except queue.Empty:
                if now - last > QUIET_SECONDS:
                    return
                continue
            last = now
            if order[0] == "hide":
                return
            if order[0] != "point":
                continue
            _, x, y, click, covered, arrived = order
            screen.frame((x, y))
            screen.glow(255)  # it may be another screen now
            label = f"{name}, working behind this window" if covered else name
            start = at or screen.middle()
            if moves and start != (x, y):
                seconds = min(0.45, 0.16 + math.dist(start, (x, y)) / 4500)
                left = time.monotonic()
                while (done := (time.monotonic() - left) / seconds) < 1:
                    screen.pointer(glide(start, (x, y), done), label, 0, covered)
                    screen.pump()
                    time.sleep(0.012)
            at = (x, y)
            screen.pointer(at, label, 0, covered)
            arrived.set()
            if click and moves:
                left = time.monotonic()
                while (done := (time.monotonic() - left) / RIPPLE_SECONDS) < 1:
                    screen.pointer(at, label, 1 + int(done * RIPPLE_FRAMES), covered)
                    screen.pump()
                    time.sleep(0.02)
                screen.pointer(at, label, 0, covered)


class WindowsScreen:
    """The Win32 calls. Made, used and closed on one thread."""

    CLASS = "AxiomAssistOverlay"
    # Layered, clicks go through, on top, not in the taskbar or Alt+Tab, never the active window.
    STYLE = 0x00080000 | 0x00000020 | 0x00000008 | 0x00000080 | 0x08000000
    _pictures: dict[tuple[float, str], tuple[int, int, list[bytes]]] = {}  # kept between showings

    def __init__(self) -> None:
        from ctypes import wintypes as w

        self.w = w
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32, gdi32, pointer = self.user32, self.gdi32, ctypes.c_void_p
        lresult = ctypes.c_ssize_t
        procedure = ctypes.WINFUNCTYPE(lresult, w.HWND, w.UINT, w.WPARAM, w.LPARAM)

        class WindowClass(ctypes.Structure):
            _fields_ = [("style", w.UINT), ("proc", procedure), ("a", ctypes.c_int), ("b", ctypes.c_int), ("instance", w.HINSTANCE), ("icon", w.HANDLE),
                        ("cursor", w.HANDLE), ("brush", w.HANDLE), ("menu", w.LPCWSTR), ("name", w.LPCWSTR)]

        class Blend(ctypes.Structure):
            _fields_ = [("op", ctypes.c_ubyte), ("flags", ctypes.c_ubyte), ("alpha", ctypes.c_ubyte), ("format", ctypes.c_ubyte)]

        class Header(ctypes.Structure):
            _fields_ = [("size", w.DWORD), ("width", w.LONG), ("height", w.LONG), ("planes", w.WORD), ("bits", w.WORD), ("compression", w.DWORD),
                        ("image", w.DWORD), ("x", w.LONG), ("y", w.LONG), ("used", w.DWORD), ("important", w.DWORD), ("colors", w.DWORD * 3)]

        class MonitorInfo(ctypes.Structure):
            _fields_ = [("size", w.DWORD), ("monitor", w.RECT), ("work", w.RECT), ("flags", w.DWORD)]

        self.Blend, self.Header, self.MonitorInfo = Blend, Header, MonitorInfo
        for library, name, result, arguments in (
            (user32, "SetThreadDpiAwarenessContext", pointer, (pointer,)),
            (user32, "DefWindowProcW", lresult, (w.HWND, w.UINT, w.WPARAM, w.LPARAM)),
            (user32, "RegisterClassW", w.ATOM, (ctypes.POINTER(WindowClass),)),
            (user32, "UnregisterClassW", w.BOOL, (w.LPCWSTR, w.HINSTANCE)),
            (user32, "CreateWindowExW", w.HWND, (w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, pointer)),
            (user32, "DestroyWindow", w.BOOL, (w.HWND,)),
            (user32, "SetWindowPos", w.BOOL, (w.HWND, w.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.UINT)),
            (user32, "UpdateLayeredWindow", w.BOOL, (w.HWND, w.HDC, ctypes.POINTER(w.POINT), ctypes.POINTER(w.SIZE), w.HDC, ctypes.POINTER(w.POINT), w.COLORREF, ctypes.POINTER(Blend), w.DWORD)),
            (user32, "MonitorFromPoint", w.HMONITOR, (w.POINT, w.DWORD)),
            (user32, "MonitorFromWindow", w.HMONITOR, (w.HWND, w.DWORD)),
            (user32, "GetForegroundWindow", w.HWND, ()),
            (user32, "GetMonitorInfoW", w.BOOL, (w.HMONITOR, ctypes.POINTER(MonitorInfo))),
            (user32, "SystemParametersInfoW", w.BOOL, (w.UINT, w.UINT, pointer, w.UINT)),
            (user32, "PeekMessageW", w.BOOL, (ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT)),
            (user32, "DispatchMessageW", lresult, (ctypes.POINTER(w.MSG),)),
            (gdi32, "CreateCompatibleDC", w.HDC, (w.HDC,)),
            (gdi32, "CreateDIBSection", w.HBITMAP, (w.HDC, ctypes.POINTER(Header), w.UINT, ctypes.POINTER(pointer), w.HANDLE, w.DWORD)),
            (gdi32, "SelectObject", w.HGDIOBJ, (w.HDC, w.HGDIOBJ)),
            (gdi32, "DeleteObject", w.BOOL, (w.HGDIOBJ,)),
            (gdi32, "DeleteDC", w.BOOL, (w.HDC,)),
            (gdi32, "CreateFontW", w.HFONT, (*(ctypes.c_int,) * 5, *(w.DWORD,) * 8, w.LPCWSTR)),
            (gdi32, "GetTextExtentPoint32W", w.BOOL, (w.HDC, w.LPCWSTR, ctypes.c_int, ctypes.POINTER(w.SIZE))),
            (gdi32, "SetTextColor", w.COLORREF, (w.HDC, w.COLORREF)),
            (gdi32, "SetBkMode", ctypes.c_int, (w.HDC, ctypes.c_int)),
            (gdi32, "TextOutW", w.BOOL, (w.HDC, ctypes.c_int, ctypes.c_int, w.LPCWSTR, ctypes.c_int)),
            (gdi32, "GdiFlush", w.BOOL, ()),
            (kernel32, "GetModuleHandleW", w.HMODULE, (w.LPCWSTR,)),
        ):
            call = getattr(library, name)
            call.restype, call.argtypes = result, arguments
        user32.SetThreadDpiAwarenessContext(pointer(-4))  # real pixels, on every screen
        self.instance = kernel32.GetModuleHandleW(None)
        self._procedure = procedure(lambda *message: user32.DefWindowProcW(*message))
        self._class = f"{self.CLASS}{id(self):x}"
        kind = WindowClass(0, self._procedure, 0, 0, self.instance, None, None, None, None, self._class)
        if not user32.RegisterClassW(ctypes.byref(kind)):
            raise OSError("no window class")
        self._edges: list[dict[str, Any]] = []
        self._arrow: dict[str, Any] | None = None
        self._monitor: tuple[int, int, int, int] | None = None
        self._scale = 1.0
        self._raised = 0.0

    # ---- pieces
    def _bitmap(self, width: int, height: int) -> tuple[Any, Any, int]:
        """(drawing context, bitmap, address of its pixels), top row first."""
        header = self.Header(ctypes.sizeof(self.Header) - 12, width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        context = self.gdi32.CreateCompatibleDC(None)
        bitmap = self.gdi32.CreateDIBSection(context, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
        if not bitmap or not bits.value:
            self.gdi32.DeleteDC(context)
            raise OSError("no bitmap")
        self.gdi32.SelectObject(context, bitmap)
        return context, bitmap, bits.value

    def _piece(self, x: int, y: int, width: int, height: int, pixels: bytes) -> dict[str, Any]:
        context, bitmap, bits = self._bitmap(width, height)
        ctypes.memmove(bits, pixels, len(pixels))
        handle = self.user32.CreateWindowExW(self.STYLE, self._class, None, 0x80000000, x, y, width, height, None, None, self.instance, None)
        piece = {"handle": handle, "context": context, "bitmap": bitmap, "bits": bits, "x": x, "y": y, "width": width, "height": height, "shown": False}
        if not handle:
            self._drop(piece)
            raise OSError("no window")
        return piece

    def _drop(self, piece: dict[str, Any]) -> None:
        if piece["handle"]:
            self.user32.DestroyWindow(piece["handle"])
        self.gdi32.DeleteDC(piece["context"])
        self.gdi32.DeleteObject(piece["bitmap"])

    def _put(self, piece: dict[str, Any], alpha: int) -> None:
        w = self.w
        blend = self.Blend(0, 0, alpha, 1)
        self.user32.UpdateLayeredWindow(piece["handle"], None, ctypes.byref(w.POINT(piece["x"], piece["y"])), ctypes.byref(w.SIZE(piece["width"], piece["height"])), piece["context"], ctypes.byref(w.POINT(0, 0)), 0, ctypes.byref(blend), 2)
        if not piece["shown"]:
            piece["shown"] = True
            self._raise(piece, 0x0040)  # show it

    def _raise(self, piece: dict[str, Any], extra: int = 0) -> None:
        self.user32.SetWindowPos(piece["handle"], self.w.HWND(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010 | 0x0200 | extra)  # same size and place, not active

    def _label(self, text: str) -> tuple[int, int, bytes]:
        w, gdi = self.w, self.gdi32
        font = gdi.CreateFontW(-round(13 * self._scale), 0, 0, 0, 600, 0, 0, 0, 1, 0, 0, 4, 0, "Segoe UI")  # smooth edges, no color fringes
        probe = gdi.CreateCompatibleDC(None)
        gdi.SelectObject(probe, font)
        size = w.SIZE()
        gdi.GetTextExtentPoint32W(probe, text, len(text), ctypes.byref(size))
        gdi.DeleteDC(probe)
        context, bitmap, bits = self._bitmap(size.cx, size.cy)
        try:
            gdi.SelectObject(context, font)
            gdi.SetTextColor(context, 0xFFFFFF)
            gdi.SetBkMode(context, 1)
            gdi.TextOutW(context, 0, 0, text, len(text))
            gdi.GdiFlush()
            return size.cx, size.cy, ctypes.string_at(bits, size.cx * size.cy * 4)[1::4]
        finally:
            gdi.DeleteDC(context)
            gdi.DeleteObject(bitmap)
            gdi.DeleteObject(font)

    # ---- what Overlay uses
    def animated(self) -> bool:
        """False when the person has turned animations off in Windows."""
        on = self.w.BOOL(True)
        self.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)
        return bool(on.value)

    def frame(self, at: tuple[int, int] | None) -> None:
        """Put the glow around the screen that holds this point (or the window in front)."""
        monitor = self.user32.MonitorFromPoint(self.w.POINT(*at), 2) if at else self.user32.MonitorFromWindow(self.user32.GetForegroundWindow(), 1)
        info = self.MonitorInfo(ctypes.sizeof(self.MonitorInfo))
        if not self.user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            raise OSError("no screen")
        area = (info.monitor.left, info.monitor.top, info.monitor.right - info.monitor.left, info.monitor.bottom - info.monitor.top)
        if area == self._monitor:
            return
        x_dots, y_dots = self.w.UINT(96), self.w.UINT(96)
        try:
            ctypes.WinDLL("shcore").GetDpiForMonitor(self.w.HMONITOR(monitor), 0, ctypes.byref(x_dots), ctypes.byref(y_dots))
        except (OSError, AttributeError):
            pass
        for piece in self._edges:
            self._drop(piece)
        self._edges = []
        self._monitor, self._scale = area, x_dots.value / 96
        for x, y, width, height, pixels in edge_pictures(area[2], area[3], round(GLOW * self._scale)):
            self._edges.append(self._piece(area[0] + x, area[1] + y, width, height, pixels))

    def middle(self) -> tuple[int, int]:
        x, y, width, height = self._monitor or (0, 0, 0, 0)
        return x + width // 2, y + height // 2

    def glow(self, alpha: int) -> None:
        for piece in self._edges:
            self._put(piece, alpha)
        if time.monotonic() - self._raised > 1:  # another window may have gone on top
            self._raised = time.monotonic()
            for piece in [*self._edges, *([self._arrow] if self._arrow else [])]:
                self._raise(piece)

    def pointer(self, at: tuple[int, int], label: str, frame: int, faint: bool) -> None:
        key = (self._scale, label)
        if key not in self._pictures:
            self._pictures[key] = pointer_pictures(self._scale, self._label(label))
        width, height, pictures = self._pictures[key]
        hot = round(HOT * self._scale)
        x, y = at[0] - hot, at[1] - hot
        if self._arrow is None or self._arrow["key"] != key:
            if self._arrow:
                self._drop(self._arrow)
                self._arrow = None
            self._arrow = {**self._piece(x, y, width, height, pictures[frame]), "key": key, "frame": frame}
        elif self._arrow["frame"] != frame:
            ctypes.memmove(self._arrow["bits"], pictures[frame], len(pictures[frame]))
            self._arrow["frame"] = frame
        self._arrow["x"], self._arrow["y"] = x, y
        self._put(self._arrow, 165 if faint else 255)

    def pump(self) -> None:
        message = self.w.MSG()
        while self.user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
            self.user32.DispatchMessageW(ctypes.byref(message))

    def close(self) -> None:
        for piece in [*self._edges, *([self._arrow] if self._arrow else [])]:
            self._drop(piece)
        self._edges, self._arrow = [], None
        self.pump()
        self.user32.UnregisterClassW(self._class, self.instance)
