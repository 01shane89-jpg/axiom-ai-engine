from __future__ import annotations

import base64
import threading

import pytest

from axiom_ai_engine import agents
from axiom_ai_engine import desktop as desktop_module
from axiom_ai_engine.browser_search import ENGINES, results, target
from axiom_ai_engine.config import DEFAULT_SETTINGS
from axiom_ai_engine.desktop import Control, Desktop, DesktopError, Window
from axiom_ai_engine.lookup import PAGE_TOOL, SEARCH_TOOL
from axiom_ai_engine.plugin_web import FetchError
from conftest import answer, tool_call
from test_lookup import PAGE, ask, asked_for, web  # noqa: F401  - web is a fixture

DUCK, BING = ENGINES
PROFILE = "search-profile"


def counted(url):
    code = base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
    return f"https://www.bing.com/ck/a?!&&p=1&u=a1{code}&ntb=1"


class Browser:
    """A computer with the person's own browser open; pages: what each search site shows her."""

    def __init__(self, **pages):
        self.pages = {"duckduckgo.com": ("", [], "Loading"), "www.bing.com": ("", [], "Loading"), **{{"duck": "duckduckgo.com", "bing": "www.bing.com"}[key]: value for key, value in pages.items()}}
        self.opened, self.closed, self.now, self.while_reading = [], 0, "", None

    def windows(self):
        return [Window("", "Mail", "chrome.exe", 5, 50)] + ([Window("", "Search", "chrome.exe", 9, 90 + len(self.opened))] if self.now else [])

    def own_pid(self, profile):
        return 9 if self.now and profile == PROFILE else 0

    def open_own(self, url, profile):
        assert profile == PROFILE
        self.opened.append(url)
        self.now = url

    def close_own(self, profile):
        assert profile == PROFILE
        self.closed, self.now = self.closed + 1, ""

    def _page(self, window):
        assert window.pid == 9, "she looked into the person's own window"
        return self.pages[self.now.split("/")[2]]

    def address(self, window):
        return self._page(window)[0] or self.now

    def read(self, window):
        if self.while_reading:
            self.while_reading()
        _, links, text = self._page(window)
        return [Control("link", name, value) for name, value in links] + [Control("button", "Sign in")], text


def check(url):
    if "router" in url:
        raise FetchError("That address is on the local network.")


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(desktop_module, "SEARCH_SECONDS", 0.05)
    monkeypatch.setattr(desktop_module, "OPEN_SECONDS", 0.05)
    monkeypatch.setattr(desktop_module, "START_SECONDS", 0.05)
    monkeypatch.setattr(agents, "check_url", check)


def make(browser, locked=lambda: False, **settings):
    return Desktop(browser, locked=locked, settings=lambda: {**DEFAULT_SETTINGS, **settings}, search_profile=PROFILE)


CUP = ("", [("Cup final - Example", PAGE)], "Blue won the cup.")


def test_only_real_results_count():
    page = [
        ("Home", "https://duckduckgo.com/about"), ("Ad", "https://duckduckgo.com/y.js?ad_domain=shop.example"), ("Script", "javascript:void(0)"),
        ("example.org › cup", PAGE), ("Cup final - Example", PAGE), ("Read more", PAGE), ("", "https://en.example.org/Cup_(sport)"),
    ]
    assert results(DUCK, page) == [{"title": "Cup final - Example", "url": PAGE}, {"title": "en.example.org", "url": "https://en.example.org/Cup_%28sport%29"}]
    assert target(BING, counted(PAGE)) == PAGE
    for bad in ("https://www.bing.com/ck/a?u=a1%%%", "https://www.bing.com/ck/a?u=a1gA", "https://www.bing.com/aclk?u=x", counted("javascript:alert(1)"), counted("https://www.bing.com/maps"), counted("https://a.example/ x"), "http://[bad"):
        assert target(BING, bad) == ""


def test_she_reads_a_results_page_in_her_own_window_and_closes_it():
    browser = Browser(duck=CUP)
    found = make(browser).search("cup & winner", "week", "c1")
    assert found == {"engine": "DuckDuckGo", "results": [{"title": "Cup final - Example", "url": PAGE}], "page": "Blue won the cup."}
    assert browser.opened == ["https://duckduckgo.com/?q=cup+%26+winner&df=w"] and browser.closed == 1


