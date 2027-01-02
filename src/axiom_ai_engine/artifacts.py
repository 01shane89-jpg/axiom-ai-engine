"""Artifacts: pages, documents and charts the assistant makes, shown beside the chat.

Each one belongs to a chat and is kept on this computer only, as one JSON file with its
versions: ``artifacts/<chat id>/a1.json``. Changing one adds a version; going back to an
older version adds a copy of it as the newest, so nothing is lost.

A page is written by a model, which may have read text from anywhere, so it is treated as
hostile. It is never part of the app's own page. ``ArtifactServer`` is a second local
server on its own port that hands out nothing but artifacts, each under a random address.
The page runs in a sandboxed frame:
- no app token, no API, no files: it has no origin of its own and the app's server is
  another address, which its rules (PAGE_RULES) don't let it call;
- no network: connections, outside images, scripts, styles, frames and forms are refused.
  Leaving for another website is refused by the app page's own frame-src rule.
  WebRTC is not covered by those rules, so Connection-Allowlist shuts it as well;
- no camera, microphone, pop-ups, downloads or message boxes;
- a process of its own (Origin-Agent-Cluster), so a page stuck in a loop can't freeze the
  chat.
tests/test_artifact_wall.py tries these ways out in a real browser.

Documents and charts are drawn by this file from plain data; no text from the model is
used as HTML there. They are shown behind the same wall anyway.
"""

from __future__ import annotations

import html
import json
import math
import re
import secrets
import shutil
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from .fileio import atomic_write_json, read_text_shared
from .folders import _near_miss, _repair_copy
from .safety import envelope_lines
from .sitrep import NAMED_TWICE, SITREP_SPEC, SitrepError, asked_for, clean, file_name, make_pdf, merged, print_html, real_links, real_local_time, real_positions, report_back, view_html, without_repeats
from .store import TRASH_DAYS

KINDS = ("page", "document", "chart")  # and "sitrep", which only make_sitrep makes (sitrep.py)
MAX_CHARS = 300_000
MAX_VERSIONS = 50
MAX_PER_CHAT = 100
MAX_TITLE = 80
MAX_SERIES = 6
MAX_POINTS = 60
SUFFIX = {"page": ".html", "document": ".md", "chart": ".html", "sitrep": ".json"}
_CHAT = re.compile(r"^c[0-9a-f]{12}$")
_ID = re.compile(r"^a[1-9][0-9]{0,2}$")

NO_NETWORK = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; "
    "media-src data: blob:; connect-src 'none'; frame-src 'none'; worker-src 'none'; object-src 'none'; form-action 'none'; base-uri 'none'"
)
PAGE_HEADERS = {
    "Connection-Allowlist": "();webrtc=block",
    "Origin-Agent-Cluster": "?1",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), display-capture=(), usb=(), serial=(), hid=(), clipboard-read=()",
    "X-DNS-Prefetch-Control": "off",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def page_rules(app_port: int) -> str:
    # allow-forms: without it a form's submit event never fires, and small pages use that
    # event all the time. form-action 'none' still stops anything being sent.
    return f"sandbox allow-scripts allow-forms; {NO_NETWORK}; frame-ancestors http://127.0.0.1:{app_port} http://localhost:{app_port}"


class ArtifactError(ValueError):
    pass


# ---- checking what the model wrote ---------------------------------------------------
def _title(value: Any) -> str:
    text = " ".join(str(value or "").split())
    if not text:
        raise ArtifactError("Give the artifact a short title.")
    return text[:MAX_TITLE]


def _number(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, str):
        value = value.replace(",", "").strip().rstrip("%").lstrip("$€£¥")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ArtifactError(f"'{str(value)[:40]}' is not a number. Chart values must be plain numbers, or null where there is none.") from None
    if isinstance(value, bool) or not math.isfinite(number):
        raise ArtifactError("Chart values must be plain numbers, or null where there is none.")
    return int(number) if number.is_integer() and abs(number) < 1e15 else number


