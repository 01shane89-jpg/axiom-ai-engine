"""Reads and works the page that shows in the sealed browser. Runs INSIDE that machine.

sealed_vm.py sends this file and one job over the encrypted link, for one step at a time. It
talks to the browser's own debugging port, which only that machine itself can reach, and prints
one line of JSON. A page is parsed in there and never on Windows; the app treats what comes back
as untrusted text. Standard library only, because the machine has nothing else.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import socket
import struct
import time
from typing import Any
from urllib.parse import quote

SHOWN = 90
FOUND = 400  # the most controls looked at on one page
TEXT = 2500
START_SECONDS = 60  # the browser starts a little after the machine
LOAD_SECONDS = 15

# Runs in a world of its own next to the page, so the page's scripts can't change how it is read.
LOOK = r"""
(() => {
  const clean = (text) => String(text || "").replace(/\s+/g, " ").trim();
  const shows = (el) => el.checkVisibility({ opacityProperty: true, visibilityProperty: true }) && el.getClientRects().length > 0;
  const kinds = { a: "link", button: "button", summary: "button", select: "drop-down", textarea: "box" };
  const roles = { button: "button", link: "link", checkbox: "checkbox", radio: "option", switch: "checkbox", tab: "tab", menuitem: "menu item", option: "list item", textbox: "box", searchbox: "box", combobox: "box" };
  const kindOf = (el) => {
    const tag = el.tagName.toLowerCase();
    if (tag === "input") {
      const type = el.type;
      return ["button", "submit", "reset", "image", "file", "color"].includes(type) ? "button" : type === "checkbox" ? "checkbox" : type === "radio" ? "option" : "box";
    }
    return kinds[tag] || (el.isContentEditable ? "box" : roles[el.getAttribute("role")]) || "button";
  };
  const nameOf = (el) => {
    const by = clean((el.getAttribute("aria-labelledby") || "").split(/\s+/).map((id) => id && document.getElementById(id)?.innerText).filter(Boolean).join(" "));
    const button = el.tagName === "INPUT" && kindOf(el) === "button";
    return clean(by || el.getAttribute("aria-label") || (el.labels && clean([...el.labels].map((label) => label.innerText).join(" "))) ||
      (button ? el.value || el.alt || el.type : "") || (kindOf(el) === "box" || el.tagName === "SELECT" ? el.placeholder || el.name : el.innerText) ||
      el.title || el.querySelector("img[alt]")?.alt).slice(0, 300);
  };
  const picker = "a[href],button,summary,select,textarea,input:not([type=hidden]),[contenteditable=''],[contenteditable=true],[onclick]," + Object.keys(roles).map((role) => `[role=${role}]`).join(",");
  const items = [], seen = {};
  for (const el of document.querySelectorAll(picker)) {
    if (items.length >= FOUND) break;
    if (!shows(el)) continue;
    const kind = kindOf(el), name = nameOf(el), password = el.type === "password";
    const link = kind === "link" ? String(el.href || "").slice(0, 2000) : "";
    const same = JSON.stringify([kind, name, link]);
    seen[same] = (seen[same] || 0) + 1;
    const box = el.getBoundingClientRect();
    items.push({ el, kind, name, link, nth: seen[same], password, enabled: !(el.disabled || el.getAttribute("aria-disabled") === "true"),
      value: password ? "" : clean(el.type === "checkbox" || el.type === "radio" ? (el.checked ? "on" : "off")
        : el.tagName === "SELECT" ? `${el.selectedOptions[0]?.text || ""} (choices: ${[...el.options].slice(0, 30).map((one) => one.text).join(", ")})`
        : kind === "box" ? el.value ?? el.innerText : "").slice(0, 600),
      onscreen: box.bottom > 0 && box.top < innerHeight, below: box.bottom > 0 });
  }
  const words = (limit, all) => {
    // What shows from the top of the window downwards, as far as it fits.
    const walk = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_TEXT);
    // Menus and contents lists would use up the room for the article; their links are in the controls.
    const aside = document.querySelector("main,article,[role=main]") ? "nav,aside,footer,[role=navigation],[role=contentinfo]" : "";
    let text = "", last = null;
    while (text.length < limit && walk.nextNode()) {
      const node = walk.currentNode, el = node.parentElement, words = clean(node.data);
      if (!words || !el || /^(script|style|noscript|template|textarea)$/i.test(el.tagName) || aside && el.closest(aside) || !shows(el)) continue;
      const range = document.createRange();
      range.selectNodeContents(node);
      if (!all && range.getBoundingClientRect().bottom <= 0) continue;
      let block = el;
      while (block.parentElement && getComputedStyle(block).display.startsWith("inline")) block = block.parentElement;
      text += (last === null ? "" : last === block ? " " : "\n") + words;
      last = block;
    }
    return text.slice(0, limit);
  };
  const pick = (want) => items.find((item) => item.kind === want.kind && item.name === want.name && item.link === want.link && item.nth === want.nth);
  return { items, words, pick };
})()
""".replace("FOUND", str(FOUND))


# Why a step didn't happen. Only the short word leaves the machine; the app looks up the words
# here, so nothing in there can put words in the app's mouth.
PROBLEMS = {
    "silent": "The sealed browser didn't answer. Read it again before trying anything twice.",
    "unreadable": "I couldn't read this page. Try again in a moment.",
    "gone": "The page changed since I read it. Read it again.",
    "password": "That is a password box, or the cursor is in one. Only the person types passwords.",
    "off": "That is greyed out right now.",
    "file": "That picks a file, and there are no files in the sealed browser.",
    "covered": "Something on the page covers it, like a notice. Close that first.",
    "no_back": "There is no page to go back to.",
    "choices": "That is a list of choices. Use type_text with the words of one choice.",
    "no_choice": "That isn't one of the choices.",
    "no_cursor": "I couldn't put the cursor in that box.",
    "no_tab": "That tab is gone. Read the sealed browser again.",
    "no_page": "No page is open in the sealed browser.",
    "other_page": "Another page shows now. Read the sealed browser again.",
}


class Refused(Exception):
    """A step that didn't happen: one of PROBLEMS."""


