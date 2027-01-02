"""Builds src/axiom_ai_engine/sitrep_data/{map,places}.gz. Run by hand; the app never runs it.

  python tools/build_sitrep_data.py <axiom-apsap>/data/basemap <folder with cities5000.txt and countryInfo.txt>

map.gz: country outlines and borders, Natural Earth 1:10m (public domain), from OSAP's base map.
places.gz: towns of 5,000 people or more, GeoNames (CC BY 4.0).

Natural Earth draws some lines as they are held on the ground. The SITREPs draw them as
internationally recognized, so Crimea is put with Ukraine, N. Cyprus with Cyprus and
Somaliland with Somalia, and the lines between them are left out.
"""

from __future__ import annotations

import gzip
import json
import re
import sys
import unicodedata
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "src" / "axiom_ai_engine" / "sitrep_data"
JOIN = {"N. Cyprus": "Cyprus", "Somaliland": "Somalia"}
NAMES = {  # Natural Earth's short form -> the name to print
    "Antigua and Barb.": "Antigua and Barbuda", "Bosnia and Herz.": "Bosnia and Herzegovina", "Br. Indian Ocean Ter.": "British Indian Ocean Territory", "Central African Rep.": "Central African Republic",
    "Congo": "Republic of the Congo", "Dem. Rep. Congo": "DR Congo", "Dominican Rep.": "Dominican Republic", "Eq. Guinea": "Equatorial Guinea", "Macedonia": "North Macedonia", "S. Sudan": "South Sudan",
    "Solomon Is.": "Solomon Islands", "Marshall Is.": "Marshall Islands", "United States of America": "United States", "W. Sahara": "Western Sahara", "Cayman Is.": "Cayman Islands", "Cook Is.": "Cook Islands",
    "Faeroe Is.": "Faroe Islands", "Falkland Is.": "Falkland Islands", "St. Kitts and Nevis": "Saint Kitts and Nevis", "St. Vin. and Gren.": "Saint Vincent and the Grenadines", "U.S. Virgin Is.": "U.S. Virgin Islands",
}
CODES = {"Netherlands": "NL", "DR Congo": "CD", "Republic of the Congo": "CG", "Côte d'Ivoire": "CI", "Palestine": "PS", "eSwatini": "SZ", "São Tomé and Principe": "ST", "Åland": "AX", "Cabo Verde": "CV", "Curaçao": "CW",
         "Macao": "MO", "Timor-Leste": "TL", "Turkey": "TR", "Vatican": "VA", "British Indian Ocean Territory": "IO", "Micronesia": "FM", "Myanmar": "MM", "Czechia": "CZ"}


def plain(text: str) -> str:
    text = "".join(char for char in unicodedata.normalize("NFKD", text.casefold().replace("ı", "i").replace("ł", "l").replace("ø", "o")) if not unicodedata.combining(char))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", re.sub(r"['’‘ʿʾ`´]", "", text)).split())


def lines(path: Path) -> tuple[str, list[list[int]]]:
    text = path.read_text(encoding="utf-8")
    data = json.loads(text[text.index("={") + 1:].rstrip().rstrip(";"))
    assert data["s"] == 1000, path
    return re.search(r'\["([^"]+)"\]=', text)[1], data["l"]


def points(line: list[int]) -> list[tuple[int, int]]:
    x, y, out = 0, 0, []
    for at in range(0, len(line), 2):
        x, y = x + line[at], y + line[at + 1]
        out.append((x, y))
    return out


def packed(line: list[tuple[int, int]]) -> list[int]:
    out, px, py = [], 0, 0
    for x, y in line:
        out += [x - px, y - py]
        px, py = x, y
    return out


def build_map(base: Path) -> None:
    countries: dict[str, list] = {}
    for path in sorted((base / "outline-10m").glob("*.js")):
        name, rings = lines(path)
        countries[name] = [points(ring) for ring in rings]
    crimea = [ring for ring in countries["Russia"] if 33000 < sum(x for x, _ in ring) / len(ring) < 35500 and 44800 < sum(y for _, y in ring) / len(ring) < 46000 and len(ring) > 100]
    assert len(crimea) == 1, "Crimea is not one ring of its own any more: look at the data"
    countries["Russia"].remove(crimea[0])
    shared = set(crimea[0]) & {point for ring in countries["Ukraine"] for point in ring}
    countries["Ukraine"] += crimea
    for part, whole in JOIN.items():
        rings = countries.pop(part)
        shared |= {point for ring in rings for point in ring} & {point for ring in countries[whole] for point in ring}
        countries[whole] += rings
    _, raw = lines(base / "borders-10m.js")
    borders = []
    for line in raw:
        run: list[tuple[int, int]] = []
        for point in points(line):
            run.append(point)
            if point in shared:
                if len(run) > 1 and not all(one in shared for one in run):
                    borders.append(run)
                run = [point]
        if len(run) > 1 and not all(one in shared for one in run):
            borders.append(run)
    codes = {plain(row[4]): row[0] for row in (line.split("\t") for line in (Path(sys.argv[2]) / "countryInfo.txt").read_text(encoding="utf-8").splitlines() if not line.startswith("#"))}
    out, missing = {}, []
    for name, rings in countries.items():
        shown = NAMES.get(name, name)
        code = CODES.get(shown) or codes.get(plain(shown), "")
        if not code:
            missing.append(shown)
        out[shown] = {"cc": code, "l": [packed(ring) for ring in rings]}
    print("no country code:", missing)
    data = {"scale": 1000, "countries": out, "borders": [packed(line) for line in borders], "inside": sorted(shared)}
    write("map.gz", json.dumps(data, separators=(",", ":"), ensure_ascii=False))


def build_places(folder: Path) -> None:
    rows = []
    for line in (folder / "cities5000.txt").read_text(encoding="utf-8").splitlines():
        field = line.split("\t")
        if field[7] in ("PPLX", "PPLH", "PPLQ", "PPLW"):  # parts of a town, and towns that are gone
            continue
        # Only names in Latin letters as they came: plain() would leave scraps of the others.
        names = [plain(field[1]), plain(field[2])] + [plain(one) for one in field[3].split(",") if re.fullmatch(r"[\u0000-\u024f\u1e00-\u1eff’‘ʿʾ]{3,40}", one)]
        names = [name for name in dict.fromkeys(names) if len(name) > 1][:14]
        rows.append((int(field[14] or 0), "|" + "|".join(names) + "|\t" + "\t".join((field[1], field[8], f"{float(field[4]):.3f}", f"{float(field[5]):.3f}", field[14] or "0"))))
    rows.sort(key=lambda row: -row[0])
    print(len(rows), "places")
    write("places.gz", "\n".join(row for _, row in rows) + "\n")


def write(name: str, text: str) -> None:
    OUT.mkdir(exist_ok=True)
    data = gzip.compress(text.encode("utf-8"), 9, mtime=0)
    (OUT / name).write_bytes(data)
    print(name, len(data))


if __name__ == "__main__":
    build_map(Path(sys.argv[1]))
    build_places(Path(sys.argv[2]))
