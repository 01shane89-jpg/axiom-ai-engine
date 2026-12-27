"""Flag figures in a written answer that appear in nothing the model was given or read.

A playbook switches this on with the header line 'figure_check: on'. On the laptop (writing
bench, 27 Dec) the 9B wrote made-up statistics when the library held nothing on a topic, in two
of ten answers on each of four runs, and a prompt rule against it did not stop it. The engine
can't tell a true figure from a false one, but it can tell whether a figure came from anywhere:
every number in the answer is looked for in the chat, the notes and the tool results of this
turn. Figures found nowhere are listed under the answer as unverified, so the reader sees
which ones have no source. Nothing in the answer is removed or rewritten.

What counts as a figure: a number with two or more digits, a decimal, or a percentage
("1,200", "37%", "4.5", "2019"). Single digits are left alone ("3 reasons"). Commas inside a
number don't matter ("1,200" matches "1200").
"""

from __future__ import annotations

import re

FIGURE = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?%?(?![\w])")
MAX_LISTED = 8


def _key(figure: str) -> str:
    return figure.replace(",", "").rstrip("%").rstrip(".")


def figures(text: str) -> list[str]:
    """The figures in text, in order, once each."""
    found: list[str] = []
    seen: set[str] = set()
    for match in FIGURE.finditer(text):
        figure = match.group(0).rstrip(",").rstrip(".")
        key = _key(figure)
        digits = key.replace(".", "")
        if len(digits) < 2 and "." not in key and not figure.endswith("%"):
            continue
        if key not in seen:
            seen.add(key)
            found.append(figure)
    return found


def unsourced(answer: str, sources: list[str]) -> list[str]:
    """Figures in the answer that appear in none of the sources."""
    known = {_key(figure) for text in sources for figure in figures(text)}
    return [figure for figure in figures(answer) if _key(figure) not in known]


def note(missing: list[str]) -> str:
    listed = ", ".join(missing[:MAX_LISTED]) + (f" and {len(missing) - MAX_LISTED} more" if len(missing) > MAX_LISTED else "")
    return f"Unverified: I found no source for {listed} in anything I was given or read, so check before using {'it' if len(missing) == 1 else 'them'}."
