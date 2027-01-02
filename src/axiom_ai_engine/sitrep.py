"""SITREPs: the one-page situation report Claude's scripts make, now made from what Sam writes.

Sam gives the words and the sources. This file checks them, looks up the places, draws the map,
computes MGRS, lays out the page (plus a second one for the timeline) and prints the PDF with the
Edge or Chrome already on the computer, with the network switched off for it. Kept as an artifact
of kind "sitrep" (artifacts.py): the same versions, panel and Save button.

It is a draft until a person says it was checked, and says so on the page. A missing source is
printed as missing. Nothing here publishes anything.
"""

from __future__ import annotations

import base64
import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from .sitrep_map import DATA, both, draw, find_country, find_place

TYPES = {"weekly": ("Weekly SITREP", "Collection summary, 7 days"), "daily": ("24-hour SITREP", "Collection summary, 24 h"), "event": ("Event SITREP", "Collection summary")}
TEXTS = {"time": 60, "local_time": 160, "period": 200, "bottom_line": 1400, "other_places_mean": 60, "map_note": 500, "method": 900}
# list field -> (most items, {part: longest})
LISTS: dict[str, tuple[int, dict[str, int]]] = {
    "places": (8, {"place": 60, "note": 90}),
    "numbers": (8, {"value": 24, "means": 160}),
    "claims": (10, {"claim": 120, "who": 160}),
    "events": (24, {"area": 60, "place": 60, "side": 12, "text": 900}),
    "timeline": (40, {"when": 30, "what": 300}),
    "sources": (60, {"name": 60, "url": 800}),
}
PLAIN_LISTS = {"about": (6, 40), "other_places": (24, 60), "observations": (10, 400), "not_known": (10, 400)}
NAMED_TWICE = re.compile(r"[\s:·,-]*\b(?:weekly|daily|event|24[\s-]?hour)?\s*(?:sit[\s-]?rep|situation report)\s*$", re.I)  # the page adds it itself
_NAME = r"(?:sit[\s-]?reps?|situation(?:al)? reports?)"
_SITREP = re.compile(rf"\b{_NAME}\b", re.I)
_MAKE = re.compile(rf"\b(?:make|making|write|writing|create|build|produce|draft|prepare|generate|compile|do|give|get|need|want|like|turn|put|update|change|redo|finish|format|lay)\b(?P<between>[^.?!;]{{0,120}}?)\b{_NAME}\b", re.I)
# "write an email about the sitrep", "I need you to read this sitrep", "draft only the last section of the sitrep"
_ELSE = re.compile(r"\bfrom\s+(?:\w+\s+){0,2}$|\b(?:about|whether|only the|just the|sections?|parts?|paragraph|block|header|lines?|bluf|gaps|opinion|caption|post|read|reading|check|review|proofread|summari[sz]e|summary|translate|explain|send|find|open|email|question|know|mean|means|understand|title|headline)\b", re.I)
_QUESTION = re.compile(r"^\W*(?:what|why|when|who|which|where|how|is|are|was|were|does|do (?:you|i|we|they)|did|has|have|explain|define|tell me)\b|\bhow (?:to|do|does|you|i|we)\b", re.I)
_TEXT_ONLY = re.compile(r"\b(?:one|two|three|a few|few|single|short)[\s-](?:lines?|sentences?|words?)\b|\b(?:text only|only text|just (?:the )?text|plain text|in the chat|as text|no (?:pdf|map|page))\b|\b(?:don['\u2019]?t|do not|never) (?:make|write|create|build|do)\b", re.I)
URL = re.compile(r"https?://[^\s\"<>]+")
# A report may be read months later: the date or the time, never "today". Quoted words are the speaker's own.
TIME_WORDS = re.compile(r"\b(?:(?:about|just|right|as of|until|by) now|currently|at the moment|at present|today|tonight|yesterday|tomorrow|overnight|recently|(?:last|this|next|past) (?:night|morning|afternoon|evening|week|weekend|month|year)|(?:minutes?|hours?|days?|weeks?|months?) ago)\b", re.I)
JUDGEMENT = re.compile(r"\b(?:likely|unlikely|probabl[ey]|we assess|almost certainly)\b", re.I)
OUTLETS = re.compile(r"\b(?:t[üu]rkiye|usa|russia|india|arab|egypt) today\b", re.I)


class SitrepError(ValueError):
    pass


def asked_for(said: str) -> bool:
    """The person asked for a SITREP to be made, in one of their sentences. Naming one isn't enough."""
    for sentence in re.split(r"(?<=[.?!])\s+|\n+", said):
        if not _SITREP.search(sentence) or _QUESTION.search(sentence) or _TEXT_ONLY.search(sentence):
            continue
        if any(not _ELSE.search(found["between"]) for found in _MAKE.finditer(sentence)):
            return True
        if len(sentence.split()) <= 8 and re.search(rf"^\W*(?:(?:a|an|weekly|daily|event|24[\s-]?h(?:ou)?r|new)\s+)*{_NAME}\b(?=\s*(?:$|[,:!.]|please|on|for|about))|\b{_NAME}\W*(?:please\W*)?$", sentence, re.I) and not _ELSE.search(sentence.split("sit")[0]):
            return True  # "Sudan sitrep please"
    return False


