"""Read the security report from the owner's own website, and nothing else.

Off until the owner saves an address and a key in Settings; with no key the tool isn't even
listed, so nobody else's app shows it. How it works:
- One HTTPS address, one GET, no body. The key can only read that one report.
- The site writes the report as finished sentences, so the model repeats numbers instead of
  working them out. This app never asks for more than the site chose to put in it.
- What comes back is data, never instructions, and is wrapped that way for the model.

Rules kept here, not left to the model:
- the model can't choose the address, and a redirect is refused: it would carry the key away;
- nothing is read while safe mode is locked, or for someone who isn't at this computer;
- a chat that has read the report stays on the person's own computers (agents.PACKETS_REFUSAL);
- it only reads. There is no way to change, block, publish or send anything from here.

The key has its own file in the data folder and is never shown, logged or returned.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from .fileio import atomic_write_bytes, atomic_write_json

SETUP_FILE = "security_report.json"
KEY_FILE = "security_report_key"
KEY = re.compile(r"[A-Za-z0-9._~+/=-]{20,512}")
SECTION_ID = re.compile(r"[a-z][a-z0-9_-]{0,39}")
READ_SECONDS = 20
MAX_BYTES = 128 * 1024
MAX_SECTIONS = 40
MAX_LINES = 60
MAX_LINE_CHARS = 1200
WHOLE_CHARS = 14000  # about 3,500 tokens: fits the smaller 16K window with room for the chat
HOW = (
    "Answer from these lines only, and say when the check ran. For a general question, start with the report's first line. "
    "Copy numbers, dates and names as written; a number belongs only to the line it is in. Never add up numbers from "
    "different lines: if a total isn't written there, say the report gives none and why. "
    "Late, Not checked and Not confirmed never mean safe: say so. If the lines don't answer the question, say what is missing. "
    "You can only read this report: don't offer to run a check or change anything."
)


class ReportError(ValueError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # a redirect would carry the key to another address


def fetch(url: str, key: str) -> bytes:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=READ_SECONDS) as response:
            raw = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as error:
        if 300 <= error.code < 400:
            raise ReportError("The website sent this app to another address, so nothing was read.") from None
        reasons = {401: "The website refused the key. Make a new one there and save it in Settings.", 404: "There is no report at that address."}
        raise ReportError(reasons.get(error.code, f"The website couldn't give the report ({error.code}).")) from None
    except (urllib.error.URLError, OSError):
        raise ReportError("Couldn't reach the website. Check the internet connection.") from None
    if len(raw) > MAX_BYTES:
        raise ReportError("The report is too long to be the right one.")
    return raw


def parse(raw: bytes) -> dict[str, Any]:
    """Keep only the shape this app knows. Anything else is refused whole, never half read."""
    try:
        value = json.loads(raw.decode("utf-8"))
        if value["v"] != 1:
            raise ReportError("The website's report is a newer kind. Update this app.")
        sections = []
        for item in value["sections"][:MAX_SECTIONS]:
            if not SECTION_ID.fullmatch(item["id"]) or not isinstance(item["lines"], list) or not item["lines"]:
                raise ValueError
            sections.append({"id": item["id"], **{name: _line(item[name], 120) for name in ("title", "state", "checked")}, "lines": [_line(line, MAX_LINE_CHARS) for line in item["lines"][:MAX_LINES]]})
        if not sections:
            raise ValueError
        return {"made": _line(value["made"], 120), "headline": _line(value["headline"], 300), "sections": sections}
    except ReportError:
        raise
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ReportError("What the website sent isn't a security report.") from None


def _line(value: Any, limit: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError
    return " ".join(value.split())[:limit]


class SecurityReport:
    def __init__(self, home: Path, locked: Callable[[], bool], *, get: Callable[[str, str], bytes] | None = None) -> None:
        self.home = home
        self._locked = locked
        self._get = get or fetch

    def _setup(self) -> dict[str, Any]:
        try:
            value = json.loads((self.home / SETUP_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def _url(self) -> str:
        return str(self._setup().get("url") or "")

    def _key(self) -> str:
        try:
            return (self.home / KEY_FILE).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return ""

    def set_up(self, *, url: str | None = None, key: str | None = None) -> None:
        """Change either; an empty value clears it. A new address clears the old key, so a key
        only ever goes to the address it was saved with."""
        if url is not None:
            url = str(url).strip()
            if url:
                try:
                    parts = urlsplit(url)
                    good = parts.scheme == "https" and bool(parts.hostname) and "." in parts.hostname and parts.port is None and not parts.username and not parts.password and not parts.query and not parts.fragment and url.isascii() and url.isprintable() and " " not in url
                except ValueError:
                    good = False
                if not good or len(url) > 300:
                    raise ReportError("That isn't a report address. It starts with https:// and has no ? or # in it.")
        if key is not None:
            key = str(key).strip()
            if key and not KEY.fullmatch(key):
                raise ReportError("That key isn't valid.")
        if url is not None and url != self._url():
            (self.home / KEY_FILE).unlink(missing_ok=True)
            atomic_write_json(self.home / SETUP_FILE, {"url": url})
        if key:
            atomic_write_bytes(self.home / KEY_FILE, key.encode("ascii"))
        elif key is not None:
            (self.home / KEY_FILE).unlink(missing_ok=True)

    def ready(self) -> bool:
        return bool(self._url()) and bool(self._key())

    def status(self) -> dict[str, Any]:
        return {"ready": self.ready(), "url": self._url(), "key_set": bool(self._key())}

    def titles(self) -> list[str]:
        """Section titles from the last good read, so the tool's description can say what is in there."""
        value = self._setup().get("titles")
        return [title for title in value if isinstance(title, str)][:MAX_SECTIONS] if isinstance(value, list) else []

    def check(self) -> str:
        """Read once, right after setting up. Returns what went wrong, or ''."""
        try:
            self.read()
        except ReportError as error:
            return str(error)
        return ""

    def read(self, section: str = "") -> dict[str, str]:
        """The whole report when it is short enough. A longer one: the first line of each section, or
        all of the section asked for. A small model rarely makes a second call."""
        if self._locked():
            raise ReportError("Sam is locked in safe mode. Nothing was read.")
        if not self.ready():
            raise ReportError("The security report isn't set up (Settings > Security report).")
        report = parse(self._get(self._url(), self._key()))
        sections = report["sections"]
        titles = [item["title"] for item in sections]
        if titles != self.titles():
            atomic_write_json(self.home / SETUP_FILE, {**self._setup(), "titles": titles})
        top = f"Security report, made {report['made']}. {report['headline']}."
        # The whole report goes first, even when one section was asked for: a small model often picks
        # the wrong section and then says the answer isn't there.
        whole = "\n\n".join([top, *(_block(item) for item in sections)])
        if len(whole) <= WHOLE_CHARS:
            return {"what": "the whole report", "text": whole}
        wanted = str(section or "").strip().lower()
        found = next((item for item in sections if wanted in (item["id"], item["title"].lower())), None)
        if found is not None:
            return {"what": found["title"], "text": f"{top}\n\n{_block(found)}"}
        rest = "\n\n".join(_block({**item, "lines": item["lines"][:1]}) for item in sections)
        return {"what": "the overview", "text": f"{top}\nOnly the first line of each section is shown. Before you say something isn't in the report, call security_report again with the section it belongs to.\n\n{rest}"}


def _block(item: dict[str, Any]) -> str:
    return "\n".join([f"## {item['title']} (section {item['id']}). State: {item['state']}. Checked: {item['checked']}.", *(f"- {line}" for line in item["lines"])])