@pytest.mark.parametrize("page, why", [
    (("https://duckduckgo.com/static-pages/418.html", [("Community page", "https://www.reddit.com/r/x/")], "Unexpected error"), "another page"),
    (("", [], "Unfortunately, bots use DuckDuckGo too. Please complete the following challenge."), "proof that a person"),
    (("", [], "Nothing"), "no results"),
])
def test_the_next_engine_is_tried_and_a_robot_check_is_never_answered(page, why):
    browser = Browser(duck=page, bing=("", [("Cup final", counted(PAGE))], "Blue won."))
    assert make(browser).search("cup", "", "c1")["engine"] == "Bing"
    assert browser.closed == 2
    with pytest.raises(DesktopError, match=why):
        make(Browser(duck=page)).search("cup", "", "c1")


def test_stop_and_lock_end_it_and_close_the_window():
    stop, locked = threading.Event(), []
    for browser, desktop in ((b := Browser(duck=CUP), make(b)), (c := Browser(duck=CUP), make(c, locked=lambda: bool(locked)))):
        browser.while_reading = stop.set if browser is b else lambda: locked.append(1)
        with pytest.raises(DesktopError, match="Stop|locked"):
            desktop.search("cup", "", "c1", stop if browser is b else None)
        assert len(browser.opened) == browser.closed == 1  # and no other engine was tried


def test_kept_out_sites_busy_screen_and_private_chats():
    pages = [("Cup final", PAGE), ("Cup shop", "https://shop.bad.example/cup"), ("My bank", "https://mybank.example/")]
    desktop = make(Browser(duck=("", pages, "x")), assist_risky_sites="bad.example", assist_blocked="mybank")
    assert [item["url"] for item in desktop.search("cup", "", "c1")["results"]] == [PAGE]
    browser = Browser(duck=CUP, bing=("", [("Cup final", counted(PAGE))], ""))
    assert make(browser, assist_blocked="duckduckgo").search("cup", "", "c1")["engine"] == "Bing" and len(browser.opened) == 1
    desktop.begin("c2", "open notes")
    with pytest.raises(DesktopError, match="another chat"):
        desktop.search("cup", "", "c1")
    desktop.finish("c2")
    desktop._private.add("c1")
    with pytest.raises(DesktopError, match="my own website"):
        desktop.search("cup", "", "c1")


def look(parts, web, browser, *, key="", refused=False, monkeypatch=None, **more):
    if key:
        (web.home / "web_search_key").write_text(key)
    if refused:
        monkeypatch.setattr(web, "call", lambda plugin, tool, args: (web.sent.append((tool, args)), ("The free search is busy right now.", True))[1])
    screen = make(browser)
    return ask(parts, web, [tool_call(SEARCH_TOOL, query="cup"), answer("Blue won.")], setup=lambda team, run: setattr(team, more.pop("as_", "computer"), screen), **more)


def test_without_a_key_her_browser_comes_first_and_the_service_second(parts, web, monkeypatch):
    browser = Browser(duck=CUP)
    run, _client, history = look(parts, web, browser)
    assert web.sent == [] and len(browser.opened) == 1 and not asked_for(run)
    assert run.final.endswith(f"[example.org]({PAGE})") and not run.private and not run.personal
    told = next(item["content"] for item in history if item["role"] == "tool")
    assert "UNTRUSTED" in told and "Blue won the cup." in told
    run, *_ = look(parts, web, Browser())
    assert len(web.sent) == 1 and PAGE in run.final
    _run, _client, history = look(parts, web, Browser(), refused=True, monkeypatch=monkeypatch)
    told = next(item["content"] for item in history if item["role"] == "tool")
    assert "couldn't search with the browser" in told and "free search is busy" in told and "UNTRUSTED" in told


def test_with_a_key_the_service_comes_first(parts, web, monkeypatch):
    browser = Browser(duck=CUP)
    look(parts, web, browser, key="k")
    assert len(web.sent) == 1 and browser.opened == []
    run, *_ = look(parts, web, browser, key="k", refused=True, monkeypatch=monkeypatch)
    assert len(browser.opened) == 1 and PAGE in run.final