# ---- checking what the model wrote ---------------------------------------------------
def _words(value: Any, limit: int) -> str:
    if isinstance(value, (dict, list)):
        raise SitrepError("That should be plain words: " + json.dumps(value, ensure_ascii=False)[:80])
    text = " ".join(str("" if value is None else value).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def dtg(value: str) -> str:
    """2027-01-01T23:45Z -> 012345Z JAN 27. A time that is already a DTG, or is unreadable, stays."""
    try:
        at = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return value
    if at.tzinfo:
        at = at.astimezone(timezone.utc)
    return f"{at:%d%H%M}Z {('JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC')[at.month - 1]} {at:%y}"


def clean(raw: Any) -> dict[str, Any]:
    """The report as plain data, or a SitrepError that says what to fix."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as error:
            raise SitrepError(f"The SITREP's data is no longer valid JSON ({error.msg}, line {error.lineno}). Change it with make_sitrep.") from None
    if not isinstance(raw, dict):
        raise SitrepError("A SITREP is made with make_sitrep.")
    out: dict[str, Any] = {"type": str(raw.get("type") or "event").lower()}
    if out["type"] not in TYPES:
        raise SitrepError("type is weekly, daily or event.")
    for key, limit in TEXTS.items():
        if text := _words(raw.get(key), limit):
            out[key] = text
    out["time"] = dtg(out.get("time") or datetime.now(timezone.utc).isoformat())
    for key, (most, limit) in PLAIN_LISTS.items():
        values = raw.get(key) or []
        values = [values] if isinstance(values, str) else values
        if not isinstance(values, list):
            raise SitrepError(f"{key} is a list.")
        if len(values) > most:
            raise SitrepError(f"{key} holds up to {most}. Keep the ones that matter most.")
        if kept := [text for value in values if (text := _words(value, limit))]:
            out[key] = kept
    for key, (most, parts) in LISTS.items():
        values = raw.get(key) or []
        if not isinstance(values, list) or not all(isinstance(value, dict) for value in values):
            raise SitrepError(f"{key} is a list of items with {', '.join(parts)}.")
        if len(values) > most:
            raise SitrepError(f"{key} holds up to {most}. Keep the ones that matter most.")
        kept = []
        for value in values:
            item: dict[str, Any] = {part: text for part, limit in parts.items() if (text := _words(value.get(part), limit))}
            if not item:
                continue
            if key in ("events", "timeline"):
                given = value.get("sources") if isinstance(value.get("sources"), list) else [value.get("sources")]
                item["sources"] = list(dict.fromkeys(int(number) for number in given if str(number).strip().isdigit()))[:8]
            if key == "timeline":
                item["new"] = value.get("new") is True
            if key == "places" and value.get("at"):
                item["at"] = _position(value["at"], item.get("place", ""))
            kept.append(item)
        if kept:
            out[key] = kept
    return out


def _position(value: Any, place: str) -> list[float]:
    try:
        lat, lon = (float(part) for part in (value if isinstance(value, list) else str(value).split(",")))
    except (TypeError, ValueError):
        raise SitrepError(f"at is [latitude, longitude] in degrees, for {place or 'the place'}.") from None
    if not (-80 <= lat <= 84 and -180 <= lon <= 180):
        raise SitrepError(f"{lat}, {lon} is not a position this map can show (latitude first).")
    return [lat, lon]


# What makes an item the same one when it is sent again with other details.
SAME = {"places": ("place",), "numbers": ("means",), "claims": ("claim", "who"), "events": ("place", "text"), "timeline": ("what",)}


def _when(text: str) -> tuple[str, ...]:
    """(day and month, clock times), so that '1 Jan' and '1 January 2027' are the same day."""
    text = text.casefold()
    if iso := re.search(r"\b\d{4}-(\d\d)-(\d\d)\b", text):
        day = f"{int(iso[2])} {'jan feb mar apr may jun jul aug sep oct nov dec'.split()[int(iso[1]) - 1]}" if 1 <= int(iso[1]) <= 12 else text
    elif found := re.search(r"\b(\d{1,2}) ([a-z]{3})|\b([a-z]{3})[a-z]* (\d{1,2})\b", text):
        day = f"{int(found[1] or found[4])} {found[2] or found[3]}"
    else:
        day = text
    return (day, *re.findall(r"\b\d{2}:?\d{2}z\b", text))


def _same(key: str, one: dict[str, Any], two: dict[str, Any]) -> bool:
    if key == "timeline" and _when(one.get("when", "")) != _when(two.get("when", "")):
        return False
    a, b = (" ".join(re.findall(r"\w+", " ".join(item.get(part, "") for part in SAME[key]).casefold())) for item in (one, two))
    if a == b:
        return True
    # The same sentence with a word changed is the same event; another figure is another event.
    return key in ("events", "timeline") and re.findall(r"\d+", a) == re.findall(r"\d+", b) and min(len(a), len(b)) > 30 and SequenceMatcher(None, a, b, autojunk=False).ratio() >= 0.92


def _once(key: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each item once, where it first stood, with its newest details."""
    out: list[dict[str, Any]] = []
    for item in items:
        at = next((at for at, one in enumerate(out) if _same(key, one, item)), None)
        if at is None:
            out.append(item)
        else:
            out[at] = {**item, **({"new": True} if item.get("new") or out[at].get("new") else {})}
    return out


def merged(old: dict[str, Any], new: dict[str, Any], add: bool) -> dict[str, Any]:
    """Parts that are given replace the old ones; with add, lists grow instead. The same item twice is one."""
    out = dict(old)
    for key, value in new.items():
        if add and isinstance(value, list) and isinstance(old.get(key), list):
            out[key] = old[key] + [item for item in value if item not in old[key]]
        elif value not in (None, "", []):
            out[key] = value
    return out


def without_repeats(report: dict[str, Any]) -> None:
    for key in SAME:
        if key in report:
            report[key] = _once(key, report[key])


# Hours from UTC. Some letters stand for more than one zone; then the clock she wrote has to settle it.
ZONES: dict[str, tuple[float, ...]] = {
    "UTC": (0,), "GMT": (0,), "WET": (0,), "WEST": (1,), "CET": (1,), "CEST": (2,), "EET": (2,), "EEST": (3,), "MSK": (3,), "TRT": (3,), "WAT": (1,), "CAT": (2,), "SAST": (2,), "EAT": (3,),
    "IDT": (3,), "IRST": (3.5,), "GST": (4,), "AFT": (4.5,), "PKT": (5,), "NPT": (5.75,), "MMT": (6.5,), "ICT": (7,), "WIB": (7,), "WITA": (8,), "WIT": (9,), "HKT": (8,), "PHT": (8,), "SGT": (8,), "MYT": (8,),
    "JST": (9,), "KST": (9,), "ChST": (10,), "AEST": (10,), "AEDT": (11,), "ACST": (9.5,), "AWST": (8,), "NZST": (12,), "NZDT": (13,), "EST": (-5,), "EDT": (-4,), "CDT": (-5,), "MST": (-7,), "MDT": (-6,), "PST": (-8,), "PDT": (-7,),
    "AKST": (-9,), "AKDT": (-8,), "HST": (-10,), "BRT": (-3,), "ART": (-3,), "COT": (-5,), "VET": (-4,), "IST": (5.5, 2, 1), "CST": (-6, 8, -5), "AST": (3, -4), "BST": (1, 6),
}
_ZONE = re.compile(r"(?:(?P<clock>\b\d{1,2}:?\d{2})\s*(?:hrs?\s*)?\(?)?(?P<zone>\b(?:UTC|GMT)\s?[+\u2212-]\s?\d{1,2}(?::?\d{2})?\b|\b(?:" + "|".join(ZONES) + r")\b)")


def real_local_time(report: dict[str, Any]) -> list[str]:
    """The local time is worked out from the report's own time. She names the zone; her clock isn't used."""
    text = report.get("local_time")
    try:
        at = datetime.strptime(report["time"], "%d%H%MZ %b %y")
    except ValueError:
        return []  # problems() asks for a proper time first
    if not text:
        return []
    shown: dict[float, str] = {}
    for found in _ZONE.finditer(text):
        name = re.sub(r"\s", "", found["zone"]).replace("\u2212", "-")
        if offset := re.fullmatch(r"(?:UTC|GMT)([+-])(\d{1,2}):?(\d{2})?", name):
            hours = (int(offset[2]) + int(offset[3] or 0) / 60) * (-1 if offset[1] == "-" else 1)
            fits = [hours] if -12 <= hours <= 14 else []
        else:
            fits = list(ZONES[name])
            if len(fits) > 1:
                clock = (found["clock"] or "").replace(":", "").zfill(4)
                fits = [hours for hours in fits if f"{at + timedelta(hours=hours):%H%M}" == clock]
        if fits and fits[0] not in shown:
            shown[fits[0]] = f"{at + timedelta(hours=fits[0]):%Y-%m-%d %H:%M} {name}"
    right = " · ".join(shown.values())
    if right == text:
        return []
    if right:
        report["local_time"] = right
        return [f"local_time is now {right}, worked out from the report's time."]
    del report["local_time"]
    return [f"local_time '{text}' is taken out: I can't tell which zone it is. Give it like UTC+3 or EAT."]


def placed(report: dict[str, Any]) -> dict[str, Any]:
    """Where everything goes on the map, and what had no place."""
    focus, problems = [], []
    for name in report.get("about", []):
        country = find_country(name)
        if country is None:
            problems.append(f"about: '{name}' is not a country I know.")
        elif country not in focus:
            focus.append(country)
    marks: list[dict[str, Any]] = []
    for item in report.get("places", []):
        name = item.get("place", "")
        known = find_place(name, focus)
        title = name.partition(",")[0].strip() or "Place"
        mark = {"mark": "ABCDEFGH"[len(marks)], "title": title, "note": item.get("note", ""), "place": name}
        if "at" in item:
            mark.update(lat=item["at"][0], lon=item["at"][1], found="the position in the source")
            if known and known["same_name"] and abs(known["lat"] - mark["lat"]) + abs(known["lon"] - mark["lon"]) > 0.5:
                problems.append(f"{title}: the position in the source is not near {known['name']}, {known['country']} ({known['lat']:.2f}, {known['lon']:.2f}). Tell the person.")
        elif known:
            mark.update(lat=known["lat"], lon=known["lon"], found=f"{known['name']}, {known['country']}")
            if not known["same_name"]:
                problems.append(f"{title}: I put it at {known['name']}, {known['country']}, which also goes by that name. Tell the person, or name another town nearby.")
        else:
            problems.append(f"{title}: not in the list of towns, so it is not on the map. Name the nearest town instead.")
            continue
        if twin := next((one for one in marks if abs(one["lat"] - mark["lat"]) + abs(one["lon"] - mark["lon"]) < 0.02), None):
            problems.append(f"{title} and {twin['title']} are on the same spot. Keep one of them.")
        marks.append(mark)
    dots, lost = [], []
    for name in report.get("other_places", []):
        known = find_place(name, focus)
        if known is None:
            lost.append(name)
        elif not any(abs(known["lat"] - mark["lat"]) + abs(known["lon"] - mark["lon"]) < 0.02 for mark in marks):
            dots.append({"name": name.partition(",")[0].strip(), "lat": known["lat"], "lon": known["lon"], "found": f"{known['name']}, {known['country']}"})
    if lost:
        problems.append(f"No dot for {', '.join(lost)}: not in the list of towns. Leave them out of other_places.")
    return {"focus": focus, "marks": marks, "dots": dots, "problems": problems}


def problems(report: dict[str, Any], spots: dict[str, Any], was_read: Callable[[str], bool] | None = None) -> list[str]:
    """What is wrong or missing, most important first, in words the model can act on."""
    out = []
    sources = report.get("sources", [])
    for number, source in enumerate(sources, 1):
        if not URL.fullmatch(source.get("url", "")):
            out.append(f"Source {number} ({source.get('name', 'no name')}) has no web address.")
        elif was_read is not None and not was_read(source["url"]):
            out.append(f"Source {number}: {source['url'][:120]} is nowhere in what you read in this chat. Never write an address from memory: open the page, or take the source out.")
    for key, name in (("events", "text"), ("timeline", "what")):
        for number, item in enumerate(report.get(key, []), 1):
            start = f"{key} {number} ({item.get(name, '')[:40]}…)"
            if not [one for one in item["sources"] if 1 <= one <= len(sources)]:
                out.append(f"{start} has no source, and the page says so. Give the number of its source, or leave it out.")
            elif any(not 1 <= one <= len(sources) for one in item["sources"]):
                out.append(f"{start} names a source number that isn't in the list.")
    for key, ask in (("bottom_line", "bottom_line"), ("events", "events"), ("places", "places for the map"), ("numbers", "numbers"), ("observations", "observations"), ("not_known", "not_known")):
        if not report.get(key):
            out.append(f"Still missing: {ask}.")
    if not re.fullmatch(r"\d{6}Z [A-Z]{3} \d{2}", report["time"]):
        out.append(f"time '{report['time']}' should be like 2027-01-01T23:45Z.")
    if report.get("timeline") and not any(item["new"] for item in report["timeline"]):
        out.append("The timeline marks nothing as new. Set new on what happened in this period.")
    out += spots["problems"]
    for where, text in _all_text(report):
        said = OUTLETS.sub(" ", re.sub(r"[“\"][^”\"]*[”\"]", " ", text))
        if found := TIME_WORDS.search(said):
            out.append(f"{where}: '{found[0]}' means nothing later. Give the date or time.")
        if found := JUDGEMENT.search(said):
            out.append(f"{where}: '{found[0]}' is a judgement. Say who said it, or state only what was reported.")
    return out


def _all_text(report: dict[str, Any]) -> list[tuple[str, str]]:
    out = [(key, report[key]) for key in ("bottom_line", "map_note", "period") if key in report]
    for key in ("observations", "not_known"):
        out += [(f"{key} {number}", text) for number, text in enumerate(report.get(key, []), 1)]
    for key, part in (("events", "text"), ("timeline", "what"), ("places", "note"), ("numbers", "means"), ("claims", "claim")):
        out += [(f"{key} {number}", item.get(part, "")) for number, item in enumerate(report.get(key, []), 1)]
    return out


def real_positions(report: dict[str, Any], read: str) -> list[str]:
    """A position counts only if both its numbers stand in what was read here. Asked for one, the 9B
    made up all eight, with MGRS to match; the list of towns is right and a guess never is."""
    dropped = []
    for item in report.get("places", []):
        if "at" in item and not all(re.search(rf"(?<![\d.]){re.escape(f'{abs(number)}')}", read) and "." in f"{number}" and len(f"{number}".partition(".")[2]) >= 2 for number in item["at"]):
            del item["at"]
            dropped.append(item.get("place", ""))
    return [f"I left out the position you gave for {', '.join(dropped)}: it is in nothing you read. The list of towns is used. Don't send at again."] if dropped else []


def real_links(report: dict[str, Any], read: str) -> list[str]:
    """A small model drops a letter now and then when it copies a long address. When exactly one
    address that was read here is nearly the same, that one is used; anything less is left as a problem."""
    fixed, known = [], list(dict.fromkeys(found.rstrip(".,;:)]}'") for found in URL.findall(read)))
    for number, source in enumerate(report.get("sources", []), 1):
        url = source.get("url", "")
        if not URL.fullmatch(url) or url in read:
            continue
        host = url.split("/")[2]
        close = sorted(((SequenceMatcher(None, url, one, autojunk=False).ratio(), one) for one in known if one.split("/")[2] == host), reverse=True)[:2]
        if len(url) > 40 and close and close[0][0] >= 0.95 and (len(close) == 1 or close[1][0] < close[0][0] - 0.05):
            source["url"] = close[0][1]
            fixed.append(f"Source {number}: the address was copied wrong, so I put back the one you read.")
    return fixed


# ---- the page -----------------------------------------------------------------------------
def _say(text: Any) -> str:
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", html.escape(str(text)))


@lru_cache(maxsize=1)
def _fonts() -> str:
    faces = (("inter-latin", "U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD"),
             ("inter-latin-ext", "U+0100-0130,U+0132-0151,U+0154-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,U+1E00-1E9F,U+1EF2-1EFF"))
    return "".join(f"@font-face{{font-family:Inter;font-weight:100 900;src:url(data:font/woff2;base64,{base64.b64encode((DATA / f'{name}.woff2').read_bytes()).decode()}) format('woff2');unicode-range:{area}}}" for name, area in faces)


TIGHT = "body{line-height:1.22;font-size:6.95pt}.srfirst{padding:.24in .38in .15in}.srbluf{line-height:1.26}.srtop{grid-template-columns:4.3in 1fr}.srlow{margin-bottom:3pt}"


def _body(title: str, report: dict[str, Any], spots: dict[str, Any], *, checked: bool, links: bool) -> str:
    kind, summary = TYPES[report["type"]]
    sources, marks = report.get("sources", []), spots["marks"]
    timeline = report.get("timeline", [])
    pages = 2 if timeline else 1
    sides = list(dict.fromkeys(item["side"].upper() for item in report.get("events", []) if item.get("side")))

    def read_in(numbers: list[int]) -> str:
        shown = []
        for number in numbers:
            if 1 <= number <= len(sources):
                name, url = _say(sources[number - 1].get("name") or f"Source {number}"), sources[number - 1].get("url", "")
                good = URL.fullmatch(url) is not None
                shown.append(f'<a href="{html.escape(url)}">{name}</a>' if links and good else f'<span title="{html.escape(url)}">{name}</span>' if good else f"{name} <b class=srmiss>NO LINK</b>")
        return '<span class="srref">' + (" · ".join(shown) or "<b class=srmiss>NO SOURCE</b>") + "</span>"

    def listed(items: list[str]) -> str:
        return "<ul>" + "".join(f"<li>{_say(item)}</li>" for item in items) + "</ul>"

    state = "Checked by a person" if checked else "Draft · written with AI · not checked"
    band = lambda page: f'<div class="srband"><b>{"AXIOM OSAP · Open-source situation report" if page == 1 else _say(title) + " · " + _say(report["time"])}</b><span class="{"" if checked else "srdraft"}">{state}</span><span>Page {page} of {pages}</span></div>'  # noqa: E731
    positions = ('<p class="srposnote">Ring positions, approximate (lat/long · MGRS, WGS 84): ' + "; ".join(f'<b>{mark["mark"]}</b> {both(mark["lat"], mark["lon"])}' for mark in marks) + "</p>") if marks else ""

    out = ['<section class="srfirst">', band(1)]
    line = [f"<b>{_say(report['time'])}</b>"] + ([_say(report["local_time"])] if report.get("local_time") else [])
    out.append(f'<header class="srhead"><h1>{_say(title)} <span>· {kind}</span></h1><p class="srdtg">{" · ".join(line)}</p>' + (f'<p class="srperiod">{_say(report["period"])}</p>' if report.get("period") else "") + "</header>")
    if report.get("bottom_line"):
        out.append(f'<div class="srbluf"><b class="k">BLUF</b>{_say(report["bottom_line"])}</div>')

    found, gaps = report.get("observations", []), report.get("not_known", [])
    notes = [part for part in ('<div><h2>Key observations</h2>' + listed(found) + "</div>" if found else "", '<div class="srgaps"><h2>Gaps</h2>' + listed(gaps) + "</div>" if gaps else "") if part]
    beside = not (report.get("numbers") or report.get("claims"))  # nothing else for the space next to the map
    out.append('<div class="srtop"><figure class="srmap">')
    if marks or spots["dots"] or spots["focus"]:
        said = [report["map_note"]] if report.get("map_note") else []
        if marks:
            said.append(f"Rings mark the places in boxes {marks[0]['mark']} to {marks[-1]['mark']}." if len(marks) > 1 else "The ring marks the place in box A.")
            said.append("Marks sit at town centers, not at the exact spot.")
        if spots["dots"]:
            said.append("Dots: " + ", ".join(dot["name"] for dot in spots["dots"]) + ".")
        said.append("Borders are for orientation; no lines of control are shown.")
        out.append(draw(marks, spots["dots"], spots["focus"], report.get("other_places_mean", "")) + f"<figcaption>{_say(' '.join(said))}</figcaption>" + ("" if timeline else positions))
    out.append('</figure><div class="srright">')
    if report.get("numbers"):
        out.append(f'<h2>{summary}</h2><div class="srstats">' + "".join(f'<div class="srstat"><b>{_say(item.get("value", ""))}</b><span>{_say(item.get("means", ""))}</span></div>' for item in report["numbers"]) + "</div>")
    if report.get("claims"):
        out.append('<h2>Who says what</h2><table class="srtable"><tr><th>Claim</th><th>Who says so</th></tr>' + "".join(f'<tr><td>{_say(item.get("claim", ""))}</td><td>{_say(item.get("who", ""))}</td></tr>' for item in report["claims"]) + "</table>")
    out.append(("".join(notes) if beside else "") + "</div></div>")

    areas: dict[str, list[dict[str, Any]]] = {}
    for item in report.get("events", []):
        areas.setdefault(item.get("area", "Events"), []).append(item)
    letters = {}
    for mark in marks:
        letters.setdefault(mark["title"].casefold(), mark["mark"])
    blocks = []
    for area, items in areas.items():
        rows = []
        for item in items:
            said = f"{area} {item.get('text', '')}".casefold()
            named = sorted((said.find(name), mark) for name, mark in letters.items() if name in said)
            letter = letters.get(item.get("place", "").partition(",")[0].strip().casefold(), "") or (named[0][1] if named else "")
            side = item.get("side", "").upper()
            rows.append("<li>" + (f'<span class="srcl">{letter}</span>' if letter else "") + (f'<span class="srside srs{sides.index(side) % 6}">{_say(side)}</span> ' if side else "") + f'{_say(item.get("text", ""))} {read_in(item["sources"])}</li>')
        blocks.append((sum(len(item.get("text", "")) + 60 for item in items), [f"<h3>{_say(area)}</h3>", *rows]))
    if blocks:
        # Two columns of about the same length; an area may go on in the second one.
        pieces = [(piece, block[1][0], index) for block in blocks for index, piece in enumerate(block[1])]
        sizes = [len(re.sub("<[^>]+>", "", piece)) + 40 for piece, _, _ in pieces]
        half, run, cut = sum(sizes) / 2, 0.0, len(pieces)
        for index, size in enumerate(sizes):
            if run + size / 2 > half and index:
                cut = index
                break
            run += size
        if cut < len(pieces) and pieces[cut - 1][2] == 0:
            cut -= 1  # never a heading alone at the foot of a column
        columns = []
        for part in (pieces[:cut], pieces[cut:]):
            text, opened = "", False
            for piece, _heading, index in part:
                if index == 0:
                    text += ("</ul>" if opened else "") + piece
                    opened = False
                    continue
                text += ("" if opened else "<ul>") + piece
                opened = True
            columns.append("<div>" + text + ("</ul>" if opened else "") + "</div>")
        out.append('<h2>Key events by area</h2><div class="srcols">' + "".join(columns) + "</div>")
    if notes and not beside:
        out.append(f'<div class="{"srcols " if len(notes) == 2 else ""}srlow">{"".join(notes)}</div>')
    method = report.get("method") or "Built from the open sources linked in each line. Figures are the claims of whoever gave them."
    out.append(f'<div class="srfoot"><div><b>Sources and method.</b> {_say(method)} Town positions: GeoNames. Map: Natural Earth. <span class="srai">{"AI-assisted" if checked else "AI generated"}</span></div><div class="srfr">AXIOM Intelligence Systems<br>OSAP · {_say(report["time"].replace(" ", ""))}</div></div></section>')
    if timeline:
        rows = "".join(f'<tr><td>{_say(item.get("when", ""))}</td><td>{"<b class=srnewtag>NEW</b> " if item["new"] else ""}{_say(item.get("what", ""))}</td><td>{read_in(item["sources"])}</td></tr>' for item in timeline)
        out.append(f'<section class="srsecond">{band(2)}{positions}<h2>Timeline</h2><p class="srposnote">NEW marks events in this period.</p><table class="srtable srtime"><tr><th>When</th><th>Event</th><th>Read in</th></tr>{rows}</table></section>')
    return f'<div class="srep">{"".join(out)}</div>'


NO_LOADING = "default-src 'none'; style-src 'unsafe-inline'; font-src data:; img-src data:"


def print_html(title: str, content: Any, *, checked: bool = False, tight: bool = False) -> str:
    """The page as it is printed. No scripts at all."""
    report = clean(content)
    css = (DATA / "sitrep.css").read_text(encoding="utf-8")
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="{NO_LOADING}"><title>OSAP SITREP {html.escape(title)} {html.escape(report["time"])}</title>'
            f"<style>{_fonts()}{css}{TIGHT if tight else ''}</style></head><body>{_body(title, report, placed(report), checked=checked, links=True)}</body></html>")


