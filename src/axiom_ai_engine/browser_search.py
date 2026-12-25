"""Read a search engine's results page out of a browser window (see Desktop.search).

Only pure text work is here: which address to open, and which links on the page are results.
The page is untrusted: it decides neither where she goes next nor what the person is told.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from typing import Any, Iterable
from urllib.parse import parse_qs, quote_plus, urlsplit

MAX_QUERY = 300
MAX_RESULTS = 6
PER_SITE = 2  # a site's own tiles (weather, shares) would push out every other site
MAX_PAGE_CHARS = 3500
MAX_ADDRESS = 600


@dataclass(frozen=True)
class Engine:
    name: str
    page: str  # the results page; the search words come after it
    recent: str = ""  # what follows for the last day, week, month or year: its first letter

    def url(self, query: str, recent: str = "") -> str:
        return self.page + quote_plus(query) + (self.recent + recent[0] if recent and self.recent else "")

    def shows(self, address: str) -> bool:
        """This address is the engine's results page: not a consent, error or sign-in page."""
        try:
            at, page = urlsplit(address), urlsplit(self.page)
        except ValueError:
            return False
        return (at.scheme, at.hostname, at.path) == ("https", page.hostname, page.path) and "q" in parse_qs(at.query)


# Tried in this order: the next one only when the one before shows no results.
ENGINES = (
    Engine("DuckDuckGo", "https://duckduckgo.com/?q=", "&df="),
    Engine("Bing", "https://www.bing.com/search?q="),
)
NOT_A_TITLE = re.compile(r"›|://|^(?:read more|continue reading|sources?:)", re.I)
# A page that wants proof of a person. She never answers one.
ROBOT_CHECK = re.compile(r"captcha|unusual traffic|(?:are|you['\u2019]re) (?:a )?human|not a robot|bots use|complete the following challenge|verify (?:that )?you|one last step", re.I)
ERROR_PAGE = re.compile(r"\berror\b[^\n]{0,40}\b[45]\d\d\b|\b[45]\d\d\b[^\n]{0,20}\b(?:error|forbidden|not found)|too many requests|access denied|can['\u2019]t be reached", re.I)


def target(engine: Engine, address: str) -> str:
    """Where a link on the results page leads, or '' when it isn't a result (the engine's own
    pages and its ads all stay on the engine's address)."""
    try:
        parts = urlsplit(address.strip())
        host, own = (parts.hostname or "").lower(), (urlsplit(engine.page).hostname or "").removeprefix("www.")
        if engine.name == "Bing" and host == "www.bing.com" and parts.path == "/ck/a":  # its result links go through a counter
            coded = parse_qs(parts.query).get("u", [""])[0]
            if not coded.startswith("a1"):
                return ""
            coded = coded[2:]
            address = base64.urlsafe_b64decode(coded + "=" * (-len(coded) % 4)).decode("utf-8")
            parts = urlsplit(address)
            host = (parts.hostname or "").lower()
    except ValueError:  # also a bad code or bad letters
        return ""
    if parts.scheme not in ("http", "https") or "." not in host or parts.username or host == own or host.endswith("." + own):
        return ""
    address = address.strip()
    if re.search(r"[\s\x00-\x1f<>\"]", address) or len(address) > MAX_ADDRESS:
        return ""
    return address.replace("(", "%28").replace(")", "%29")  # so it can stand in a [name](address) link


def results(engine: Engine, links: Iterable[tuple[str, str]]) -> list[dict[str, Any]]:
    """[(name, address)] from the page, as the pages found. Engines link a result several times
    (its site, its title, "Read more"): the first name that reads like a title stands."""
    found: dict[str, str] = {}
    sites: dict[str, int] = {}
    for name, address in links:
        url = target(engine, address)
        if not url:
            continue
        site = urlsplit(url).hostname or ""
        if url not in found:
            if sites.get(site, 0) >= PER_SITE:
                continue
            sites[site] = sites.get(site, 0) + 1
        name = " ".join(name.split())
        title = name if " " in name and not NOT_A_TITLE.search(name) else ""
        found[url] = found.get(url) or title
    return [{"title": (title or urlsplit(url).hostname or "")[:200], "url": url} for url, title in found.items()][:MAX_RESULTS]
