"""Check the quotes in a playbook's feedback against what the person actually said.

A playbook can switch this on for its exact-message endings (header 'quote_check: on'). On the
laptop a small model filled feedback from its notes when the chat gave it too little: a mock
interview's "You said" fixes were the error list's own example sentences, and questions from the
question bank were quoted as the person's answers. A prompt rule did not stop it, so the engine
checks every quote before the answer is shown:

- A line with "shown" and a quote keeps "not shown" instead when the quote is not in the person's
  messages, so a list of tasks keeps all its lines.
- A fix (a line with "You said", plus its "Better"/"Why" lines below) is dropped when its quote is
  not in the person's messages, or when the playbook names fix codes (header 'fix_codes: E1-E7')
  and the fix carries none of them.
- A "Fixes" part left with no fix says "none found".

Quotes match ignoring case, punctuation and spacing; "..." inside a quote joins pieces that must
each be found. Only the answer changes, never the person's words.
"""

from __future__ import annotations

import re

_QUOTE = re.compile(r'"([^"\n]{2,400})"|\u201c([^\u201d\n]{2,400})\u201d')
_GAP = re.compile(r"\.\.\.|\u2026")
_NON_WORD = re.compile(r"[^\w]+")
_VERDICT = re.compile(r"\b(not\s+)?shown\b", re.IGNORECASE)
_YOU_SAID = re.compile(r"\byou said\b", re.IGNORECASE)
_FOLLOW = re.compile(r"^\W*(better|why)\b", re.IGNORECASE)
_FIXES = re.compile(r"^[\W\d]*fixes\b\W*(?::\W*)?$", re.IGNORECASE)
_HEADING = re.compile(r"^[\W\d]*(tasks|fixes|next drill)\b", re.IGNORECASE)
_RANGE = re.compile(r"^([A-Za-z]+)(\d+)\s*-\s*(?:[A-Za-z]+)?(\d+)$")


def parse_codes(value: str) -> tuple[str, ...]:
    """'E1-E7' or 'E1, E2, E5' -> ('E1', ..., 'E7'). At most 50 codes."""
    codes: list[str] = []
    for part in str(value or "").split(","):
        part = part.strip()
        span = _RANGE.match(part)
        if span:
            prefix, low, high = span.group(1), int(span.group(2)), int(span.group(3))
            codes.extend(f"{prefix}{number}" for number in range(low, min(high, low + 49) + 1))
        elif re.fullmatch(r"[A-Za-z]+\d+", part):
            codes.append(part)
    return tuple(codes[:50])


def _plain(text: str) -> str:
    return " ".join(_NON_WORD.sub(" ", text.lower()).split())


def _found(quote: str, said: list[str]) -> bool:
    pieces = [_plain(piece) for piece in _GAP.split(quote)]
    pieces = [piece for piece in pieces if piece]
    if not pieces:
        return True
    return any(all(f" {piece} " in f" {turn} " for piece in pieces) for turn in said)


def _first_quote(text: str) -> str | None:
    match = _QUOTE.search(text)
    return (match.group(1) or match.group(2)) if match else None


def check_quotes(answer: str, said: list[str], codes: tuple[str, ...] = ()) -> tuple[str, int]:
    """Return (checked answer, number of lines changed or dropped)."""

    plain_said = [_plain(turn) for turn in said if _plain(turn)]
    code_words = [re.compile(rf"\b{re.escape(code)}\b") for code in codes]
    lines = answer.split("\n")
    out: list[str] = []
    changed = 0
    dropping = False
    for line in lines:
        if dropping and _FOLLOW.match(line) and not _YOU_SAID.search(line):
            continue
        dropping = False
        verdict = _VERDICT.search(line)
        if verdict:
            # A task line: its first "shown"/"not shown" is the verdict ("shown (\"...\" - not
            # shown in your answer)" is a shown line). A shown line's quote, wherever it sits,
            # must be the person's; a "You said" inside a task line is still a task line.
            if not verdict.group(1):
                quote = _first_quote(line)
                if quote is not None and not _found(quote, plain_said):
                    out.append(_not_shown(line))
                    changed += 1
                    continue
            out.append(line)
            continue
        said_at = _YOU_SAID.search(line)
        if said_at:
            quote = _first_quote(line[said_at.end():])
            coded = not code_words or any(word.search(line) for word in code_words)
            if not coded or (quote is not None and not _found(quote, plain_said)):
                changed += 1
                dropping = True
                continue
        out.append(line)
    if changed:
        out = _fill_empty_fixes(out)
    return "\n".join(out), changed


def _not_shown(line: str) -> str:
    """Keep the task's label (the text before its first quote or "shown") and say "not shown"."""
    cut = min(index for index in (line.find('"'), line.find("\u201c"), _VERDICT.search(line).start()) if index >= 0)
    head = re.sub(r"(\byou said\b|[\s,(:-])*$", "", line[:cut], flags=re.IGNORECASE).rstrip()
    return f"{head} not shown" if head.endswith(":") or head.endswith("**") else f"{head}: not shown"


def _fill_empty_fixes(lines: list[str]) -> list[str]:
    for index, line in enumerate(lines):
        if not _FIXES.match(line):
            continue
        end = index + 1
        while end < len(lines) and not _HEADING.match(lines[end]):
            end += 1
        if not any(part.strip() for part in lines[index + 1 : end]):
            return lines[: index + 1] + ["none found", ""] + lines[end:] if end < len(lines) else lines[: index + 1] + ["none found"]
    return lines