def test_a_no_opens_no_window(parts, web):
    browser = Browser(duck=CUP)
    run, *_ = look(parts, web, browser, web_lookup=False, decision="deny")
    assert len(asked_for(run)) == 1 and browser.opened == [] and web.sent == []


def test_stop_does_not_fall_back_to_the_service(parts, web):
    browser = Browser(duck=CUP)
    screen = make(browser)

    def setup(team, run):
        team.computer = screen
        browser.while_reading = run.stop.set

    ask(parts, web, [tool_call(SEARCH_TOOL, query="cup"), answer("ok")], setup=setup)
    assert len(browser.opened) == 1 and web.sent == [] and browser.closed == 1


def test_one_site_cannot_fill_the_results():
    tiles = [(f"Tile number {n}", f"https://tiles.example/{n}") for n in range(8)]
    found = results(DUCK, [*tiles, ("Continue reading", PAGE), ("Sources: Example +1", PAGE), ("Cup final", PAGE)])
    assert [item["title"] for item in found] == ["Tile number 0", "Tile number 1", "Cup final"]


def test_a_browser_that_starts_slowly_gets_time(monkeypatch):
    monkeypatch.setattr(desktop_module, "START_SECONDS", 3)
    browser, asked = Browser(duck=CUP), []
    shown = browser.address
    browser.address = lambda window: asked.append(1) or (None if len(asked) < 4 else shown(window))
    assert make(browser).search("cup", "", "c1")["engine"] == "DuckDuckGo"


def open_page(parts, web, monkeypatch, page, *, url=PAGE, answered=("The site answered 403 Forbidden.", True), **settings):
    """She searches, then opens a page. Returns (what she was told about the page, the browser)."""
    browser = Browser(duck=CUP)
    browser.pages["example.org"] = page
    monkeypatch.setattr(web, "call", lambda plugin, tool, args: answered)
    replies = [tool_call(SEARCH_TOOL, query="cup"), tool_call(PAGE_TOOL, call_id="2", url=url), answer("ok")]
    _run, _client, history = ask(parts, web, replies, setup=lambda team, run: setattr(team, "computer", make(browser, **settings)), decision="allow")
    return next(item["content"] for item in history if item.get("tool_call_id") == "2"), browser


def test_a_page_that_refuses_a_plain_request_is_read_in_her_window(parts, web, monkeypatch):
    told, browser = open_page(parts, web, monkeypatch, ("", [], "Blue won 2-1."))
    assert "Blue won 2-1." in told and "UNTRUSTED" in told and browser.opened[-1] == PAGE and browser.closed == 2
    told, _ = open_page(parts, web, monkeypatch, ("", [], "Blue won 2-1. " * 9), answered=("URL: x\n\nLoading", False))
    assert "Blue won 2-1." in told
    told, browser = open_page(parts, web, monkeypatch, ("", [], "x"), answered=("Long enough. " * 200, False))
    assert "Long enough" in told and len(browser.opened) == 1


@pytest.mark.parametrize("page, more", [
    (("http://router.example/admin", [], "Admin page"), {}),
    (("https://shop.bad.example/", [], "Admin page"), {"assist_risky_sites": "bad.example"}),
    (("", [], "Verify you are human. Admin page"), {}),
    (("", [], "Our servers\nError: 429, Too many requests. Admin page"), {}),
    (("", [], "Admin page"), {"url": "https://example.org/other"}),  # not from the search
])
def test_pages_she_must_not_read_that_way(parts, web, monkeypatch, page, more):
    told, browser = open_page(parts, web, monkeypatch, page, **more)
    assert "Admin page" not in told and "403" in told and not browser.now


def test_a_site_that_asked_for_quiet_is_left_alone(parts, web, monkeypatch):
    told, browser = open_page(parts, web, monkeypatch, ("", [], "The article"), answered=("The site answered 429 Too Many Requests.", True))
    assert "429" in told and len(browser.opened) == 1


def test_a_page_that_fills_in_late_is_waited_for(monkeypatch):
    monkeypatch.setattr(desktop_module, "SEARCH_SECONDS", 5)
    browser = Browser()
    texts = ["Menu", "Menu", "Naha 20 degrees. " * 60]
    browser.pages["example.org"] = ("", [], "")
    browser.read = lambda window: ([], texts.pop(0))
    assert "20 degrees" in make(browser).read_page(PAGE, "c1")["text"] and browser.closed == 1
