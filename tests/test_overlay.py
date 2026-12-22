"""The glow and her pointer: when they show, where the pointer goes, and that they never
get in the way."""

import ctypes
import sys
import threading
import time

import pytest

from axiom_ai_engine.desktop import DesktopError
from axiom_ai_engine.overlay import RIPPLE_FRAMES, Overlay, edge_pictures, glide, pointer_pictures
from test_desktop import make, numbers


class Shown:
    def __init__(self): self.done = []
    def show(self): self.done.append("show")
    def hide(self): self.done.append("hide")
    def point(self, x, y, *, click=False, covered=False): self.done.append((x, y, click, covered))


def with_overlay(decision="allow", **settings):
    backend, ask, desktop, do = make(decision, **settings)
    desktop._overlay = shown = Shown()
    places = {"Bold": (10, 20, False), "Delete note": (30, 40, True), None: (500, 400, False)}
    backend.spot = lambda window, control: places.get(control and control.name)
    return backend, ask, desktop, do, shown


def test_the_pointer_goes_to_each_thing_before_it_is_used():
    backend, _, desktop, do, shown = with_overlay()
    desktop.begin("c1", "notes")
    desktop.front("what does this say")
    assert shown.done == []  # answering a question about the window in front is not working in it
    ids = numbers(do("read_window")[0])
    assert shown.done == ["show", (500, 400, False, False)]
    shown.done.clear()
    pressed = []
    backend.press = lambda window, control: pressed.append(list(shown.done))
    do("press", control=ids["Bold"])
    assert pressed == [["show", (10, 20, False, False), (10, 20, True, False)]]
    shown.done.clear()
    do("type_text", control=ids["Note"], text=" eggs")  # not on the screen: the window instead
    assert shown.done == ["show", (500, 400, False, False)]
    desktop.finish("another chat")
    assert "hide" not in shown.done
    desktop.finish("c1")
    assert shown.done[-1] == "hide"


def test_the_pointer_shows_what_the_allow_card_is_about_and_clicks_only_after_a_yes():
    _, _, _, do, shown = with_overlay("deny")
    ids = numbers(do("read_window")[0])
    with pytest.raises(DesktopError, match="was no"):
        do("press", control=ids["Delete note"])
    assert shown.done[-1] == (30, 40, False, True)


def test_the_pointer_is_clear_again_once_the_press_brings_its_window_up():
    backend, _, _, do, shown = with_overlay()
    ids = numbers(do("read_window")[0])
    front = []
    backend.press = lambda window, control: front.append(1)
    backend.spot = lambda window, control: (30, 40, not front)
    do("press", control=ids["Bold"])
    assert shown.done[-2:] == [(30, 40, True, True), (30, 40, False, False)]


def test_it_can_be_turned_off_and_trouble_with_it_stops_nothing():
    backend, _, _, do, shown = with_overlay(assist_show=False)
    do("press", control=numbers(do("read_window")[0])["Bold"])
    assert shown.done == []
    backend, _, _, do, shown = with_overlay()

    def broken(window, control): raise DesktopError("gone")
    backend.spot = broken
    do("press", control=numbers(do("read_window")[0])["Bold"])
    assert backend.done[-1][0] == "press"


class FakeScreen:
    def __init__(self, moves=True): self.log, self.moves, self.closed = [], moves, threading.Event()
    def animated(self): return self.moves
    def frame(self, at): self.log.append(("frame", at))
    def middle(self): return 100, 100
    def glow(self, alpha): self.log.append(("glow", alpha))
    def pointer(self, at, label, frame, faint): self.log.append(("pointer", at, label, frame, faint))
    def pump(self): pass
    def close(self): self.closed.set()


def test_the_pointer_glides_and_everything_goes_away_after():
    screen = FakeScreen()
    overlay = Overlay(lambda: "Sam", lambda: screen)
    overlay.point(300, 200, click=True)
    moved = screen.log.index(("frame", (300, 200)))
    assert screen.log[moved + 1][0] == "glow"  # around the new screen at once, not after the glide
    path = [step[1] for step in screen.log if step[0] == "pointer"]
    assert path[-1] == (300, 200) and len(set(path)) > 3 and path == sorted(path)
    overlay.point(300, 200, covered=True)
    assert screen.log[-1][0] == "glow" or screen.log[-1][2:] == ("Sam, working behind this window", 0, True)
    assert max(step[3] for step in screen.log if step[0] == "pointer") == RIPPLE_FRAMES
    overlay.hide()
    assert screen.closed.wait(3)
    overlay.hide()  # twice is fine


