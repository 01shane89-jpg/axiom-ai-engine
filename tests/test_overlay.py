"""The glow and her pointer: when they show, where the pointer goes, and that they never
get in the way."""

import ctypes
import sys
import threading
import time
import zlib

import pytest

from axiom_ai_engine.desktop import DesktopError
from axiom_ai_engine.companion import Clip, Companion
from axiom_ai_engine.desktop_windows import text_box
from axiom_ai_engine.overlay import HER, RIPPLE_FRAMES, UNDER_MOUSE, Overlay, cut, edge_pictures, floating, glide, pointer_pictures, stand
from test_desktop import make, numbers


class Shown:
    def __init__(self): self.done, self.said, self.marks, self.told, self.side = [], [], [], [], None
    def show(self): self.done.append("show")
    def hide(self): self.done.append("hide")
    def point(self, x, y, *, click=False, covered=False, window=None, wait=True): self.done.append((x, y, click, covered))
    def say(self, text, busy=True): self.said.append((text, busy))
    def mark(self, area): self.marks.append(area)
    def home(self, side): self.side = side; return True
    def tell(self, text): self.told.append(text)
    def leave(self): self.side = None


def with_overlay(decision="allow", **settings):
    backend, ask, desktop, do = make(decision, **settings)
    desktop._overlay = shown = Shown()
    places = {"Bold": (10, 20, False), "Delete note": (30, 40, True), None: (500, 400, False)}
    backend.spot = lambda window, control: places.get(control and control.name)
    backend.frame = lambda window: (0, 0, 1000, 800)
    backend.text_area = lambda window, chars: (100, 100, 900, 700)
    return backend, ask, desktop, do, shown


def test_the_pointer_goes_to_each_thing_before_it_is_used():
    backend, _, desktop, do, shown = with_overlay()
    desktop.begin("c1", "notes")
    desktop.front("what does this say")
    # Asked about the page in front, she is seen looking at it.
    assert shown.done == ["show", (500, 400, False, False)] and shown.said[-1][0] == "Read this, thinking it over"
    shown.done.clear()
    desktop.front("what is the capital of France")
    assert shown.done == []  # and not when she doesn't look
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
    def __init__(self, moves=True): self.log, self.moves, self.closed, self.at_mouse = [], moves, threading.Event(), (-1, -1)
    def rest(self): self.log.append(("rest",))
    def at_home(self, at): self.log.append(("at_home", at))
    def room(self): return 0, 0, 1600, 1000
    def sized(self, length): return length
    def mouse(self): return self.at_mouse
    def mark(self, area): self.log.append(("mark", area))
    def figure(self, at, clip, frame, alpha): self.log.append(("figure", at, frame[0], alpha))
    def caption(self, middle, text): self.log.append(("caption", middle, text))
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


def test_what_she_was_given_is_outlined_and_the_steps_are_her_real_ones():
    backend, _, _, do, shown = with_overlay()
    ids = numbers(do("read_window")[0])
    assert shown.marks == [(100, 100, 900, 700)]
    assert [text for text, _ in shown.said] == ["Taking in this window", "Read this, thinking it over"]
    shown.said.clear()
    do("press", control=ids["Delete note"])
    assert shown.said == [("Clicking", True), ("Waiting for your OK", False), ("Thank you, going on", True), ("Clicked “Delete note” in Notes", True)]
    backend.spot = lambda window, control: (5, 5, True)  # behind another window: no outline over that one
    do("read_window")
    assert len(shown.marks) == 1


def test_the_outline_holds_only_text_she_got():
    frame = (0, 0, 1000, 800)
    lines = [(100, (50, 100 + 40 * n, 600, 30)) for n in range(10)]
    assert text_box(lines, 10_000, frame) == (50, 100, 650, 490)
    assert text_box(lines, 250, frame) == (50, 100, 650, 170)  # two lines fit
    assert text_box([(5000, (0, 0, 900, 700))], 2500, frame) is None  # part of one long text: can't tell where
    assert text_box([(10, ()), (10, (-50, -50, 100, 100))], 2500, frame) == (0, 0, 50, 50)
    assert text_box([], 2500, frame) is None