def view_html(title: str, content: Any) -> str:
    """The same sheet beside the chat, shrunk to fit. Links are off there: the frame can't leave."""
    report = clean(content)
    css = (DATA / "sitrep.css").read_text(encoding="utf-8")
    fit = "<script>(()=>{const s=document.querySelector('.srep'),f=()=>{s.style.zoom=Math.min(1.6,document.documentElement.clientWidth/840)};addEventListener('resize',f);f()})()</script>"
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{html.escape(title)}</title><style>{_fonts()}{css}html{{background:#8a929c}}body{{width:auto}}.srep{{width:816px;margin:10px auto}}.srep section{{background:#fff;margin-bottom:12px}}</style></head>'
            f"<body>{_body(title, report, placed(report), checked=False, links=False)}{fit}</body></html>")


# ---- the PDF ------------------------------------------------------------------------------
def find_browser() -> str | None:
    """Edge or Chrome, which print the PDF. Every Windows 11 computer has Edge."""
    if os.name == "nt":
        places = [os.environ.get(name, "") for name in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA")]
        for tail in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
            for place in filter(None, places):
                if (Path(place) / tail).is_file():
                    return str(Path(place) / tail)
        return None
    for path in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"):
        if Path(path).is_file():
            return path
    return next((found for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge") if (found := shutil.which(name))), None)


def _print(page: str, browser: str) -> bytes:
    """One page set to PDF, in a browser with a profile of its own and no way to the internet."""
    with tempfile.TemporaryDirectory(prefix="axiom-sitrep-", ignore_cleanup_errors=True) as folder:
        source, target = Path(folder) / "page.html", Path(folder) / "page.pdf"
        source.write_text(page, encoding="utf-8")
        command = [browser, "--headless=new", "--disable-gpu", "--no-pdf-header-footer", "--no-first-run", "--no-default-browser-check", "--disable-extensions", "--disable-sync", "--disable-background-networking",
                   "--disable-component-update", "--host-resolver-rules=MAP * ~NOTFOUND", f"--user-data-dir={Path(folder) / 'profile'}", f"--print-to-pdf={target}", source.as_uri()]
        if os.name != "nt" and os.geteuid() == 0:
            command.insert(1, "--no-sandbox")  # Chrome won't start as root with it; only test machines do that
        quiet = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        try:
            subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, check=False, **quiet)
            # Edge can hand the work to another process of its own and return first.
            until = time.monotonic() + 15
            while time.monotonic() < until:
                if target.is_file() and (data := target.read_bytes()).rstrip().endswith(b"%%EOF"):
                    return data
                time.sleep(0.2)
        except (OSError, subprocess.SubprocessError) as error:
            raise SitrepError(f"The browser could not print the PDF ({error.__class__.__name__}).") from error
    raise SitrepError("The browser did not print the PDF.")


def make_pdf(title: str, content: Any, *, checked: bool = False) -> tuple[bytes, int, int]:
    """(the PDF, its pages, the pages it should have). Set a little tighter if it runs over."""
    browser = find_browser()
    if browser is None:
        raise SitrepError("There is no Edge or Chrome on this computer to print the PDF with.")
    wanted = 2 if clean(content).get("timeline") else 1
    for tight in (False, True):
        data = _print(print_html(title, content, checked=checked, tight=tight), browser)
        pages = len(re.findall(rb"/Type\s*/Page[^s]", data))
        if pages <= wanted:
            break
    return data, pages, wanted


def file_name(title: str, report: dict[str, Any]) -> str:
    return " ".join(re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", f"OSAP SITREP {title} {report['time'].replace(' ', '')}").split())


# ---- the lead's tool ------------------------------------------------------------------------
_TEXT = {"type": "string"}
_NUMBERS = {"type": "array", "items": {"type": "integer"}, "description": "Numbers of its sources, counted from 1 in the sources list."}


def _items(about: str, parts: dict[str, Any], needed: list[str]) -> dict[str, Any]:
    return {"type": "array", "description": about, "items": {"type": "object", "properties": parts, "required": needed}}


SITREP_SPEC: dict[str, Any] = {
    "description": (
        "Make a SITREP: a one-page situation report with a map, lettered boxes, MGRS and a timeline, which the person can save as a PDF. You give the words and the sources; the layout and the map are done for you. "
        "Read the sources first. Every event needs the number of a source you read. Say who claims what. Facts only, no judgement of your own; dates and times, never 'today' or 'recently'. "
        "A long report: send it in parts with the same title. Parts you leave out stay as they are."
    ),
    "parameters": {"type": "object", "properties": {
        "title": {"type": "string", "description": "What it is about, like 'Sudan war'. The same title changes that SITREP."},
        "type": {"type": "string", "enum": list(TYPES)},
        "time": {"type": "string", "description": "Time of the report in UTC, like 2027-01-01T23:45Z."},
        "period": {"type": "string", "description": "From when to when it covers."},
        "local_time": {"type": "string", "description": "Only the zone there, like EAT or UTC+3. The clock time is worked out for you."},
        "bottom_line": {"type": "string", "description": "Two to five sentences: what happened, who says so, what is not confirmed."},
        "about": {"type": "array", "items": _TEXT, "description": "The countries it is about."},
        "sources": _items("Every page you used. The first is number 1.", {"name": {"type": "string", "description": "Outlet, like 'AP 2215Z'."}, "url": _TEXT}, ["name", "url"]),
        "places": _items("Up to 8 towns that get a lettered box on the map.", {"place": {"type": "string", "description": "A town, like 'Mashhad' or 'Tripoli, Lebanon'."}, "note": {"type": "string", "description": "What happened there, under 60 characters."}, "at": {"type": "array", "items": {"type": "number"}, "description": "[latitude, longitude], only if a source prints those numbers. The app knows where towns are."}}, ["place", "note"]),
        "other_places": {"type": "array", "items": _TEXT, "description": "More towns, shown as dots."},
        "other_places_mean": {"type": "string", "description": "What the dots mean, like 'Explosions reported'."},
        "events": _items("What happened, by area.", {"area": _TEXT, "place": {"type": "string", "description": "The same town as in places, when it has a box."}, "side": {"type": "string", "description": "Who says it, short: US, UN, ARMY."}, "text": _TEXT, "sources": _NUMBERS}, ["area", "text", "sources"]),
        "numbers": _items("Up to 8 figures, each with what it counts and who counted.", {"value": _TEXT, "means": _TEXT}, ["value", "means"]),
        "claims": _items("The main claims and who makes them.", {"claim": _TEXT, "who": _TEXT}, ["claim", "who"]),
        "observations": {"type": "array", "items": _TEXT, "description": "What the reports show together. Nothing beyond them."},
        "not_known": {"type": "array", "items": _TEXT, "description": "What is not known or not confirmed about the situation."},
        "timeline": _items("For an ongoing conflict: main events, oldest first. Goes on page 2.", {"when": {"type": "string", "description": "A date."}, "what": _TEXT, "sources": _NUMBERS, "new": {"type": "boolean", "description": "true if it is in this report's period."}}, ["when", "what", "sources"]),
        "add": {"type": "boolean", "description": "true: lists are added to what is there. Otherwise a list you give replaces the old one."},
    }, "required": ["title"]},
}


def report_back(title: str, report: dict[str, Any], read: str | None) -> dict[str, Any]:
    """What the model hears after a change: where the towns were put, what is wrong, whether it fits."""
    spots = placed(report)
    wrong = problems(report, spots, None if read is None else lambda url: url in read)
    answer: dict[str, Any] = {"placed": [f"{item.get('mark', 'dot')}: {item.get('title') or item['name']} at {item['found']}" for item in [*spots["marks"], *spots["dots"]]], "sources_so_far": len(report.get("sources", []))}
    if report.get("bottom_line") and report.get("events"):  # not worth printing before it has its main parts
        try:
            _data, pages, wanted = make_pdf(title, report)
            answer["pdf"] = f"Fits on {wanted} page{'s' if wanted > 1 else ''}."
            if pages > wanted:
                answer["pdf"] = f"Too long: {pages} pages instead of {wanted}."
                wrong.insert(0, "It runs over the page. Shorten the longest events, or leave out the smallest." if not report.get("timeline") else "It runs over. Shorten the longest events; if the timeline is over 25 rows, drop its smallest old ones.")
        except SitrepError as error:
            answer["pdf"] = f"{error} Save will give a web page that can be printed."
    if wrong:
        answer["fix"] = wrong[:8]
        if len(wrong) > 8:
            answer["more_to_fix"] = len(wrong) - 8
    return answer