def test_no_animation_when_windows_has_it_off():
    screen = FakeScreen(moves=False)
    overlay = Overlay(lambda: "Sam", lambda: screen)
    overlay.point(300, 200, click=True)
    overlay.hide()
    assert screen.closed.wait(3)
    assert [step[1:4] for step in screen.log if step[0] == "pointer"] == [((300, 200), "Sam", 0)]


def test_a_forgotten_glow_goes_away_by_itself_and_comes_back(monkeypatch):
    monkeypatch.setattr("axiom_ai_engine.overlay.QUIET_SECONDS", 0.2)
    screens = []
    overlay = Overlay(lambda: "Sam", lambda: screens.append(FakeScreen()) or screens[-1])
    overlay.show()
    for _ in range(100):
        if screens and screens[0].closed.is_set() and overlay._orders is None:
            break
        time.sleep(0.03)
    overlay.point(5, 5)
    assert len(screens) == 2 and not screens[1].closed.is_set()
    overlay.hide()


def test_a_screen_that_fails_holds_nothing_up():
    def broken(): raise OSError("no screen")
    overlay = Overlay(lambda: "Sam", broken)
    started = time.monotonic()
    overlay.point(1, 1)
    overlay.point(1, 1)
    overlay.hide()
    assert time.monotonic() - started < 2


def test_the_pictures():
    edges = edge_pictures(200, 120, 26)
    assert all(len(pixels) == width * height * 4 for _, _, width, height, pixels in edges)
    assert sum(width * height for _, _, width, height, _ in edges) == 200 * 120 - (200 - 52) * (120 - 52)
    top, bottom, left, right = (edge[4] for edge in edges)
    assert top[3] == bottom[-1] == left[3] == right[-1] > 200  # strong at the edge
    width, height, pictures = pointer_pictures(1.0, (3, 2, bytes([0, 255, 0, 0, 255, 0])))
    assert len(pictures) == RIPPLE_FRAMES + 1 and {len(picture) for picture in pictures} == {width * height * 4}
    for picture in pictures:  # Windows wants colors already multiplied by alpha
        assert all(max(picture[i : i + 3]) <= picture[i + 3] + 1 for i in range(0, len(picture), 4))
    assert glide((0, 0), (10, 20), 0) == (0, 0) and glide((0, 0), (10, 20), 1) == (10, 20)


@pytest.mark.skipif(sys.platform != "win32", reason="the real windows")
def test_the_real_windows_let_clicks_through_and_go_away():
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    user32.WindowFromPoint.restype = user32.GetForegroundWindow.restype = wintypes.HWND
    user32.WindowFromPoint.argtypes = (wintypes.POINT,)
    before = user32.GetForegroundWindow()

    def ours():
        found = []
        callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def each(handle, _data):
            name = ctypes.create_unicode_buffer(80)
            user32.GetClassNameW(wintypes.HWND(handle), name, 80)
            if name.value.startswith("AxiomAssistOverlay"):
                found.append(handle)
            return True

        user32.EnumWindows(callback(each), 0)
        return found

    under = user32.WindowFromPoint(wintypes.POINT(200, 200))
    overlay = Overlay(lambda: "Sam")
    overlay.point(200, 200, click=True)
    windows = ours()
    assert len(windows) == 5  # four edges and the pointer
    assert all(user32.IsWindowVisible(wintypes.HWND(handle)) for handle in windows)
    assert user32.WindowFromPoint(wintypes.POINT(200, 200)) == under and user32.WindowFromPoint(wintypes.POINT(2, 200)) not in windows
    assert user32.GetForegroundWindow() == before
    overlay.point(260, 240, covered=True)
    overlay.hide()
    for _ in range(100):
        if not ours():
            break
        time.sleep(0.03)
    assert ours() == []
