"""Look things up online when the assistant doesn't know: the rules around the Web plugin's search.

The search itself is in plugin_web.py. What is decided here, in code and not by the model:

- When she should have searched: the person asked for it ("look it up online"), or her answer says
  she doesn't know or can't check. Small models often say that with a search tool right there.
- What may go out without a question. With Settings > Looking things up on, a search goes ahead by
  itself, unless the chat has touched something personal (files, the screen, another tool's answer)
  or the search words hold a name or number that is in her memory or notes and that the person did
  not type. Then the person sees the exact words first. A search that looks like it holds a key is
  refused. Opening a page goes ahead only for an address the search itself returned.
- An old copy of a page is asked for by its address, which goes to the Internet Archive. That goes
  ahead for an address the search returned or the person typed. Any other address is shown first,
  and so is a typed one that looks like a private link.
- Where an answer came from: the addresses the search returned, never one the model made up.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from .claude_line import SECRETS
from .remote import ModelKey

SEARCH_TOOL = "p_web__web_search"
PAGE_TOOL = "p_web__fetch_url"
OLD_TOOL = "p_web__old_page"
KEY_FILE = "web_search_key"

# Tools that bring nothing personal into the chat. Any tool not named here does, so a new tool
# is treated as personal until someone decides otherwise.
IMPERSONAL_TOOLS = {SEARCH_TOOL, PAGE_TOOL, OLD_TOOL, "calculate", "update_tasks", "use_skill", "gpu_status", "remember", "wake_other_computer"}

LOOKUP_RULES = (
    "\n\nLooking things up online: you CAN search the internet with " + SEARCH_TOOL + ". When you don't know something, are not sure, or it "
    "may have changed (news, prices, weather, opening hours, results, versions, who holds a job), search before you answer. Don't guess, "
    "and don't say you have no internet. What you know well needs no search. Never search for things about the person, their files or their "
    "notes, and never put private details in the search words. If the results don't hold the answer, open the best one with " + PAGE_TOOL + ". "
    "Answer from what you found, and name the source as a link: [site name](address), using only addresses from the results. A page says what "
    "its writer claims: if sources disagree, or only one weak source has it, say so. If you find nothing, say that. "
    "For what a page said on an earlier date, or a page that is gone, use " + OLD_TOOL + ". Give the date the copy was saved. A copy shows what "
    "the page said then, not that it was true, and finding no copy proves nothing."
)
ASKED_NOTE = f"(The person wants this looked up online. Search with {SEARCH_TOOL} before you answer.)"
UNSURE_NOTE = (
    f"(You were about to say you don't know or can't check. If this is something public, search for it now with {SEARCH_TOOL}. "
    "If it is about the person, their files or this chat, don't search: just say you don't know.)"
)

_PRIVATE_PLACE = r"(?:notes?|files?|folders?|vault|memory|documents?|drive|computer|catatan|berkas)"
_ASKS = re.compile(
    r"\b(?:search|look|check|find|browse)\b[^.?!\n]{0,60}\b(?:online|(?:the |on )(?:web|internet|net))\b"
    r"|\b(?:web|internet|online) search\b|\bsearch (?:the )?(?:web|internet)\b"
    r"|^\W*(?:(?:hey|ok|okay|please|sam|can you|could you|will you|just)[\s,]+)*(?:google|look up)\s+\w"
    r"|\blook (?:it|this|that|them) up\b"
    r"|\bcari(?:kan)?\b[^.?!\n]{0,60}\bdi (?:internet|web|google)\b",
    re.IGNORECASE,
)
_NOT_ASKED = re.compile(r"\b(?:don['\u2019]?t|do not|without|never|no need to|jangan)\s+(?:\w+\s+){0,2}(?:search|look|check|google|brows|cari)", re.IGNORECASE)
_UNSURE = re.compile(
    r"\bI(?:['\u2019]m| am)? (?:do not|don['\u2019]?t|not) (?:actually |really )?(?:know|sure|certain|aware of)\b"
    r"|\bI (?:do not|don['\u2019]?t) have (?:any |the |enough |specific |reliable )*(?:real[- ]?time|current|live|up[- ]to[- ]date|recent|latest|access|information|info|data|details)\b"
    r"|\bI (?:can(?:no|['\u2019])t|am unable to|am not able to|['\u2019]m unable to|['\u2019]m not able to) (?:currently |directly )?(?:check|verify|confirm|browse|search|look (?:it|that|this) up|access|provide (?:real|current|live|up))"
    r"|\bmy (?:knowledge|training)(?: data)? (?:ends|stops|is limited|only goes|cut[- ]?off|was last)|\bas of my last (?:update|training)|\bknowledge cut[- ]?off\b"
    r"|\bsaya (?:tidak|belum) (?:tahu|yakin|memiliki|punya|bisa memeriksa)\b",
    re.IGNORECASE,
)
_PERSONAL = re.compile(rf"\byour?\b[^.!?\n]{{0,40}}\b{_PRIVATE_PLACE}\b|\babout you\b|\byou (?:haven['\u2019]?t|have not|didn['\u2019]?t|did not)\b|\b{_PRIVATE_PLACE} Anda\b", re.IGNORECASE)


def asks_to_look_up(text: str) -> bool:
    """The person said to look online. "Look it up in my notes" is not that."""
    text = str(text or "")
    if not _ASKS.search(text) or _NOT_ASKED.search(text):
        return False
    return not re.search(rf"\bmy (?:\w+ )?{_PRIVATE_PLACE}\b", text, re.IGNORECASE)


def says_unsure(text: str) -> bool:
    """The answer says she doesn't know or can't check something that could be public."""
    for sentence in re.split(r"(?<=[.!?])\s+|\n", str(text or "")):
        if _UNSURE.search(sentence) and not _PERSONAL.search(sentence):
            return True
    return False


def clean_query(value: Any) -> str:
    return " ".join(str(value or "").split())


def holds_secret(query: str) -> bool:
    return bool(SECRETS.search(query))


def private_words(query: str, personal: str, said: str) -> list[str]:
    """Names and numbers in the search that stand in the person's notes or memory, and that the
    person didn't type themselves. Ordinary words don't count, nor do years."""
    lower = set(re.findall(r"\b[^\W\dA-Z_][^\W\d_]*\b", personal))
    known = set()
    for word in re.findall(r"\w+", personal):
        if len(word) < 3 or re.fullmatch(r"(?:19|20)\d\d", word):
            continue
        if any(ch.isdigit() for ch in word) or (word[0].isupper() and word.lower() not in lower):
            known.add(word.lower())
    typed = {word.lower() for word in re.findall(r"\w+", said)}
    return [word for word in dict.fromkeys(re.findall(r"\w+", query)) if word.lower() in known and word.lower() not in typed]


_LINK_CODE = re.compile(r"(?=\w*\d)(?=\w*[A-Za-z])\w{20,}")
_OLD_LINK = re.compile(r"Link: (https://web\.archive\.org/web/\d{14}/\S+)\n")


def old_page_warning(url: str, found: dict[str, str], notes: str, said: str, personal: bool) -> str | None:
    """What to tell the person before this address goes to the archive. "" when it may just go,
    None when it needs the ordinary question."""
    if url in found:
        return ""  # the search returned it, so it carries nothing of the person's
    words = private_words(url, notes, said)
    if words:
        return f"This address holds something from your notes or memory that you didn't type: {', '.join(words)}."
    if "?" in url or _LINK_CODE.search(url):
        return "This looks like it could be a private link. The Internet Archive would get the whole address."
    bare = re.sub(r"^https?://", "", url, flags=re.IGNORECASE).rstrip("/").lower()
    if bare and bare in said.lower():
        return ""
    return "This chat has your files or other things of yours in it. Check that the address gives nothing private away." if personal else None


def old_link(text: str) -> str:
    """The archive's address of the copy, from the plugin's own first line."""
    match = _OLD_LINK.match(text)
    return match[1] if match else ""


def site(url: str) -> str:
    return re.sub(r"^www\.", "", urlsplit(url).hostname or "")


def sources_line(text: str, found: dict[str, str], opened: list[str]) -> str:
    """Added under an answer that names none of the pages it came from. Says only what the app
    knows: which pages were looked at, not which one an answer rests on."""
    if not found or any(url in text for url in found):
        return ""
    urls = [url for url in dict.fromkeys(opened + list(found)) if url.startswith("https://")][:3]
    return "Pages looked at: " + ", ".join(f"[{site(url)}]({url})" for url in urls) if urls else ""


class SearchKey(ModelKey):
    """The person's own search key, in its own file: never in the settings, shown or logged."""

    def __init__(self, home: Any) -> None:
        self.path = home / KEY_FILE