def test_she_stands_beside_the_window_and_not_on_what_she_works_on():
    screen, size = (0, 0, 1600, 1000), (130, 230)
    assert stand((400, 100, 1200, 900), screen, size, (800, 500), "left") == (270, 385)
    assert stand((400, 100, 1200, 900), screen, size, (800, 500), "right") == (1200, 385)
    assert stand((0, 0, 1600, 1000), screen, size, (800, 990), "left", 34) == (0, 736)  # full screen: inside its edge
    assert stand((0, 0, 1600, 1000), screen, size, (60, 500), "left")[0] == 1470  # not over the button she presses


def clips(): return {name: Clip(130, 230, 12, [b""] * 24) for name in ("idle", "work")}


def until(check):
    for _ in range(150):
        if check():
            return True
        time.sleep(0.02)
    return False


def test_she_comes_along_while_she_works_and_fades_under_the_mouse():
    screen = FakeScreen()
    overlay = Overlay(lambda: "Sam", lambda: screen, clips)
    overlay.point(800, 500, window=(400, 100, 1200, 900))
    overlay.say("Clicking")
    assert until(lambda: ("figure", (270, 385), "work", HER) in screen.log and ("caption", (335, 615), "Clicking") in screen.log)
    screen.at_mouse = (300, 400)
    assert until(lambda: screen.log[-1] and ("figure", (270, 385), "work", UNDER_MOUSE) in screen.log)
    overlay.say("Waiting for your OK", busy=False)
    assert until(lambda: ("figure", (270, 385), "idle", UNDER_MOUSE) in screen.log)
    overlay.hide()
    assert screen.closed.wait(3)


def test_in_assist_mode_she_stays_with_her_words_and_goes_when_locked():
    screen, allowed = FakeScreen(), [True]
    overlay = Overlay(lambda: "Sam", lambda: screen, clips, allowed=lambda: allowed[0])
    assert overlay.home("right")
    overlay.tell("Here is the answer.")
    home = (1600 - 187 - 65, 1000 - 74 - 190 - 230)
    assert until(lambda: ("figure", home, "idle", HER) in screen.log and ("caption", (home[0] + 65, home[1] + 230), "Here is the answer.") in screen.log)
    assert not any(step[0] in ("glow", "pointer") for step in screen.log)  # only she is there
    overlay.point(800, 500, window=(400, 100, 1200, 900))
    assert until(lambda: any(step[:2] == ("figure", (270, 385)) for step in screen.log))
    overlay.hide()  # done: back to her place, still there
    screen.log.clear()
    assert until(lambda: ("figure", home, "idle", HER) in screen.log) and not screen.closed.is_set()
    allowed[0] = False
    assert screen.closed.wait(3)
    assert not overlay.home("right")
    assert not Overlay(lambda: "Sam", lambda: screen).home("right")  # no clips of her


def test_she_goes_with_the_assist_window(monkeypatch):
    monkeypatch.setattr("axiom_ai_engine.overlay.HOME_SECONDS", 0.6)
    screen = FakeScreen()
    overlay = Overlay(lambda: "Sam", lambda: screen, clips)
    overlay.home("left")
    assert screen.closed.wait(4)  # nobody said again that the window is there
    screens = []
    overlay = Overlay(lambda: "Sam", lambda: screens.append(FakeScreen()) or screens[-1], clips)
    overlay.home("left")
    overlay.leave()
    assert until(lambda: screens and screens[0].closed.is_set())


def test_staying_follows_the_settings_and_the_lock():
    _, _, desktop, _, shown = with_overlay()
    assert desktop.stay(True, "Hello") and shown.side == "right" and shown.told == ["Hello"]
    assert not desktop.stay(False) and shown.side is None
    for off in ({"assist_show": False}, {"assist_show_her": False}):
        assert not with_overlay(**off)[2].stay(True)
    desktop.locked = lambda: True
    assert not desktop.stay(True, "Hello") and shown.told == ["Hello"]