def clean_chart(raw: Any) -> dict[str, Any]:
    """A chart as plain data, or an ArtifactError that says what to fix."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raise ArtifactError('A chart is data, like {"type": "bar", "labels": ["May", "June"], "series": [{"name": "Sales", "values": [3, 5]}]}.') from None
    if not isinstance(raw, dict):
        raise ArtifactError("A chart needs type, labels and series.")
    kind = str(raw.get("type") or "bar").lower()
    if kind not in ("bar", "line"):
        raise ArtifactError("Chart type is bar or line. For anything else, make a page and draw it with SVG.")
    labels = raw.get("labels")
    series = raw.get("series")
    if not isinstance(labels, list) or not labels or not isinstance(series, list) or not series:
        raise ArtifactError("A chart needs labels (a list) and series (a list of name and values).")
    if len(labels) > MAX_POINTS:
        raise ArtifactError(f"A chart shows up to {MAX_POINTS} labels. Group the data first.")
    if len(series) > MAX_SERIES:
        raise ArtifactError(f"A chart shows up to {MAX_SERIES} series. Put the smallest together as Other.")
    clean = []
    for index, item in enumerate(series):
        if not isinstance(item, dict) or not isinstance(item.get("values"), list):
            raise ArtifactError("Each series needs a name and a list of values.")
        values = [_number(value) for value in item["values"]]
        name = " ".join(str(item.get("name") or f"Series {index + 1}").split())[:60]
        if len(values) != len(labels):
            raise ArtifactError(f"Series '{name}' has {len(values)} values for {len(labels)} labels. They must match.")
        clean.append({"name": name, "values": values})
    if not any(value is not None for item in clean for value in item["values"]):
        raise ArtifactError("The chart has no values in it.")
    chart: dict[str, Any] = {"type": kind, "labels": [" ".join(str(label).split())[:60] for label in labels], "series": clean}
    for key, limit in (("unit", 20), ("note", 300)):
        if str(raw.get(key) or "").strip():
            chart[key] = " ".join(str(raw[key]).split())[:limit]
    return chart


def _checked(kind: str, content: Any) -> str:
    if kind == "chart":
        return json.dumps(clean_chart(content), ensure_ascii=False, indent=1)
    if kind == "sitrep":
        try:
            return json.dumps(clean(content), ensure_ascii=False, indent=1)
        except SitrepError as error:
            raise ArtifactError(str(error)) from None
    text = str(content or "").replace("\r\n", "\n")
    if kind == "page":
        fenced = re.fullmatch(r"\s*```[a-zA-Z]*\n(.*?)\n?```\s*", text, re.S)  # small models wrap a page in a code block
        text = fenced[1] if fenced else text
        if text.strip() and "<" not in text:
            raise ArtifactError("A page is HTML. For plain writing use kind document.")
    if not text.strip():
        raise ArtifactError("There is nothing in it. Put the whole page or document in content.")
    if len(text) > MAX_CHARS:
        raise ArtifactError("That is too long for an artifact.")
    if envelope_lines(text):
        raise ArtifactError("That text contains the <<<BEGIN/END UNTRUSTED FILE CONTENT>>> lines the engine adds. Remove them and try again.")
    return text


_OUTSIDE = re.compile(r"""(?:<(?:script|link|img|iframe|video|audio|source)\b[^>]*?\b(?:src|href)\s*=\s*["']?|url\(\s*["']?|@import\s+["']|\b(?:fetch|import)\(\s*["'`])((?:https?:)?//[^\s"'`)>]+)""", re.I)


def outside_links(text: str) -> list[str]:
    """Things a page tries to load from the internet. They are blocked, so the model is told."""
    return list(dict.fromkeys(match[:120] for match in _OUTSIDE.findall(text)))[:5]


# ---- keeping them ---------------------------------------------------------------------
class ArtifactStore:
    def __init__(self, home: Path) -> None:
        self.root = home / "artifacts"
        self._chats = home / "conversations"
        self._lock = threading.Lock()
        self._clear_deleted()

    def _clear_deleted(self) -> None:
        """A chat's artifacts go when the chat is gone for good (30 days in the trash)."""
        if not self.root.is_dir():
            return
        cutoff = time.time() - TRASH_DAYS * 86400
        for folder in self.root.iterdir():
            try:
                if not _CHAT.match(folder.name) or folder.stat().st_mtime > cutoff:
                    continue
                if (self._chats / f"{folder.name}.json").exists() or (self._chats / "trash" / f"{folder.name}.json").exists():
                    continue
                shutil.rmtree(folder)
            except OSError:
                continue

    def _folder(self, chat: str) -> Path:
        if not _CHAT.match(chat or ""):
            raise KeyError("Unknown conversation.")
        return self.root / chat

    def _load(self, chat: str, artifact_id: str) -> dict[str, Any]:
        if not _ID.match(str(artifact_id or "")):
            raise KeyError("Unknown artifact.")
        path = self._folder(chat) / f"{artifact_id}.json"
        if not path.is_file():
            raise KeyError("Unknown artifact.")
        return json.loads(read_text_shared(path))

    def _all(self, chat: str) -> list[dict[str, Any]]:
        folder = self._folder(chat)
        items = []
        for path in folder.glob("a*.json") if folder.is_dir() else ():
            try:
                items.append(self._load(chat, path.stem))
            except (OSError, KeyError, json.JSONDecodeError):
                continue
        return sorted(items, key=lambda item: item["versions"][-1]["at"], reverse=True)

    def _add_version(self, chat: str, item: dict[str, Any], content: str, by: str, note: str = "", turn: str = "") -> dict[str, Any]:
        # One request is one version, however many steps it took: going back a version undoes what was asked.
        if turn and item["versions"] and item["versions"][-1].get("turn") == turn:
            item["versions"][-1].update(at=datetime.now(timezone.utc).isoformat(), content=content)
            atomic_write_json(self._folder(chat) / f"{item['id']}.json", item)
            return item
        version = {"n": item["versions"][-1]["n"] + 1 if item["versions"] else 1, "at": datetime.now(timezone.utc).isoformat(), "by": by, "content": content}
        if note:
            version["note"] = note
        if turn:
            version["turn"] = turn
        item["versions"] = [*item["versions"], version][-MAX_VERSIONS:]
        atomic_write_json(self._folder(chat) / f"{item['id']}.json", item)
        return item

    @staticmethod
    def about(item: dict[str, Any]) -> dict[str, Any]:
        """One artifact without its contents."""
        return {"id": item["id"], "title": item["title"], "kind": item["kind"], "version": item["versions"][-1]["n"], "chars": len(item["versions"][-1]["content"]),
                "versions": [{key: value for key, value in version.items() if key not in ("content", "turn")} for version in item["versions"]]}

    def list(self, chat: str) -> list[dict[str, Any]]:
        """This chat's artifacts, the one changed last first."""
        return [self.about(item) for item in self._all(chat)]

    def get(self, chat: str, artifact_id: str, number: int | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
        """(the artifact without contents, one of its versions with contents). Default: the newest."""
        item = self._load(chat, artifact_id)
        version = item["versions"][-1] if number is None else next((entry for entry in item["versions"] if entry["n"] == number), None)
        if version is None:
            raise KeyError("That version is no longer kept.")
        return self.about(item), version

    def make(self, chat: str, title: Any, kind: Any, content: Any, turn: str = "") -> dict[str, Any]:
        kind = str(kind or "page").lower()
        if kind not in KINDS and kind != "sitrep":
            raise ArtifactError("kind is page, document or chart.")
        title, content = _title(title), _checked(kind, content)
        with self._lock:
            items = self._all(chat)
            # Asked for a change, a small model often makes the whole thing again: same title
            # and kind is a new version, not a second copy.
            same = next((item for item in items if item["kind"] == kind and item["title"].casefold() == title.casefold()), None)
            if same is None:
                if len(items) >= MAX_PER_CHAT:
                    raise ArtifactError("This chat has as many artifacts as it can hold. Start a new chat.")
                number = max((int(item["id"][1:]) for item in items), default=0) + 1
                same = {"id": f"a{number}", "title": title, "kind": kind, "versions": []}
            return self.about(self._add_version(chat, same, content, "assistant", turn=turn))

    def find(self, chat: str, artifact_id: Any = "") -> dict[str, Any]:
        """By id; with none given, the one changed last."""
        wanted = str(artifact_id or "").strip().lower()
        items = self._all(chat)
        if not items:
            raise ArtifactError("There is no artifact in this chat yet. Use make_artifact.")
        found = next((item for item in items if item["id"] == wanted or item["title"].casefold() == wanted), None) if wanted else items[0]
        if found is None:
            raise ArtifactError(f"No artifact '{wanted[:40]}' in this chat. There is: " + ", ".join(f"{item['id']} ({item['title']})" for item in items[:8]) + ".")
        return found

    def change(self, chat: str, artifact_id: Any, old_text: str, new_text: str, turn: str = "") -> tuple[dict[str, Any], str]:
        """Replace one exact piece of text; with no old_text, add to the end."""
        with self._lock:
            item = self.find(chat, artifact_id)
            text, note = item["versions"][-1]["content"], ""
            old_text, new_text = str(old_text or "").replace("\r\n", "\n"), str(new_text or "").replace("\r\n", "\n")
            if not old_text:
                if item["kind"] == "chart":
                    raise ArtifactError("Give the old_text to replace, or make the chart again with the same title.")
                if not new_text.strip():
                    raise ArtifactError("Give the new_text to add.")
                end = text.lower().rfind("</body>") if item["kind"] == "page" else -1
                updated = text[:end] + new_text + "\n" + text[end:] if end >= 0 else text.rstrip("\n") + "\n" + new_text
            else:
                count = text.count(old_text)
                if count == 0:
                    repaired = _repair_copy(text, old_text, new_text)
                    if repaired is None:
                        raise ArtifactError("old_text was not found in the artifact." + _near_miss(text, old_text) + " Use read_artifact and copy the text exactly.")
                    old_text, new_text, note = repaired
                    count = text.count(old_text)
                if count > 1:
                    raise ArtifactError(f"old_text appears {count} times. Include more of the text around it so it is unique.")
                updated = text.replace(old_text, new_text, 1)
            if updated == text:
                raise ArtifactError("Nothing would change: old_text and new_text are the same.")
            return self.about(self._add_version(chat, item, _checked(item["kind"], updated), "assistant", turn=turn)), note

    def restore(self, chat: str, artifact_id: str, number: int) -> dict[str, Any]:
        """Make an older version the newest again."""
        with self._lock:
            _about, version = self.get(chat, artifact_id, number)
            item = self._load(chat, artifact_id)
            if version["n"] == item["versions"][-1]["n"]:
                return self.about(item)
            return self.about(self._add_version(chat, item, version["content"], "you", f"Back to version {number}"))


def artifacts_note(items: list[dict[str, Any]]) -> str:
    """Which artifacts this chat has, added next to the person's message for this turn only."""
    if not items:
        return ""
    lines = [f"{item['id']} '{item['title']}' ({item['kind']}, version {item['version']}, {item['chars']} characters)" for item in items[:5]]
    return "\n\n(Artifacts beside this chat, newest first: " + "; ".join(lines) + ". If the person asks to change one, use change_artifact with its id; a sitrep: make_sitrep with its title.)"


# ---- drawing them -----------------------------------------------------------------------
LOOK = {
    "light": {"bg": "#F1F4F7", "ink": "#141B23", "muted": "#56626F", "line": "#C5CED8", "soft": "#E7EBF0", "accent": "#1D5A86", "scheme": "light"},
    "gray": {"bg": "#38414C", "ink": "#F3F6F9", "muted": "#C3CCD6", "line": "#58636F", "soft": "#2E3640", "accent": "#8FCBF0", "scheme": "dark"},
    "dark": {"bg": "#232932", "ink": "#EEF2F6", "muted": "#A8B2BE", "line": "#3B444F", "soft": "#1A1F26", "accent": "#7CC3EE", "scheme": "dark"},
}
# Fixed order, checked for color blindness on the three backgrounds above. Two or more
# series always have a legend, and every chart has its numbers in a table.
SERIES = {"light": ("#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17"), "dark": ("#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23")}
FONT = '"IBM Plex Sans",system-ui,"Segoe UI",sans-serif'

# Runs before the page's own scripts. The wall is the headers, not this: it keeps ordinary
# pages working inside it, and passes the first mistakes on to the app, as text. Pop-ups are
# off in the frame (one in a loop would block the app), so their words show in the page.
PRELUDE = """<script>(()=>{
for(const n of ["RTCPeerConnection","webkitRTCPeerConnection","RTCDataChannel"])try{Object.defineProperty(window,n,{value:undefined})}catch(e){}
for(const n of ["localStorage","sessionStorage"]){const m=new Map();try{Object.defineProperty(window,n,{value:{getItem:k=>m.has(String(k))?m.get(String(k)):null,setItem:(k,v)=>{m.set(String(k),String(v))},removeItem:k=>{m.delete(String(k))},clear:()=>m.clear(),key:i=>[...m.keys()][i]??null,get length(){return m.size}}})}catch(e){}}
let bar,off;const show=t=>{if(!bar||!bar.isConnected){bar=document.createElement("div");bar.setAttribute("role","status");bar.style.cssText="position:fixed;left:12px;right:12px;bottom:12px;z-index:2147483647;padding:10px 14px;border-radius:8px;background:#141B23;color:#F1F4F7;font:14px/1.4 system-ui,sans-serif;white-space:pre-wrap;max-height:40vh;overflow:auto";(document.body||document.documentElement).append(bar)}bar.textContent=String(t).slice(0,500);clearTimeout(off);off=setTimeout(()=>bar.remove(),6000)};
window.alert=t=>show(t===undefined?"":t);window.confirm=t=>{show((t===undefined?"":t)+" (Done: pages here can't ask first.)");return true};window.prompt=(t,d)=>{show((t===undefined?"":t)+" (Pages here can't ask in a pop-up.)");return d===undefined?null:String(d)};
let left=3;const tell=t=>{if(left-->0)parent.postMessage({artifactProblem:String(t).slice(0,300)},"*")};
addEventListener("error",e=>{if(e.message)tell(e.message+(e.lineno?" (line "+e.lineno+")":""))});
addEventListener("unhandledrejection",e=>tell(e.reason&&e.reason.message||e.reason));
addEventListener("securitypolicyviolation",e=>{const what=e.blockedURI==="eval"?"code made from text (eval)":/^(https?|wss?):/.test(e.blockedURI)?new URL(e.blockedURI).host:"";if(what)tell("Blocked: "+what)});
})();</script>"""
# A plain page looks decent without the model spending words on it. :where() gives way to
# any rule of the page's own. Buttons are dark on light like a browser's, because a page
# that sets only their background counts on dark text.
PAGE_BASE = f"""<style>:where(html){{color-scheme:light;background:#fff;color:#141B23}}:where(body){{font:16px/1.55 {FONT};margin:0;padding:20px}}:where(*){{box-sizing:border-box}}
:where(h1,h2,h3){{line-height:1.25;margin:1.1em 0 .4em}}:where(table){{border-collapse:collapse}}:where(th,td){{border-bottom:1px solid #C5CED8;padding:6px 10px;text-align:left}}
:where(button){{font:inherit;padding:7px 14px;border-radius:8px;border:1px solid #98A5B3;background:#E7EBF0;color:#141B23;cursor:pointer}}:where(input,select,textarea){{font:inherit;padding:6px 9px;border:1px solid #98A5B3;border-radius:8px}}:where(img,svg,canvas){{max-width:100%}}</style>"""


def _shell(title: str, body: str, theme: str, css: str) -> str:
    look = LOOK[theme]
    variables = ";".join(f"--{key}:{value}" for key, value in look.items() if key != "scheme")
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{html.escape(title)}</title><style>:root{{color-scheme:{look["scheme"]};{variables}}}'
            f"*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font:15px/1.6 {FONT}}}{css}</style></head><body>{body}</body></html>")


def page_html(content: str) -> str:
    """The model's page with the prelude and base look put first, whatever shape it has."""
    doctype = re.match(r"\s*<!doctype[^>]*>", content, re.I)
    rest = content[doctype.end():] if doctype else content
    # Line numbers in a reported mistake stay those of the source: what is added has no lines of its own.
    return "<!doctype html>" + (PRELUDE + '<meta charset="utf-8">' + PAGE_BASE).replace("\n", "") + ("\n" * content[: doctype.end()].count("\n") if doctype else "") + rest


def _inline(text: str) -> str:
    """Bold, italics, code and links in one line. The text is escaped first."""
    out = []
    for index, piece in enumerate(re.split(r"`([^`]+)`", text)):
        safe = html.escape(piece)
        if index % 2:
            out.append(f"<code>{safe}</code>")
            continue
        safe = re.sub(r"\[([^\]]+)\]\((https?://[^\s)]+)\)", r'\1 <span class="url">\2</span>', safe)
        safe = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", safe)
        safe = re.sub(r"(?<![\w*])\*(?!\s)([^*]+?)(?<!\s)\*(?![\w*])", r"<em>\1</em>", safe)
        out.append(safe)
    return "".join(out)


_ITEM = re.compile(r"^(\s*)([-*+]|\d{1,3}[.)])\s+(.*)$")


def _cells(line: str) -> list[str]:
    return [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def document_html(text: str) -> str:
    """The everyday part of Markdown: headings, lists, tables, quotes, code, rules."""
    lines, out, index = text.split("\n"), [], 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
            continue
        if line.lstrip().startswith("```"):
            end = next((at for at in range(index + 1, len(lines)) if lines[at].lstrip().startswith("```")), len(lines))
            out.append("<pre>" + html.escape("\n".join(lines[index + 1:end])) + "</pre>")
            index = end + 1
            continue
        heading = re.match(r"^(#{1,6})\s+(.*?)\s*#*$", line)
        if heading:
            level = len(heading[1])
            out.append(f"<h{level}>{_inline(heading[2])}</h{level}>")
            index += 1
            continue
        if re.fullmatch(r"\s*([-*_])(\s*\1){2,}\s*", line):
            out.append("<hr>")
            index += 1
            continue
        if "|" in line and index + 1 < len(lines) and re.fullmatch(r"\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*", lines[index + 1]) and "|" in lines[index + 1]:
            head = _cells(line)
            index += 2
            rows = []
            while index < len(lines) and "|" in lines[index] and lines[index].strip():
                rows.append((_cells(lines[index]) + [""] * len(head))[: len(head)])
                index += 1
            out.append('<div class="wide"><table><thead><tr>' + "".join(f"<th>{_inline(cell)}</th>" for cell in head) + "</tr></thead><tbody>"
                       + "".join("<tr>" + "".join(f"<td>{_inline(cell)}</td>" for cell in row) + "</tr>" for row in rows) + "</tbody></table></div>")
            continue
        if line.lstrip().startswith(">"):
            quote = []
            while index < len(lines) and lines[index].lstrip().startswith(">"):
                quote.append(lines[index].lstrip()[1:].strip())
                index += 1
            out.append("<blockquote>" + "<br>".join(_inline(part) for part in quote) + "</blockquote>")
            continue
        if _ITEM.match(line):
            stack: list[tuple[int, str]] = []
            while index < len(lines):
                item = _ITEM.match(lines[index])
                if not item:
                    if lines[index].strip() and lines[index].startswith(" "):  # the item goes on
                        out.append(" " + _inline(lines[index].strip()))
                        index += 1
                        continue
                    # a blank line between two items doesn't end the list
                    if not lines[index].strip() and index + 1 < len(lines) and _ITEM.match(lines[index + 1]):
                        index += 1
                        continue
                    break
                indent, tag = len(item[1].expandtabs(4)), "ol" if item[2][0].isdigit() else "ul"
                while stack and indent < stack[-1][0]:
                    out.append(f"</li></{stack.pop()[1]}>")
                if stack and indent <= stack[-1][0] + 1:
                    out.append("</li>")
                    if stack[-1][1] != tag:
                        out.append(f"</{stack.pop()[1]}>")
                        stack.append((indent, tag))
                        out.append(f"<{tag}>")
                else:
                    stack.append((indent, tag))
                    start = int(re.sub(r"\D", "", item[2])) if tag == "ol" else 1
                    out.append(f'<ol start="{start}">' if start != 1 else f"<{tag}>")
                box = re.match(r"\[([ xX])\]\s+(.*)", item[3])
                out.append("<li>" + (("☑ " if box[1] != " " else "☐ ") + _inline(box[2]) if box else _inline(item[3])))
                index += 1
            while stack:
                out.append(f"</li></{stack.pop()[1]}>")
            continue
        paragraph = []
        while index < len(lines) and lines[index].strip() and not re.match(r"^\s*(#{1,6}\s|```|>)", lines[index]) and not _ITEM.match(lines[index]):
            paragraph.append(lines[index].strip())
            index += 1
        if not paragraph:  # looks like a mark but isn't one
            paragraph.append(lines[index].strip())
            index += 1
        out.append("<p>" + "<br>".join(_inline(part) for part in paragraph) + "</p>")
    return "".join(out)


DOCUMENT_CSS = """main{max-width:760px;margin:0 auto;padding:26px 28px 60px}h1{font-size:26px}h2{font-size:20px}h3,h4,h5,h6{font-size:16px}h1,h2,h3,h4,h5,h6{line-height:1.3;margin:1.3em 0 .4em}
main>:first-child{margin-top:0}p,ul,ol,blockquote,pre,.wide{margin:0 0 .9em}li{margin:.2em 0}code,pre{font-family:"IBM Plex Mono",Consolas,monospace;font-size:13px;background:var(--soft);border-radius:5px}code{padding:1px 5px}pre{padding:10px 12px;overflow:auto}
blockquote{margin-left:0;padding:2px 0 2px 14px;border-left:3px solid var(--line);color:var(--muted)}hr{border:0;border-top:1px solid var(--line);margin:1.6em 0}.wide{overflow-x:auto}table{border-collapse:collapse;min-width:50%}
th,td{border-bottom:1px solid var(--line);padding:6px 12px 6px 0;text-align:left;vertical-align:top}.url{color:var(--muted);font-size:13px;overflow-wrap:anywhere}"""


def _show(value: float | None, unit: str = "") -> str:
    if value is None:
        return "no value"
    text = f"{value:,.2f}".rstrip("0").rstrip(".") if isinstance(value, float) else f"{value:,}"
    if unit in ("$", "€", "£", "¥"):
        return ("-" if value < 0 else "") + unit + text.lstrip("-")
    return text + (unit if unit == "%" else f" {unit}" if unit else "")


def _ticks(low: float, high: float) -> list[float]:
    span = (high - low) or abs(high) or 1
    rough = span / 5
    power = 10 ** math.floor(math.log10(rough))
    step = next(size * power for size in (1, 2, 2.5, 5, 10) if size * power >= rough * 0.999)
    first = math.floor(low / step + 1e-9)
    last = math.ceil(high / step - 1e-9)
    return [round(at * step, 10) for at in range(first, max(last, first + 1) + 1)]


def _tick_text(value: float, biggest: float) -> str:
    if biggest >= 10_000:
        for size, letter in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
            if abs(value) >= size:
                return f"{value / size:.4g}{letter}"
    return _show(int(value) if float(value).is_integer() else float(value))


CHART_CSS = """main{padding:22px 24px 40px;max-width:920px;margin:0 auto}h1{font-size:19px;margin:0 0 2px;line-height:1.3}.unit,.note{color:var(--muted);font-size:13px;margin:0 0 10px}.legend{display:flex;flex-wrap:wrap;gap:4px 16px;margin:8px 0;font-size:13px}
.legend i{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:6px}svg{display:block;width:100%;max-width:720px;height:auto;overflow:visible}svg text{font:12px "IBM Plex Sans",system-ui,"Segoe UI",sans-serif;fill:var(--muted)}svg text.value{fill:var(--ink)}
.band{fill:transparent}.band:hover,.band:focus{fill:var(--ink);fill-opacity:.06;outline:none}#tip{position:fixed;pointer-events:none;background:var(--ink);color:var(--bg);padding:7px 10px;border-radius:8px;font-size:13px;white-space:pre;display:none;max-width:90vw}
details{margin-top:14px;font-size:13px}summary{cursor:pointer;color:var(--accent)}.wide{overflow-x:auto}table{border-collapse:collapse;margin-top:8px}th,td{border-bottom:1px solid var(--line);padding:5px 14px 5px 0;text-align:right}th:first-child,td:first-child{text-align:left}"""
CHART_SCRIPT = """<script>(()=>{const tip=document.getElementById("tip");const show=(b,x,y)=>{tip.textContent=b.dataset.tip;tip.style.display="block";const w=tip.offsetWidth,h=tip.offsetHeight;tip.style.left=Math.max(6,Math.min(x+14,innerWidth-w-6))+"px";tip.style.top=Math.max(6,Math.min(y-h-10,innerHeight-h-6))+"px"};
for(const b of document.querySelectorAll(".band")){b.addEventListener("pointermove",e=>show(b,e.clientX,e.clientY));b.addEventListener("pointerleave",()=>tip.style.display="none");b.addEventListener("focus",()=>{const r=b.getBoundingClientRect();show(b,r.left+r.width/2,r.top+40)});b.addEventListener("blur",()=>tip.style.display="none")}})();</script>"""


def _bar(x: float, width: float, base: float, tip: float, color: str) -> str:
    """A column with its far end rounded and its foot square."""
    r = min(4, width / 2, abs(base - tip))
    s = 1 if tip <= base else -1
    return (f'<path fill="{color}" d="M{x:.1f} {base:.1f}V{tip + s * r:.1f}Q{x:.1f} {tip:.1f} {x + r:.1f} {tip:.1f}H{x + width - r:.1f}'
            f'Q{x + width:.1f} {tip:.1f} {x + width:.1f} {tip + s * r:.1f}V{base:.1f}Z"/>')


def chart_html(title: str, chart: dict[str, Any], theme: str = "light") -> str:
    labels, series, unit = chart["labels"], chart["series"], chart.get("unit", "")
    colors = SERIES["light" if theme == "light" else "dark"]
    values = [value for item in series for value in item["values"] if value is not None]
    low, high = min(values), max(values)
    # Bars always start at zero. A line may start higher when zero would flatten it.
    if chart["type"] == "bar" or low < 0 < high or (low >= 0 and low < high * 0.5) or low == high:
        low, high = min(low, 0), max(high, 0)
    ticks = _ticks(low, high)
    if chart["type"] == "bar" and len(series) == 1 and low < 0 and (low - ticks[0]) < 0.07 * (ticks[-1] - ticks[0]):
        ticks.insert(0, round(2 * ticks[0] - ticks[1], 10))  # room for the number under the lowest bar
    low, high = ticks[0], ticks[-1]
    biggest = max(abs(low), abs(high))
    # Drawn at about the panel's own width, so its 12px text is really about 12px there.
    width, left, right, top, plot = 500, 18 + 7 * max(len(_tick_text(tick, biggest)) for tick in ticks), 10, 18, 240
    band = (width - left - right) / len(labels)
    longest = max(len(label) for label in labels) * 6.8 + 8
    crowded = longest > band
    # Along a line, or under very many bars, every second or third label reads better than all of them slanted.
    thin = crowded and (chart["type"] == "line" or band < 15) and longest < 60
    slant = crowded and not thin
    if slant:
        left = max(left, 64)  # the first slanted label starts left of the plot
        band = (width - left - right) / len(labels)
    height = top + plot + (min(max(len(label) for label in labels), 18) * 4.4 + 24 if slant else 28)
    y = lambda value: top + plot - (value - low) / ((high - low) or 1) * plot  # noqa: E731
    out = [f'<svg viewBox="0 0 {width} {height:.0f}" role="img" aria-label="{html.escape(title, quote=True)}">']
    for tick in ticks:
        out.append(f'<line x1="{left}" x2="{width - right}" y1="{y(tick):.1f}" y2="{y(tick):.1f}" stroke="var(--line)" stroke-width="{1.5 if tick == 0 and low < 0 else 1}"/>'
                   f'<text x="{left - 8}" y="{y(tick) + 4:.1f}" text-anchor="end">{html.escape(_tick_text(tick, biggest))}</text>')
    every = math.ceil(longest / band) if thin else math.ceil(15 / band) if slant else 1
    for index, label in enumerate(labels):
        if index % every:
            continue
        x = left + band * (index + 0.5)
        short = html.escape(label if len(label) <= 18 or not slant else label[:17] + "…")
        out.append(f'<text x="{x:.1f}" y="{top + plot + 18}" text-anchor="end" transform="rotate(-35 {x:.1f} {top + plot + 14})">{short}</text>' if slant
                   else f'<text x="{x:.1f}" y="{top + plot + 20}" text-anchor="middle">{short}</text>')
    base = y(max(low, min(0, high)))
    if chart["type"] == "bar":
        thick = min(24.0, max(1.5, (band * 0.8 - 2 * (len(series) - 1)) / len(series)))
        whole = thick * len(series) + 2 * (len(series) - 1)
        for index in range(len(labels)):
            x = left + band * (index + 0.5) - whole / 2
            for at, item in enumerate(series):
                value = item["values"][index]
                if value is not None:
                    out.append(_bar(x + at * (thick + 2), thick, base, y(value), colors[at]))
                    if len(series) == 1 and len(_show(value)) * 7 < band:
                        out.append(f'<text class="value" x="{x + thick / 2:.1f}" y="{y(value) + (-6 if value >= 0 else 15):.1f}" text-anchor="middle">{_show(value)}</text>')
    else:
        for at, item in enumerate(series):
            points = [(left + band * (index + 0.5), y(value)) if value is not None else None for index, value in enumerate(item["values"])]
            path, pen = [], "M"
            for point in points:
                if point is None:
                    pen = "M"  # a missing value is a gap, not a guess
                    continue
                path.append(f"{pen}{point[0]:.1f} {point[1]:.1f}")
                pen = "L"
            out.append(f'<path d="{"".join(path)}" fill="none" stroke="{colors[at]}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>')
            last = max(index for index, point in enumerate(points) if point) if any(points) else None
            for index, point in enumerate(points):
                alone = point and not (index and points[index - 1]) and not (index + 1 < len(points) and points[index + 1])
                if point and (index == last or alone or len(labels) <= 12):
                    out.append(f'<circle cx="{point[0]:.1f}" cy="{point[1]:.1f}" r="4" fill="{colors[at]}" stroke="var(--bg)" stroke-width="2"/>')
            if len(series) == 1 and last is not None:
                out.append(f'<text class="value" x="{points[last][0]:.1f}" y="{points[last][1] - 10:.1f}" text-anchor="middle">{_show(item["values"][last])}</text>')
    for index, label in enumerate(labels):
        tip = "\n".join([label, *(f"{item['name']}: {_show(item['values'][index], unit)}" for item in series)])
        safe = html.escape(tip, quote=True).replace("\n", "&#10;")
        out.append(f'<rect class="band" tabindex="0" x="{left + band * index:.1f}" y="{top}" width="{band:.1f}" height="{plot}" data-tip="{safe}" aria-label="{safe}"/>')
    out.append("</svg>")
    legend = '<div class="legend">' + "".join(f'<span><i style="background:{colors[at]}"></i>{html.escape(item["name"])}</span>' for at, item in enumerate(series)) + "</div>" if len(series) > 1 else ""
    what = ", ".join(part for part in (series[0]["name"] if len(series) == 1 else "", f"in {unit}" if unit else "") if part)
    table = ("<details><summary>Show the numbers</summary><div class=\"wide\"><table><thead><tr><th></th>" + "".join(f"<th>{html.escape(item['name'])}</th>" for item in series) + "</tr></thead><tbody>"
             + "".join(f"<tr><td>{html.escape(label)}</td>" + "".join(f"<td>{html.escape(_show(item['values'][index], unit))}</td>" for item in series) + "</tr>" for index, label in enumerate(labels)) + "</tbody></table></div></details>")
    body = (f"<main><h1>{html.escape(title)}</h1>" + (f'<p class="unit">{html.escape(what)}</p>' if what else "") + legend + "".join(out)
            + (f'<p class="note">{html.escape(chart["note"])}</p>' if chart.get("note") else "") + table + '</main><div id="tip" role="status"></div>' + CHART_SCRIPT)
    return _shell(title, body, theme, CHART_CSS)


def render(about: dict[str, Any], content: str, theme: str = "light") -> str:
    theme = theme if theme in LOOK else "light"
    if about["kind"] == "page":
        return page_html(content)
    if about["kind"] == "chart":
        return chart_html(about["title"], clean_chart(content), theme)
    if about["kind"] == "sitrep":
        return view_html(about["title"], content)
    return _shell(about["title"], f"<main>{document_html(content)}</main>", theme, DOCUMENT_CSS)


def file_for(about: dict[str, Any], content: str, checked: bool = False) -> tuple[str, str | bytes]:
    """(file name, what goes in it) for saving into one of the person's folders. A saved page opens in
    an ordinary browser, outside the frame, so it carries the no-network rules itself."""
    name = " ".join(re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", about["title"]).split()).strip(" .") or "Artifact"
    if about["kind"] == "document":
        return name + ".md", content
    if about["kind"] == "sitrep":
        # checked: the person says they read it; otherwise every page says it is a draft.
        name = file_name(about["title"], clean(content))
        try:
            return name + ".pdf", make_pdf(about["title"], content, checked=checked)[0]
        except SitrepError:  # no browser to print with: the same sheet as a page, which any browser prints
            return name + ".html", print_html(about["title"], content, checked=checked)
    page = render(about, content)
    return name + ".html", page.replace("<!doctype html>", f'<!doctype html><meta http-equiv="Content-Security-Policy" content="{NO_NETWORK}">', 1)


# ---- the walled-off server ---------------------------------------------------------------
class ArtifactServer:
    """Hands out artifacts to the frame beside the chat, and nothing else. An address is a
    random ticket made for one viewing (view()); the last few keep working, so a page may
    reload itself."""

    KEEP = 24

    def __init__(self, app_port: int, locked: Callable[[], bool]) -> None:
        self._pages: OrderedDict[str, bytes] = OrderedDict()
        self._lock = threading.Lock()
        outer = self
        rules = page_rules(app_port)

        class Handler(BaseHTTPRequestHandler):
            server_version = "AxiomArtifacts"
            sys_version = ""

            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                status, data = 404, b"Not here."
                if self.headers.get("Host", "") != f"127.0.0.1:{outer.port}":
                    status, data = 403, b"Wrong host."
                elif locked():
                    status, data = 423, b"Locked."
                else:
                    with outer._lock:
                        page = outer._pages.get(self.path[1:])
                    if page is not None:
                        status, data = 200, page
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Content-Security-Policy", rules)
                for name, value in PAGE_HEADERS.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = int(self.httpd.server_address[1])

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def view(self, page: str) -> str:
        ticket = secrets.token_urlsafe(24)
        with self._lock:
            self._pages[ticket] = page.encode("utf-8", "replace")
            while len(self._pages) > self.KEEP:
                self._pages.popitem(last=False)
        return f"{self.origin}/{ticket}"

    def start(self) -> None:
        threading.Thread(target=self.httpd.serve_forever, name="artifacts", daemon=True).start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


# ---- the lead's tools ------------------------------------------------------------------------
ARTIFACT_TOOLS = ("make_artifact", "change_artifact", "read_artifact")
SITREP_TOOL = "make_sitrep"  # only offered in a chat where the person asked for one
ARTIFACT_WRITES = {"make_artifact", "change_artifact", SITREP_TOOL}
_WHICH = {"type": "string", "description": "Its id, like a1. Empty: the one changed last."}
ARTIFACT_SPECS: dict[str, dict[str, Any]] = {
    SITREP_TOOL: SITREP_SPEC,
    "make_artifact": {
        "description": (
            "Show the person a finished thing beside the chat: a page (a small tool, form, game, diagram or layout), a document, or a chart. "
            "Use it when they ask for one, instead of pasting code or a long text in your answer. Not for short answers, and not for files in their folders."
        ),
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string", "description": "Short name. The same title again replaces it with a new version."},
            "kind": {"type": "string", "enum": list(KINDS)},
            "content": {"type": "string", "description": "page: one complete HTML file with its CSS and JavaScript inside, under 9,000 characters; nothing can load from the internet, nothing is remembered after closing, and there are no pop-ups (alert, confirm, prompt): show messages in the page. document: Markdown. Leave out for a chart."},
            "chart": {"type": "object", "description": "For kind chart only.", "properties": {
                "type": {"type": "string", "enum": ["bar", "line"]},
                "labels": {"type": "array", "items": {"type": "string"}},
                "series": {"type": "array", "items": {"type": "object", "properties": {"name": {"type": "string"}, "values": {"type": "array", "items": {"type": "number"}}}, "required": ["name", "values"]}},
                "unit": {"type": "string", "description": "Like $, % or km."},
                "note": {"type": "string", "description": "Where the numbers come from."},
            }},
        }, "required": ["title", "kind"]},
    },
    "change_artifact": {
        "description": "Change part of an artifact by replacing exact text. The old version is kept. Use it for any change to an existing artifact. With empty old_text, new_text is added at the end.",
        "parameters": {"type": "object", "properties": {"id": _WHICH, "old_text": {"type": "string"}, "new_text": {"type": "string"}}, "required": ["old_text", "new_text"]},
    },
    "read_artifact": {
        "description": "Read an artifact's current text, before changing it when you no longer have it.",
        "parameters": {"type": "object", "properties": {"id": _WHICH, "start_line": {"type": "integer", "description": "Default 1."}}},
    },
}


class ChatArtifacts:
    """The store as the lead sees it during a turn: only this chat's artifacts."""

    def __init__(self, store: ArtifactStore, chat: str) -> None:
        self.store = store
        self.chat = chat
        self.turn = secrets.token_hex(8)
        self.sitrep = False
        self.tries = 0
        self.read: Callable[[], str] | None = None

    def begin(self, said: str, read: Callable[[], str]) -> None:
        """said: the person's own words in this chat. read: everything that came from outside the model here."""
        self.sitrep = asked_for(said) or any(item["kind"] == "sitrep" for item in self.store.list(self.chat))
        self.read = read

    def tools(self) -> tuple[str, ...]:
        return (*ARTIFACT_TOOLS, SITREP_TOOL) if self.sitrep else ARTIFACT_TOOLS

    def _sitrep(self, args: dict[str, Any]) -> tuple[dict[str, Any], str, dict[str, Any]]:
        title = _title(NAMED_TWICE.sub("", str(args.get("title") or "")) or args.get("title"))
        read = self.read() if self.read else None
        old = next((item for item in self.store.list(self.chat) if item["kind"] == "sitrep" and item["title"].casefold() == title.casefold()), None)
        given = {key: value for key, value in args.items() if key not in ("title", "add")}
        try:
            if old:
                # Tidied first, so that the same item sent twice with add is seen to be the same.
                tidy = clean({"type": "event", **given})
                given = {key: tidy[key] for key in given if key in tidy}
                given = merged(json.loads(self.store.get(self.chat, old["id"])[1]["content"]), given, args.get("add") is True)
            report = clean(given)
            without_repeats(report)
            fixed = real_local_time(report) + (real_links(report, read) + real_positions(report, read) if read is not None else [])
            about = self.store.make(self.chat, title, "sitrep", report, self.turn)
            back = report_back(about["title"], report, read)
        except SitrepError as error:
            raise ArtifactError(str(error)) from None
        self.tries += 1
        again = ("Fix what is under fix: call make_sitrep with the same title and only the parts that change. A list you give replaces the old one. " if self.tries < 3
                 else "Don't call it again now. Tell the person what is still under fix. ")  # or a small model goes on polishing for minutes
        answer = {"id": about["id"], "version": about["version"], **back, **({"fixed": fixed} if fixed else {})}
        answer["shown"] = (again if "fix" in back else "") + (
            "The SITREP is beside the chat. Say in a sentence or two what it covers, that it is an unchecked draft, and that Save makes the PDF. Do not repeat its content.")
        return answer, f"{'Changed' if old else 'Made'} the SITREP “{about['title']}”" + (f" (version {about['version']})" if about["version"] > 1 else ""), {"id": about["id"], "title": about["title"], "artifact_kind": "sitrep", "version": about["version"]}

    def call(self, name: str, args: dict[str, Any], read_limit: int) -> tuple[dict[str, Any], str, dict[str, Any] | None]:
        """(answer for the model, line for the person, what to show beside the chat)."""
        if name == "read_artifact":
            item = self.store.find(self.chat, args.get("id"))
            version = item["versions"][-1]
            lines = version["content"].split("\n")
            try:
                start = max(1, int(args.get("start_line") or 1))
            except (TypeError, ValueError):
                start = 1
            text = "\n".join(lines[start - 1:])
            answer = {"id": item["id"], "title": item["title"], "kind": item["kind"], "version": version["n"], "text": text[:read_limit]}
            if len(text) > read_limit:
                answer["more"] = f"Cut here. Read on with start_line {start + text[:read_limit].count(chr(10))}."
            return answer, f"Read the artifact “{item['title']}”", None
        if name == SITREP_TOOL:
            return self._sitrep(args)
        note = ""
        if name == "make_artifact":
            kind = str(args.get("kind") or ("chart" if args.get("chart") else "page")).lower()
            content = args.get("chart") or args.get("content") if kind == "chart" else args.get("content")
            about = self.store.make(self.chat, args.get("title"), kind, content, self.turn)
        else:
            if self.store.find(self.chat, args.get("id"))["kind"] == "sitrep":  # its links and positions are checked there
                raise ArtifactError("Change a SITREP with make_sitrep and its title, giving only the parts that change.")
            about, note = self.store.change(self.chat, args.get("id"), str(args.get("old_text") or ""), str(args.get("new_text") or ""), self.turn)
        number = about["version"]
        answer = {"id": about["id"], "version": number, "shown": "It is beside the chat now. Say in a sentence what it is, and that you have not tried it out if it is a page with buttons; do not repeat its content."}
        if note:
            answer["note"] = note
        if about["kind"] == "page":
            source = self.store.get(self.chat, about["id"])[1]["content"]
            if re.search(r"\b(?:localStorage|sessionStorage|indexedDB)\b", source):
                answer["not_saved"] = "This page can't keep what is typed into it: it is gone when the page closes. Don't say that it saves."
            blocked = outside_links(source)
            if blocked:
                answer["problem"] = "These can't load, because the page has no internet: " + ", ".join(blocked) + ". Put what the page needs inside it with change_artifact."
        verb = "Made" if number == 1 and name == "make_artifact" else "Changed"
        return answer, f"{verb} the {about['kind']} “{about['title']}”" + (f" (version {number})" if number > 1 else ""), {"id": about["id"], "title": about["title"], "artifact_kind": about["kind"], "version": number}
