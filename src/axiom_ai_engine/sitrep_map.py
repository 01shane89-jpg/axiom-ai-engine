"""The SITREP's map: places looked up by name, MGRS, and the light map with lettered boxes.

Ported from Claude's SITREP scripts. There, every box is placed by hand; here the code finds
room for the boxes, the names and the legend, because a small model can't place pixels. Towns
come from a list on this computer (sitrep_data/SOURCES.txt), so nobody types a position from
memory, and MGRS is always computed.
"""

from __future__ import annotations

import gzip
import html
import json
import math
import re
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Any

DATA = Path(__file__).with_name("sitrep_data")
W, H = 1325, 883
SEA, LAND, FOCUS, COAST, BORDER, GRID, MUTE, INK, WHITE, TEXT, DOT = "#d7e6f2", "#ecebe5", "#fdfcf8", "#7c8796", "#4b5563", "#1d2b3a", "#5f6b7a", "#16181d", "#ffffff", "#2b313b", "#e8c547"
ARTICLES = ("el", "al", "ar", "ad", "ed", "as", "es", "at", "et", "az", "an", "en", "er", "ash", "esh")
ALIASES = {
    "us": "United States", "usa": "United States", "united states of america": "United States", "america": "United States", "uk": "United Kingdom", "britain": "United Kingdom", "great britain": "United Kingdom",
    "uae": "United Arab Emirates", "emirates": "United Arab Emirates", "drc": "DR Congo", "democratic republic of the congo": "DR Congo", "congo": "Republic of the Congo", "ivory coast": "Côte d'Ivoire", "burma": "Myanmar",
    "turkiye": "Turkey", "gaza": "Palestine", "west bank": "Palestine", "palestinian territories": "Palestine", "swaziland": "eSwatini", "czech republic": "Czechia", "cape verde": "Cabo Verde", "east timor": "Timor-Leste",
    "macedonia": "North Macedonia", "car": "Central African Republic", "holland": "Netherlands", "dprk": "North Korea", "rok": "South Korea", "ksa": "Saudi Arabia", "crimea": "Ukraine", "somaliland": "Somalia", "russian federation": "Russia",
}