def test_her_words_have_nothing_behind_them():
    pixels = floating(bytes([0, 200, 255, 0]), bytes([0, 0, 255, 0]))
    assert pixels == bytes(4) + bytes([0, 0, 0, 200]) + bytes([255] * 4) + bytes(4)
    assert cut("a  b\nc", 10) == "a b c" and len(cut("word " * 200, 54)) <= 54


def test_her_cut_out_is_kept_checked_and_made_again_when_the_clip_changes(tmp_path):
    (tmp_path / "clips").mkdir()
    clip = tmp_path / "clips" / "idle.mp4"
    clip.write_bytes(b"one")
    companion = Companion(tmp_path)
    (wanted,) = companion.missing(4)
    frames = bytes(range(48)) + bytes(48)
    companion.save("idle", wanted["key"], 3, 4, 12, frames)
    assert companion.missing(4) == [] and companion.missing(5) != []  # another screen scale
    kept = companion.clips()["idle"]
    assert (kept.width, kept.height, len(kept), kept.frame(0) + kept.frame(1)) == (3, 4, 2, frames)
    for bad in (("idle", "x", 3, 4, 12, frames), ("../idle", wanted["key"], 3, 4, 12, frames), ("idle", wanted["key"], 3, 4, 12, frames[:-1]), ("idle", wanted["key"], 9999, 4, 12, frames), ("idle", wanted["key"], 3, 4, 12, bytes(48 * 65))):
        with pytest.raises(ValueError):
            companion.save(*bad)
    data = (tmp_path / "companion" / "idle.bin").read_bytes()
    (tmp_path / "companion" / "idle.bin").write_bytes(data[:-3])
    assert Companion(tmp_path).clips() == {}  # damaged: she isn't shown
    clip.write_bytes(b"another")
    assert companion.clips() == {} and companion.missing(4)[0]["key"] != wanted["key"]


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

    def focus_kept():
        now = user32.GetForegroundWindow()
        if now == before:
            return True
        name = ctypes.create_unicode_buffer(80)
        user32.GetClassNameW(wintypes.HWND(now), name, 80)
        # A build machine can start with no window in front, and one of its own may come up meanwhile. Ours never may.
        assert before is None and not name.value.startswith("AxiomAssistOverlay"), f"{name.value!r} took the focus from {before}"
        return True

    under = user32.WindowFromPoint(wintypes.POINT(200, 200))
    overlay = Overlay(lambda: "Sam")
    overlay.point(200, 200, click=True)
    windows = ours()
    assert len(windows) == 5  # four edges and the pointer
    assert all(user32.IsWindowVisible(wintypes.HWND(handle)) for handle in windows)
    assert user32.WindowFromPoint(wintypes.POINT(200, 200)) == under and user32.WindowFromPoint(wintypes.POINT(2, 200)) not in windows
    assert focus_kept()
    overlay.point(260, 240, covered=True)
    overlay.hide()
    for _ in range(100):
        if not ours():
            break
        time.sleep(0.03)
    assert ours() == []
    # She herself, her words and the outline: also only pictures.
    size = 60 * 90
    figure = {"idle": Clip(60, 90, 12, [zlib.compress(bytes([200, 100, 0, 200]) * size)])}
    overlay = Overlay(lambda: "Sam", None, lambda: figure)
    assert overlay.home("right")
    overlay.tell("These words float under her & stay readable, over two lines at the least I would think.")
    assert until(lambda: len(ours()) == 2)
    overlay.point(300, 300, window=(200, 200, 700, 600))
    overlay.mark((250, 250, 500, 400))
    assert until(lambda: len(ours()) == 11)  # four edges, the pointer, four lines, she and her words
    assert user32.WindowFromPoint(wintypes.POINT(251, 246)) not in ours()
    assert focus_kept()
    overlay.hide()
    assert until(lambda: len(ours()) == 2)
    overlay.leave()
    for _ in range(100):
        if not ours():
            break
        time.sleep(0.03)
    assert ours() == []