class Browser:
    """One conversation with the browser, over its debugging port (a WebSocket)."""

    def __init__(self, port: int) -> None:
        self.port, self.number, self.closed_box, self.loading = port, 0, "", False

    def ask(self, path: str, method: str = "GET") -> bytes:
        link = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            link.request(method, path)
            return link.getresponse().read()
        finally:
            link.close()

    def tabs(self) -> list[dict[str, Any]]:
        """Last used first."""
        return [tab for tab in json.loads(self.ask("/json/list")) if tab.get("type") == "page" and not str(tab.get("url")).startswith(("devtools://", "chrome-extension://"))]

    def join(self, tab: dict[str, Any]) -> None:
        self.tab, self.loading = tab["id"], False
        self.wire = socket.create_connection(("127.0.0.1", self.port), timeout=20)
        key = base64.b64encode(os.urandom(16)).decode()
        self.wire.sendall(f"GET /devtools/page/{tab['id']} HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
        self.stream = self.wire.makefile("rb")
        if b" 101 " not in self.stream.readline():
            raise Refused("silent")
        while self.stream.readline().strip():
            pass

    def leave(self) -> None:
        self.stream.close()
        self.wire.close()

    def _send(self, data: bytes) -> None:
        mask, size = os.urandom(4), len(data)
        head = struct.pack("!BB", 0x81, 0x80 | size) if size < 126 else struct.pack("!BBH", 0x81, 0xFE, size) if size < 65536 else struct.pack("!BBQ", 0x81, 0xFF, size)
        self.wire.sendall(head + mask + bytes(byte ^ mask[at % 4] for at, byte in enumerate(data)))

    def _next(self) -> dict[str, Any]:
        data = b""
        while True:
            first, size = self.stream.read(2)
            size &= 0x7F
            if size > 125:
                size = int.from_bytes(self.stream.read(2 if size == 126 else 8), "big")
            part = self.stream.read(size)
            if first & 0x0F < 3:  # not a ping or a goodbye
                data += part
                if first & 0x80:
                    return json.loads(data)

    def do(self, method: str, **params: Any) -> dict[str, Any]:
        self.number += 1
        mine = self.number
        self._send(json.dumps({"id": mine, "method": method, "params": params}).encode())
        while True:
            told = self._next()
            if told.get("method") == "Page.javascriptDialogOpening":
                # A message box holds up everything else. "Cancel" is the harmless answer.
                self.closed_box = str(told["params"].get("message"))[:300]
                self.number += 1
                self._send(json.dumps({"id": self.number, "method": "Page.handleJavaScriptDialog", "params": {"accept": False}}).encode())
            elif told.get("method") in ("Page.frameRequestedNavigation", "Page.frameStartedLoading", "Page.frameStoppedLoading"):
                if told["params"].get("frameId") == self.tab:  # the page itself, not something inside it
                    self.loading = told["method"] != "Page.frameStoppedLoading"
            elif told.get("id") == mine:
                if "error" in told:
                    raise Refused("silent")
                return told["result"]

    def look(self, code: str) -> Any:
        """Run code next to the page, with what LOOK found as `page`."""
        frame = self.do("Page.getFrameTree")["frameTree"]["frame"]["id"]
        world = self.do("Page.createIsolatedWorld", frameId=frame, worldName="sealed-reader")["executionContextId"]
        told = self.do("Runtime.evaluate", contextId=world, returnByValue=True, expression=f"(() => {{ const page = {LOOK}; {code} }})()")
        if "exceptionDetails" in told:
            raise Refused("unreadable")
        return told["result"].get("value")

    def settle(self) -> None:
        """Wait for what was just done to show: a page that is still coming in, or a new tab.
        A slow page is left to load after LOAD_SECONDS; reading it then gives what is there."""
        time.sleep(0.4)
        deadline = time.monotonic() + LOAD_SECONDS
        while time.monotonic() < deadline:
            front = self.tabs()
            if front and front[0]["id"] != self.tab:
                self.leave()
                self.join(front[0])
                self.do("Page.enable")
            try:
                shows = self.do("Runtime.evaluate", expression="document.readyState + ' ' + location.href", returnByValue=True)["result"].get("value")
                if not self.loading and str(shows).startswith("complete ") and shows != "complete about:blank":
                    return
            except Refused:
                pass  # between two pages
            time.sleep(0.2)


KEYS = {
    "enter": ("Enter", 13), "tab": ("Tab", 9), "esc": ("Escape", 27), "space": (" ", 32), "backspace": ("Backspace", 8), "delete": ("Delete", 46),
    "up": ("ArrowUp", 38), "down": ("ArrowDown", 40), "left": ("ArrowLeft", 37), "right": ("ArrowRight", 39),
    "pageup": ("PageUp", 33), "pagedown": ("PageDown", 34), "home": ("Home", 36), "end": ("End", 35),
}


def read(browser: Browser, job: dict[str, Any], tabs: list[dict[str, Any]]) -> dict[str, Any]:
    find = json.dumps(str(job.get("find") or "").lower())
    page = browser.look(f"""
      const find = {find}, rows = page.items.filter((item) => find ? (item.name + " " + item.kind).toLowerCase().includes(find) : item.below);
      return {{ title: document.title.slice(0, 300), url: location.href.slice(0, 2000), text: page.words({TEXT}, false),
        more: Math.max(0, rows.length - {SHOWN}), controls: rows.slice(0, {SHOWN}).map(({{ el, onscreen, below, ...rest }}) => rest),
        below: Math.max(0, Math.round((document.documentElement.scrollHeight - innerHeight - scrollY) / innerHeight * 10) / 10) }};""")
    history = browser.do("Page.getNavigationHistory")
    page["back"] = history["currentIndex"] > 0 and str(history["entries"][history["currentIndex"] - 1]["url"]).startswith("http")
    page["tabs"] = [{"id": tab["id"], "title": str(tab.get("title"))[:120]} for tab in tabs[1:] if str(tab.get("url")).startswith("http")][:8]
    return page


def place(browser: Browser, want: dict[str, Any]) -> dict[str, Any]:
    """Where a control is now, after checking that it is still the same one and on top."""
    spot = browser.look(f"""
      const item = page.pick({json.dumps(want)});
      if (!item) return {{ gone: true }};
      if (item.password || !item.enabled) return {{ password: item.password, off: !item.enabled }};
      item.el.scrollIntoView({{ block: "center", inline: "center", behavior: "instant" }});
      const box = [...item.el.getClientRects()].find((one) => one.width > 0 && one.height > 0) || item.el.getBoundingClientRect();
      const x = box.x + box.width / 2, y = box.y + box.height / 2;
      let top = document.elementFromPoint(x, y);
      while (top?.shadowRoot) {{ const inner = top.shadowRoot.elementFromPoint(x, y); if (!inner || inner === top) break; top = inner; }}
      const mine = top && (item.el.contains(top) || top.contains(item.el) && !/^(body|html)$/i.test(top.tagName) || [...(item.el.labels || [])].some((label) => label.contains(top)));
      return {{ x, y, covered: !mine, choice: item.el.tagName === "SELECT", file: item.el.type === "file" }};""")
    if spot.get("gone"):
        raise Refused("gone")
    if spot.get("password"):
        raise Refused("password")
    if spot.get("off"):
        raise Refused("off")
    if spot.get("file"):
        raise Refused("file")
    if spot["covered"]:
        raise Refused("covered")
    return spot


def click(browser: Browser, spot: dict[str, Any]) -> None:
    at = {"x": spot["x"], "y": spot["y"]}
    browser.do("Input.dispatchMouseEvent", type="mouseMoved", **at)
    for kind in ("mousePressed", "mouseReleased"):
        browser.do("Input.dispatchMouseEvent", type=kind, button="left", clickCount=1, **at)


def press(browser: Browser, job: dict[str, Any]) -> None:
    if job.get("back"):
        history = browser.do("Page.getNavigationHistory")
        if history["currentIndex"] < 1:
            raise Refused("no_back")
        browser.do("Page.navigateToHistoryEntry", entryId=history["entries"][history["currentIndex"] - 1]["id"])
    else:
        spot = place(browser, job["control"])
        if spot["choice"]:
            raise Refused("choices")
        click(browser, spot)
    browser.settle()


def write(browser: Browser, job: dict[str, Any]) -> None:
    want, text = json.dumps(job["control"]), str(job["text"])
    spot = place(browser, job["control"])
    if spot["choice"]:
        done = browser.look(f"""
          const el = page.pick({want}).el, wanted = {json.dumps(text.strip().lower())};
          const at = [...el.options].findIndex((one) => one.text.trim().toLowerCase() === wanted && !one.disabled);
          if (at < 0) return false;
          el.selectedIndex = at;
          for (const kind of ["input", "change"]) el.dispatchEvent(new Event(kind, {{ bubbles: true }}));
          return true;""")
        if not done:
            raise Refused("no_choice")
        browser.settle()
        return
    # The cursor goes to the end, or around everything when it is to be replaced.
    ready = browser.look(f"""
      const el = page.pick({want}).el;
      el.focus();
      if (el.select) {{ el.select(); if (!{json.dumps(bool(job.get("replace")))}) try {{ el.setSelectionRange(el.value.length, el.value.length); }} catch {{}} }}
      else {{ const all = document.createRange(); all.selectNodeContents(el); if (!{json.dumps(bool(job.get("replace")))}) all.collapse(false); getSelection().removeAllRanges(); getSelection().addRange(all); }}
      return document.activeElement === el && el.type !== "password";""")
    if not ready:
        raise Refused("no_cursor")
    browser.do("Input.insertText", text=text)


def keys(browser: Browser, job: dict[str, Any]) -> None:
    if browser.look("let at = document.activeElement; while (at?.shadowRoot?.activeElement) at = at.shadowRoot.activeElement; return at?.type === 'password';"):
        raise Refused("password")
    key, code = KEYS[job["keys"]]
    params = {"key": key, "code": "Space" if key == " " else key, "windowsVirtualKeyCode": code}
    browser.do("Input.dispatchKeyEvent", type="keyDown", **params, **({"text": "\r" if key == "Enter" else " "} if key in ("Enter", " ") else {}))
    browser.do("Input.dispatchKeyEvent", type="keyUp", **params)
    browser.settle()


def scroll(browser: Browser, job: dict[str, Any]) -> None:
    size = browser.look("return { width: innerWidth, height: innerHeight };")
    browser.do("Input.dispatchMouseEvent", type="mouseWheel", x=size["width"] / 2, y=size["height"] / 2, deltaX=0, deltaY=size["height"] * (-0.85 if job.get("direction") == "up" else 0.85))
    time.sleep(0.5)


def open_page(browser: Browser, url: str) -> None:
    """A new tab in front, and wait until its page is there."""
    deadline = time.monotonic() + START_SECONDS
    while True:
        try:
            browser.join(json.loads(browser.ask("/json/new?" + quote(url, safe=""), "PUT")))
            break
        except (OSError, ValueError):
            if time.monotonic() > deadline:
                raise
            time.sleep(1)
    try:
        browser.do("Page.enable")
        browser.settle()
    finally:
        browser.leave()


def step(job: dict[str, Any], port: int = 9222) -> dict[str, Any]:
    browser = Browser(port)
    try:
        if job["do"] == "open":
            open_page(browser, job["url"])
            return {"ok": True}
        tabs = browser.tabs()
        if job["do"] == "tab":
            if job["tab"] not in [tab["id"] for tab in tabs]:
                raise Refused("no_tab")
            browser.ask(f"/json/activate/{job['tab']}")
            time.sleep(0.5)
            return {"ok": True}
        if not tabs:
            raise Refused("no_page")
        browser.join(tabs[0])
        try:
            browser.do("Page.enable")  # from here on, message boxes are seen and closed
            url = str(tabs[0].get("url"))
            if job["do"] != "read" and url.split("#")[0] != str(job.get("url")).split("#")[0]:
                raise Refused("other_page")
            told = {"read": lambda: read(browser, job, tabs), "press": lambda: press(browser, job), "type": lambda: write(browser, job),
                    "keys": lambda: keys(browser, job), "scroll": lambda: scroll(browser, job)}[job["do"]]()
            return {"ok": True, **(told or {}), **({"closed_message": browser.closed_box} if browser.closed_box else {})}
        finally:
            browser.leave()
    except Refused as problem:
        return {"error": str(problem)}
    except Exception:  # noqa: BLE001  - the app gets a clear answer, whatever happened
        return {"error": "silent"}