def plain(text: str) -> str:
    """Must stay the same as plain() in tools/build_sitrep_data.py: the lists are written with it."""
    text = "".join(char for char in unicodedata.normalize("NFKD", text.casefold().replace("ı", "i").replace("ł", "l").replace("ø", "o")) if not unicodedata.combining(char))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", re.sub(r"['’‘ʿʾ`´]", "", text)).split())


# ---- the lists ------------------------------------------------------------------------
@lru_cache(maxsize=1)
def _map_data() -> dict[str, Any]:
    data = json.loads(gzip.decompress((DATA / "map.gz").read_bytes()))
    scale = data["scale"]

    def line(packed: list[int]) -> list[tuple[float, float]]:
        x = y = 0
        out = []
        for at in range(0, len(packed), 2):
            x, y = x + packed[at], y + packed[at + 1]
            out.append((x / scale, y / scale))
        return out

    countries = {name: {"cc": item["cc"], "rings": [line(ring) for ring in item["l"]]} for name, item in data["countries"].items()}
    for item in countries.values():
        item["boxes"] = [(min(x for x, _ in ring), min(y for _, y in ring), max(x for x, _ in ring), max(y for _, y in ring)) for ring in item["rings"]]
    return {"countries": countries, "borders": [line(one) for one in data["borders"]], "inside": {(x / scale, y / scale) for x, y in data["inside"]}}


@lru_cache(maxsize=1)
def _places() -> str:
    return "\n" + gzip.decompress((DATA / "places.gz").read_bytes()).decode("utf-8")


def find_country(name: Any) -> str | None:
    wanted = plain(str(name or ""))
    wanted = wanted.removeprefix("the ")
    if not wanted:
        return None
    alias = ALIASES.get(wanted)
    return alias or next((country for country in _map_data()["countries"] if plain(country) == wanted), None)


def find_place(name: Any, focus: list[str] | tuple[str, ...] = ()) -> dict[str, Any] | None:
    """A town by name, or "Tripoli, Lebanon". In the countries the report is about first, then the
    town whose own name it is rather than another name for it, then the biggest."""
    asked, _, country = str(name or "").partition(",")
    wanted = plain(asked)
    if len(wanted) < 2:
        return None
    countries = _map_data()["countries"]
    code = ""
    if country.strip():
        known = find_country(country.rsplit(",", 1)[-1])
        if known is None:
            return None
        code = countries[known]["cc"]
    near = {countries[item]["cc"] for item in focus if item in countries}
    text, found = _places(), []
    article, _, rest = wanted.partition(" ")
    # El Roseires, Ar-Ruseiris, Roseires: the article is spelled every way there is.
    spellings = [wanted] + ([rest, *(f"{one} {rest}" for one in ARTICLES)] if article in ARTICLES and len(rest) > 2 else [f"{one} {wanted}" for one in ARTICLES])
    for spelling in spellings:
        at = -1
        while (at := text.find(f"|{spelling}|", at + 1)) >= 0:
            start = text.rfind("\n", 0, at) + 1
            names, shown, cc, lat, lon, people = text[start:text.index("\n", at)].split("\t")
            if not code or cc == code:
                own = spelling in names.strip("|").split("|")[:2]
                found.append(((cc in near, own, int(people)), shown, cc, float(lat), float(lon), own or SequenceMatcher(None, wanted, plain(shown)).ratio() >= 0.45))  # Gedaref is Al Qadarif; Gallabat is not Metemma
        if found:
            break
    if not found:
        return None
    _rank, shown, cc, lat, lon, own = max(found)
    home = next((item for item, entry in countries.items() if entry["cc"] == cc), cc)
    return {"name": shown, "country": home, "lat": lat, "lon": lon, "same_name": own}


# ---- MGRS -----------------------------------------------------------------------------
def mgrs(lat: float, lon: float, digits: int = 2) -> str:
    """WGS 84 to MGRS, truncated as MGRS requires. digits for each axis: 2 is 1 km, 3 is 100 m."""
    if not -80 <= lat <= 84:
        raise ValueError("MGRS here covers 80 S to 84 N only.")
    zone = int((lon + 180) // 6) % 60 + 1
    if 56 <= lat < 64 and 3 <= lon < 12:
        zone = 32
    if lat >= 72 and 0 <= lon < 42:
        zone = 31 if lon < 9 else 33 if lon < 21 else 35 if lon < 33 else 37
    flat = 1 / 298.257223563
    n = flat / (2 - flat)
    size = 6378137.0 / (1 + n) * (1 + n**2 / 4 + n**4 / 64) * 0.9996
    series = (n / 2 - 2 * n**2 / 3 + 5 * n**3 / 16 + 41 * n**4 / 180, 13 * n**2 / 48 - 3 * n**3 / 5 + 557 * n**4 / 1440, 61 * n**3 / 240 - 103 * n**4 / 140, 49561 * n**4 / 161280)
    phi, lam = math.radians(lat), math.radians(lon - (zone * 6 - 183))
    ecc = math.sqrt(flat * (2 - flat))
    tau = math.sinh(math.atanh(math.sin(phi)) - ecc * math.atanh(ecc * math.sin(phi)))
    xi, eta = math.atan2(tau, math.cos(lam)), math.asinh(math.sin(lam) / math.hypot(tau, math.cos(lam)))
    north = size * (xi + sum(c * math.sin(2 * j * xi) * math.cosh(2 * j * eta) for j, c in enumerate(series, 1))) + (0 if lat >= 0 else 10_000_000)
    east = 500_000 + size * (eta + sum(c * math.cos(2 * j * xi) * math.sinh(2 * j * eta) for j, c in enumerate(series, 1)))
    band = "CDEFGHJKLMNPQRSTUVWX"[min(int((lat + 80) // 8), 19)]
    column = ("ABCDEFGH", "JKLMNPQR", "STUVWXYZ")[(zone - 1) % 3][int(east // 100_000) - 1]
    row = "ABCDEFGHJKLMNPQRSTUV"[(int(north // 100_000) + (0 if zone % 2 else 5)) % 20]
    step = 10 ** (5 - digits)
    return f"{zone:02d}{band} {column}{row} {int(east % 100_000 // step):0{digits}d} {int(north % 100_000 // step):0{digits}d}"


def both(lat: float, lon: float) -> str:
    """Latitude/longitude and MGRS, to about 1 km: the marks are town centers."""
    return f'{abs(lat):.2f} {"N" if lat >= 0 else "S"}, {abs(lon):.2f} {"E" if lon >= 0 else "W"} · {mgrs(lat, lon)}'


# ---- the map --------------------------------------------------------------------------
Box = tuple[float, float, float, float]  # left, top, right, bottom


def _overlap(a: Box, b: Box) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def _crosses(ax: float, ay: float, bx: float, by: float, box: Box) -> bool:
    """Does the line from a to b touch the box? Looked at every few pixels, which is enough here."""
    steps = max(2, int(math.hypot(bx - ax, by - ay) / 12))
    return any(box[0] < ax + (bx - ax) * i / steps < box[2] and box[1] < ay + (by - ay) * i / steps < box[3] for i in range(1, steps))


def _meet(a: Box, b: Box) -> bool:
    """Do two lines cross each other?"""
    side = lambda px, py, qx, qy, rx, ry: (qx - px) * (ry - py) - (qy - py) * (rx - px)  # noqa: E731
    return side(*a[:2], *a[2:], *b[:2]) * side(*a[:2], *a[2:], *b[2:]) < 0 and side(*b[:2], *b[2:], *a[:2]) * side(*b[:2], *b[2:], *a[2:]) < 0


def _esc(text: Any) -> str:
    return html.escape(str(text))


class _View:
    """Web Mercator, wide enough for every mark and for the countries the report is about."""

    def __init__(self, points: list[tuple[float, float]], focus: list[str], close: bool) -> None:
        boxes = [(lon, lat, lon, lat) for lat, lon in points]
        if not close or not points:
            for name in focus:
                item = _map_data()["countries"][name]
                main = max(item["boxes"], key=lambda box: (box[2] - box[0]) * (box[3] - box[1]))
                if main[2] - main[0] <= 45 or not points:  # a country as wide as Russia would shrink everything
                    boxes.append(main)
        left, low, right, high = min(b[0] for b in boxes), max(-78, min(b[1] for b in boxes)), max(b[2] for b in boxes), min(80, max(b[3] for b in boxes))
        top, bottom = self.up(high), self.up(low)
        wide, tall = max(math.radians(right - left), 0.035) * 1.4, max(top - bottom, 0.025) * 1.3
        wide = min(max(wide, tall * W / H), 2 * math.pi)
        self.scale = W / wide
        self.left, self.middle = math.radians((left + right) / 2) - wide / 2, (top + bottom) / 2

    @staticmethod
    def up(lat: float) -> float:
        return math.log(math.tan(math.pi / 4 + math.radians(max(-84.0, min(84.0, lat))) / 2))

    def xy(self, lat: float, lon: float) -> tuple[float, float]:
        return (math.radians(lon) - self.left) * self.scale, H / 2 - (self.up(lat) - self.middle) * self.scale

    def lat(self, y: float) -> float:
        return math.degrees(2 * math.atan(math.exp(self.middle + (H / 2 - y) / self.scale)) - math.pi / 2)

    def lon(self, x: float) -> float:
        return math.degrees(self.left + x / self.scale)

    def thin(self, line: list[tuple[float, float]], inside: set | None = None) -> list[tuple[float, float, bool]]:
        """The line in pixels without points nobody could see, and whether each is on a line left out."""
        out: list[tuple[float, float, bool]] = []
        for lon, lat in line:
            x, y = self.xy(lat, lon)
            shared = inside is not None and (lon, lat) in inside
            far = not (-60 < x < W + 60 and -60 < y < H + 60)
            if out and math.hypot(x - out[-1][0], y - out[-1][1]) < (25 if far else 0.8) and shared == out[-1][2]:
                continue
            out.append((x, y, shared))
        return out


def _path(points: list[tuple[float, float, bool]]) -> str:
    return "M" + " L".join(f"{x:.1f} {y:.1f}" for x, y, _ in points)


def _inside(x: float, y: float, rings: list[list[tuple[float, float, bool]]]) -> bool:
    odd = False
    for ring in rings:
        bx, by, _ = ring[-1]
        for ax, ay, _ in ring:
            if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
                odd = not odd
            bx, by = ax, ay
    return odd


def _wrapped(text: str, width: int = 30, most: int = 3) -> list[str]:
    lines: list[str] = []
    for word in str(text).split():
        if lines and len(lines[-1]) + 1 + len(word) <= width:
            lines[-1] += " " + word
        else:
            lines.append(word)
    if len(lines) > most:
        lines = lines[:most]
        lines[-1] = lines[-1][: width - 1].rstrip(" ,.;:") + "…"
    return lines


def draw(marks: list[dict[str, Any]], dots: list[dict[str, Any]], focus: list[str], dot_means: str = "", close: bool = False) -> str:
    """marks: {mark, title, note, lat, lon}. dots: {name, lat, lon}. An SVG without scripts or outside links."""
    view = _View([(item["lat"], item["lon"]) for item in [*marks, *dots]], focus, close)
    data = _map_data()
    inside = data["inside"]
    west, east, south, north = view.lon(0), view.lon(W), view.lat(H), view.lat(0)
    shows = lambda box: box[0] < east and box[2] > west and box[1] < north and box[3] > south  # noqa: E731
    out = [f'<rect width="{W}" height="{H}" fill="{SEA}"/>']

    land: dict[str, list] = {}
    fills, coasts = [], []
    for name, item in data["countries"].items():
        rings = [view.thin(ring, inside) for ring, box in zip(item["rings"], item["boxes"]) if shows(box)]
        rings = [ring for ring in rings if len(ring) > 2]
        if not rings:
            continue
        land[name] = rings
        fills.append((name in focus, f'<path d="{" ".join(_path(ring) + "Z" for ring in rings)}" fill="{FOCUS if name in focus else LAND}"/>'))
        for ring in rings:
            run: list = []
            for point in [*ring, ring[0]]:
                run.append(point)
                if point[2]:
                    if len(run) > 1 and not all(one[2] for one in run):
                        coasts.append(_path(run))
                    run = [point]
            if len(run) > 1 and not all(one[2] for one in run):
                coasts.append(_path(run))
    out += [fill for _, fill in sorted(fills, key=lambda item: item[0])]
    out.append(f'<path d="{" ".join(coasts)}" fill="none" stroke="{COAST}" stroke-width=".9" stroke-opacity=".8" stroke-linejoin="round"/>')
    borders = [_path(thin) for line in data["borders"] if any(west < lon < east and south < lat < north for lon, lat in line) and len(thin := view.thin(line)) > 1]
    out.append(f'<path d="{" ".join(borders)}" fill="none" stroke="{BORDER}" stroke-width="1.6" stroke-linejoin="round"/>')

    # the grid: 4 to 8 lines across
    step = next((one for one in (0.1, 0.25, 0.5, 1, 2, 5, 10, 20, 30) if (east - west) / one <= 8), 60)
    for at in range(math.ceil(west / step), math.floor(east / step) + 1):
        degrees, x = at * step, view.xy(0, at * step)[0]
        shown = (degrees + 180) % 360 - 180
        out.append(f'<line x1="{x:.0f}" y1="0" x2="{x:.0f}" y2="{H}" stroke="{GRID}" stroke-opacity=".12"/><text x="{x + 4:.0f}" y="{H - 8}" font-size="15" fill="{MUTE}">{abs(shown):g}°{"W" if shown < 0 else "E" if shown else ""}</text>')
    for at in range(math.ceil(south / step), math.floor(north / step) + 1):
        degrees, y = at * step, view.xy(at * step, 0)[1]
        out.append(f'<line x1="0" y1="{y:.0f}" x2="{W}" y2="{y:.0f}" stroke="{GRID}" stroke-opacity=".12"/><text x="{W - 8}" y="{y - 5:.0f}" text-anchor="end" font-size="15" fill="{MUTE}">{abs(degrees):g}°{"S" if degrees < 0 else "N" if degrees else ""}</text>')

    # where things are, so that nothing is put over them
    at_marks = [view.xy(item["lat"], item["lon"]) for item in marks]
    at_dots = [view.xy(item["lat"], item["lon"]) for item in dots]
    busy: list[Box] = [(x - 26, y - 26, x + 26, y + 26) for x, y in at_marks] + [(x - 11, y - 11, x + 11, y + 11) for x, y in at_dots]
    legend = ([("ring", "Place in a lettered box")] if marks else []) + ([("dot", dot_means or "Other place named in the report")] if dots else []) + ([("land", " and ".join([", ".join(focus[:-1]), focus[-1]] if len(focus) > 1 else focus))] if focus else [])
    corner_boxes: list[tuple[float, Box]] = []
    if legend:
        wide, tall = max(190, round(72 + 0.5 * 21 * max(len(text) for _, text in legend))), 46 + 32 * len(legend)
        for order, (x, y) in enumerate([(14, H - 14 - tall - 18), (14, 14), (W - 74 - wide, H - 14 - tall - 18), (W - 74 - wide, 14)]):
            box = (x, y, x + wide, y + tall)
            corner_boxes.append((sum(_overlap(box, one) for one in busy) * 10 + order, box))
    key: Box | None = min(corner_boxes)[1] if corner_boxes else None
    arrow: Box = (W - 62, H - 108, W - 18, H - 36)
    if sum(_overlap(arrow, one) for one in busy):
        arrow = (W - 62, 20, W - 18, 92)
    fixed = [box for box in (key, arrow) if box]
    busy += fixed

    # lettered boxes: a near free spot for each, whose line crosses nothing. Placed once, then
    # each is looked at again with the others in place, because the first ones couldn't know.
    texts = [_wrapped(item.get("note", "")) for item in marks]
    titles = [item["title"] if len(item["title"]) <= 30 else item["title"][:29] + "…" for item in marks]
    sizes = [(round(max(len(title) * 15 + 44, max((len(one) * 12.4 for one in lines), default=0)) + 18), 43 + 27 * len(lines)) for title, lines in zip(titles, texts)]
    boxes: list[Box | None] = [None] * len(marks)
    leads: list[Box | None] = [None] * len(marks)
    for _round in range(4):
        moved = False
        for index, ((x, y), (wide, tall)) in enumerate(zip(at_marks, sizes)):
            others = [box for at, box in enumerate(boxes) if box and at != index]
            lines_now = [lead for at, lead in enumerate(leads) if lead and at != index]
            mine = (x - 27, y - 27, x + 27, y + 27)
            best: tuple[float, Box, Box] | None = None
            for left in range(10, W - 40 - wide, 35):
                for top in range(10, H - 30 - tall, 29):
                    box = (left, top, left + wide, top + tall)
                    lead = (x, y, min(max(x, left), left + wide), min(max(y, top), top + tall))
                    away = math.hypot(x - lead[2], y - lead[3])
                    roomy = (left - 8, top - 8, left + wide + 8, top + tall + 8)
                    cost = abs(away - 60) * (0.6 if away > 60 else 3) + 150 * sum(_overlap(roomy, one) > 0 for one in busy) + 900 * sum(_overlap(roomy, one) > 0 for one in [*others, *fixed])
                    if best and cost >= best[0]:
                        continue
                    cost += 200 * sum(_crosses(*lead, one) for one in busy if _overlap(one, mine) == 0) + 700 * sum(_crosses(*lead, one) for one in others)
                    cost += 700 * sum(_crosses(*one, roomy) for one in lines_now) + 400 * sum(_meet(lead, one) for one in lines_now)
                    if best is None or cost < best[0]:
                        best = (cost, box, lead)
            if best is None:  # a box larger than the map can't happen with the limits on its words
                continue
            moved = moved or boxes[index] != best[1]
            boxes[index], leads[index] = best[1], best[2]
        if not moved:
            break
    boxes, leads = [box for box in boxes if box], [lead for lead in leads if lead]
    busy += boxes

    # country names where there is room, largest first
    taken = list(busy)
    grid = [(x, y) for x in range(70, W - 40, 70) for y in range(50, H - 40, 55)]
    found = {name: [spot for spot in grid if _inside(*spot, rings)] for name, rings in land.items()}
    for name, spots in sorted(found.items(), key=lambda item: -len(item[1]))[:9]:
        if len(spots) < (1 if name in focus else 5):
            continue
        size = 22 if len(spots) > 5 else 17
        half = len(name) * size * 0.43
        cx, cy = sum(x for x, _ in spots) / len(spots), sum(y for _, y in spots) / len(spots)
        for x, y in sorted(spots, key=lambda spot: math.hypot(spot[0] - cx, spot[1] - cy)):
            box = (x - half, y - size, x + half, y + 6)
            if box[0] > 4 and box[2] < W - 50 and not any(_overlap(box, one) for one in taken) and not any(_crosses(*lead, box) for lead in leads):
                out.append(f'<text x="{x:.0f}" y="{y:.0f}" text-anchor="middle" font-size="{size}" font-weight="700" letter-spacing="3" fill="{MUTE}" fill-opacity=".8">{_esc(name.upper())}</text>')
                taken.append(box)
                break

    # dots and their names; a name with no room is left out, and the caption lists them all
    for x, y in at_dots:
        out.append(f'<circle cx="{x:.0f}" cy="{y:.0f}" r="7" fill="{DOT}" stroke="{INK}" stroke-width="2"/>')
    for (x, y), item in zip(at_dots, dots):
        wide = len(item["name"]) * 10.8
        for left, base in ((x + 13, y + 6), (x - 13 - wide, y + 6), (x + 10, y - 10), (x - 10 - wide, y - 10), (x + 10, y + 24), (x - 10 - wide, y + 24), (x - wide / 2, y - 14), (x - wide / 2, y + 28)):
            box = (left, base - 16, left + wide, base + 5)
            if box[0] > 4 and box[2] < W - 4 and box[1] > 2 and box[3] < H - 26 and not any(_overlap(box, one) for one in taken) and not any(_crosses(*lead, box) for lead in leads):
                out.append(f'<text x="{left:.0f}" y="{base:.0f}" font-size="19" font-weight="600" fill="{INK}" stroke="{WHITE}" stroke-width="4" paint-order="stroke">{_esc(item["name"])}</text>')
                taken.append(box)
                break

    for (x, y, ex, ey) in leads:
        away = math.hypot(ex - x, ey - y)
        if away > 23:
            out.append(f'<line x1="{x + (ex - x) * 22 / away:.0f}" y1="{y + (ey - y) * 22 / away:.0f}" x2="{ex:.0f}" y2="{ey:.0f}" stroke="{INK}" stroke-width="2.2" stroke-opacity=".9"/>')
        out.append(f'<circle cx="{x:.0f}" cy="{y:.0f}" r="22" fill="none" stroke="{INK}" stroke-width="3"/><circle cx="{x:.0f}" cy="{y:.0f}" r="4" fill="{INK}"/>')
    for box, lines, title, item in zip(boxes, texts, titles, marks):
        x, y = box[0], box[1]
        out.append(f'<rect x="{x}" y="{y}" width="{box[2] - x}" height="{box[3] - y}" rx="4" fill="{WHITE}" fill-opacity=".95" stroke="{INK}" stroke-width="1.6"/><rect x="{x}" y="{y}" width="30" height="36" rx="4" fill="{INK}"/>'
                   f'<text x="{x + 15}" y="{y + 28}" text-anchor="middle" font-size="23" font-weight="800" fill="{WHITE}">{_esc(item["mark"])}</text><text x="{x + 40}" y="{y + 27}" font-size="24" font-weight="700" fill="{INK}">{_esc(title)}</text>')
        out += [f'<text x="{x + 9}" y="{y + 57 + 27 * at}" font-size="22" fill="{TEXT}">{_esc(line)}</text>' for at, line in enumerate(lines)]
    if key:
        x, y = key[0], key[1]
        out.append(f'<rect x="{x}" y="{y}" width="{key[2] - x}" height="{key[3] - y}" rx="4" fill="{WHITE}" fill-opacity=".95" stroke="{INK}" stroke-width="1.6"/><text x="{x + 14}" y="{y + 28}" font-size="21" font-weight="800" fill="{INK}">Legend</text>')
        for at, (what, text) in enumerate(legend):
            cy = y + 54 + at * 32
            out.append({"ring": f'<circle cx="{x + 28}" cy="{cy}" r="10" fill="none" stroke="{INK}" stroke-width="3"/>', "dot": f'<circle cx="{x + 28}" cy="{cy}" r="7" fill="{DOT}" stroke="{INK}" stroke-width="2"/>',
                        "land": f'<rect x="{x + 14}" y="{cy - 9}" width="28" height="18" fill="{FOCUS}" stroke="{COAST}" stroke-width="2"/>'}[what])
            out.append(f'<text x="{x + 54}" y="{cy + 7}" font-size="21" fill="{TEXT}">{_esc(text)}</text>')
    out.append(f'<g transform="translate({arrow[0] + 22:.0f},{arrow[1] + 32:.0f})"><path d="M0 -26 l10 26 l-10 -7 l-10 7 z" fill="{INK}"/><text x="0" y="22" text-anchor="middle" font-size="18" font-weight="800" fill="{INK}">N</text></g>')
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" role="img" aria-label="Map of the places in this report"><defs><clipPath id="edge"><rect width="{W}" height="{H}"/></clipPath></defs><g clip-path="url(#edge)">{"".join(out)}</g></svg>'
