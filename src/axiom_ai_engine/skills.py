"""Skills: short instruction files the lead agent loads only when a task needs one.

A skill is a folder holding SKILL.md. The file starts with a small header:

    ---
    name: write-report
    description: One line saying when to use it.
    ---
    The instructions...

Built-in skills ship with the app. The person's own skills live in <data home>/skills/
and win over a built-in with the same name. Only skills the person has switched on are
offered to the model, and only their name and description go into every prompt; the
full text is read when the lead calls use_skill, so the local model's context stays small.

A lesson (header "kind: lesson", see lessons.py) is a skill of one instruction that the person approved.
It is never listed to the model: it is handed over with a message that matches it, beside any playbook.
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import asdict, dataclass
from importlib import resources
from pathlib import Path

from .fileio import atomic_write_json
from .quotecheck import parse_codes

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
MAX_SKILL_BYTES = 20_000
MAX_LESSON_CHARS = 240
MAX_LESSONS_A_TURN = 3
_NON_WORD = re.compile(r"[^\w#]+")


class SkillError(ValueError):
    pass


@dataclass
class Skill:
    name: str
    description: str
    source: str  # "built-in" | "yours"
    path: str
    enabled: bool
    triggers: tuple[str, ...] = ()
    # A whole message that is exactly one of these phrases gets the paired note, last in the
    # turn: header line 'exact: tes selesai => The test is over. Give the feedback now.'
    # (several pairs separated by ' || ').
    exact: tuple[tuple[str, str], ...] = ()
    # 'quote_check: on' checks the quotes in this skill's exact-message answers against what the
    # person said (quotecheck.py); 'fix_codes: E1-E7' also drops fixes without one of the codes.
    quote_check: bool = False
    fix_codes: tuple[str, ...] = ()
    kind: str = "skill"  # or "lesson"
    playbook: str = ""  # a lesson may belong to one playbook: it comes along whenever that one is used
    origin: str = ""  # a lesson: "everyday" or "coached"
    # 'fallback: yes' marks a broad skill (general writing) that is handed over only when no
    # specific skill matches. Its short common triggers ("write", "report") otherwise outscore
    # a specific playbook, often on words in pasted source material rather than in the ask.
    fallback: bool = False


def _phrase(text: str) -> str:
    return " ".join(_NON_WORD.sub(" ", str(text or "").lower()).split())


def _singular(text: str) -> str:
    return " ".join(word[:-1] if len(word) > 4 and word.endswith("s") and not word.endswith("ss") else word for word in _phrase(text).split())


def has_phrase(text: str, phrase: str) -> bool:
    """Whole words only; one source and many sources count as the same."""
    return bool(_phrase(phrase)) and f" {_singular(phrase)} " in f" {_singular(text)} "


_COUNT = re.compile(r"\[\s*(\d+)\s*(?:(-)\s*(\d+)?|(\+))?\s*\]\s*$")


def parse_exact(value: str) -> tuple[tuple[str, str], ...]:
    """'PHRASE => NOTE' pairs. A phrase may end in an answer-count range, '[0]', '[1-4]' or '[5+]':
    that pair is used only when the count is in range, so the model gets only the branch that
    applies (with all three branches in one note it gave the no-answers reply after 2 answers)."""
    pairs = []
    for part in str(value or "").split("||")[:10]:
        phrase, _arrow, note = part.partition("=>")
        count = _COUNT.search(phrase)
        bounds = ""
        if count:
            low, dash, high, plus = count.groups()
            bounds = f"[{low}-{'' if (plus or (dash and not high)) else (high or low)}]"
            phrase = phrase[: count.start()]
        if _arrow and 2 <= len(_phrase(phrase)) <= 60 and note.strip():
            pairs.append((_phrase(phrase) + bounds, note.strip()[:500]))
    return tuple(pairs)


def _in_range(bounds: str, count: int) -> bool:
    if not bounds:
        return True
    low, _dash, high = bounds.strip("[]").partition("-")
    return int(low) <= count and (not high or count <= int(high))


def parse_skill(text: str) -> tuple[dict[str, str], str]:
    """Split the '---' header from the body. Header lines are 'key: value'."""
    header: dict[str, str] = {}
    body = text
    if text.startswith("---"):
        parts = text.split("\n---", 1)
        if len(parts) == 2:
            for line in parts[0].splitlines()[1:]:
                if ":" in line:
                    key, value = line.split(":", 1)
                    header[key.strip().lower()] = value.strip().strip('"')
            body = parts[1].lstrip("-").lstrip("\n")
    return header, body.strip()


class SkillLibrary:
    def __init__(self, home: Path) -> None:
        self.folder = home / "skills"
        self.folder.mkdir(parents=True, exist_ok=True)
        self.state_path = home / "skills.json"
        self._lock = threading.Lock()

    # ---- state ---------------------------------------------------------------------
    def _state(self) -> dict[str, bool]:
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            return {str(key): bool(value) for key, value in (raw.get("enabled") or {}).items()}
        except (OSError, ValueError, AttributeError):
            return {}

    def set_enabled(self, name: str, enabled: bool) -> Skill:
        skill = self._find(name)
        with self._lock:
            state = self._state()
            state[name] = bool(enabled)
            atomic_write_json(self.state_path, {"enabled": state})
        skill.enabled = bool(enabled)
        return skill

    # ---- reading -------------------------------------------------------------------
    def _candidates(self) -> list[tuple[Path, str]]:
        found: list[tuple[Path, str]] = []
        builtin = resources.files("axiom_ai_engine").joinpath("skills_builtin")
        if builtin.is_dir():
            for entry in builtin.iterdir():
                file = entry.joinpath("SKILL.md")
                if file.is_file():
                    found.append((Path(str(file)), "built-in"))
        if self.folder.is_dir():
            for entry in sorted(self.folder.iterdir()):
                file = entry / "SKILL.md"
                if entry.is_dir() and not entry.is_symlink() and file.is_file() and not file.is_symlink():
                    found.append((file, "yours"))
        return found

    def list(self) -> list[Skill]:
        state = self._state()
        skills: dict[str, Skill] = {}
        for file, source in self._candidates():
            try:
                if file.stat().st_size > MAX_SKILL_BYTES:
                    continue
                header, body = parse_skill(file.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                continue
            name = header.get("name") or file.parent.name
            if not NAME_RE.match(name) or not body:
                continue
            # Built-ins start switched on; the person's own skills start off until they turn them on.
            enabled = state.get(name, source == "built-in")
            triggers = tuple(word.strip().lower() for word in header.get("triggers", "").split(",") if 2 <= len(word.strip()) <= 60)[:20]
            skills[name] = Skill(name=name, description=header.get("description", "")[:300], source=source, path=str(file), enabled=enabled, triggers=triggers, exact=parse_exact(header.get("exact", "")), quote_check=header.get("quote_check", "").strip().lower() in ("on", "yes", "true"), fix_codes=parse_codes(header.get("fix_codes", "")),
                                 kind="lesson" if header.get("kind", "").strip().lower() == "lesson" else "skill", playbook=header.get("playbook", ""), origin=header.get("origin", ""),
                                 fallback=header.get("fallback", "").strip().lower() in ("on", "yes", "true"))
        return sorted(skills.values(), key=lambda skill: skill.name)

    def _find(self, name: str) -> Skill:
        for skill in self.list():
            if skill.name == name:
                return skill
        raise SkillError(f"There is no skill called '{name}'.")

    def enabled(self) -> list[Skill]:
        """Switched-on skills, without the lessons."""
        return [skill for skill in self.list() if skill.enabled and skill.kind != "lesson"]

    # ---- lessons (lessons.py) ---------------------------------------------------------
    def lessons(self, *, enabled_only: bool = True) -> list[Skill]:
        return [skill for skill in self.list() if skill.kind == "lesson" and (skill.enabled or not enabled_only)]

    def lesson_text(self, lesson: Skill) -> str:
        try:
            body = parse_skill(Path(lesson.path).read_text(encoding="utf-8"))[1]
        except (OSError, UnicodeDecodeError):
            return ""
        return " ".join(body.split())[:MAX_LESSON_CHARS]

    def lessons_for(self, text: str, playbooks: list[str] | tuple[str, ...] = ()) -> list[tuple[str, str]]:
        """(name, instruction) of the switched-on lessons that fit this message or belong to one of
        these playbooks, best match first."""
        found = []
        for lesson in self.lessons():
            hits = [trigger for trigger in lesson.triggers if has_phrase(text, trigger)]
            score = sum(len(hit) for hit in hits) + (100 if lesson.playbook and lesson.playbook in playbooks else 0)
            if score and (body := self.lesson_text(lesson)):
                found.append((score, lesson.name, body))
        found.sort(key=lambda item: (-item[0], item[1]))
        return [(name, body) for _score, name, body in found[:MAX_LESSONS_A_TURN]]

    def load(self, name: str) -> str:
        skill = self._find(str(name or "").strip())
        if not skill.enabled:
            raise SkillError(f"The skill '{skill.name}' is switched off.")
        _header, body = parse_skill(Path(skill.path).read_text(encoding="utf-8"))
        return body

    def matching(self, text: str, limit: int = 1) -> list[Skill]:
        """Switched-on skills whose trigger words appear in the message (header line
        'triggers: sitrep, situation report'). A small local model often forgets to load a
        skill on its own, so a clear match is handed to it with the message instead."""
        words = " " + _NON_WORD.sub(" ", str(text or "").lower()) + " "
        found: list[tuple[int, Skill, list[str]]] = []
        for skill in self.enabled():
            hits = [trigger for trigger in skill.triggers if " " + _NON_WORD.sub(" ", trigger).strip() + " " in words]
            if hits:
                # Longer, more specific trigger words outweigh short general ones.
                found.append((sum(len(hit) for hit in hits), skill, hits))
        specific = [hit for _count, skill, hits in found if not skill.fallback for hit in hits]
        if specific:
            # A fallback skill gives way to any specific skill, unless its own winning trigger is a
            # named phrase of two or more words, longer than every specific trigger ("claim trail"
            # over a bare "claim"). Short common words like "report" never keep it.
            longest = max(len(hit) for hit in specific)

            def keeps(hits: list[str]) -> bool:
                best = max(hits, key=len)
                return len(best.split()) >= 2 and len(best) > longest
            found = [item for item in found if not item[1].fallback or keeps(item[2])]
        found.sort(key=lambda item: -item[0])
        return [skill for _count, skill, _hits in found[:limit]]

    def exact_note(self, text: str, earlier: list[str] | tuple[str, ...] = ()) -> str:
        """The note a switched-on skill pairs with this exact message, or "". A small model kept
        missing a playbook's end word ("tes selesai" stayed in the mock interview), because the
        playbook's rule sat above the voice note that said to reply in the same language.

        earlier: the person's earlier messages in this chat, oldest first. "{answers}" in a note
        becomes how many of them came after the last one with this skill's trigger words: the
        model miscounted a mock interview's answers both ways (11 called "four", 2 given a level)."""
        said = _phrase(text)
        if not said:
            return ""
        for skill in self.enabled():
            answers = None
            for phrase, note in skill.exact:
                bare, _bracket, bounds = phrase.partition("[")
                if said != bare:
                    continue
                if answers is None:
                    answers = self._answers_since(skill, earlier)
                if _in_range("[" + bounds if bounds else "", answers):
                    return note.replace("{answers}", str(answers))
        return ""

    def exact_check(self, text: str) -> dict | None:
        """The quote check for this exact message, when the skill whose exact phrase it is has
        'quote_check: on'; otherwise None, so ordinary chats are never touched."""
        said = _phrase(text)
        if not said:
            return None
        for skill in self.enabled():
            if skill.quote_check and any(said == phrase.partition("[")[0] for phrase, _note in skill.exact):
                return {"skill": skill.name, "codes": skill.fix_codes}
        return None

    @staticmethod
    def _answers_since(skill: Skill, earlier: list[str] | tuple[str, ...]) -> int:
        ends = {phrase.partition("[")[0] for phrase, _note in skill.exact}
        count = 0
        for message in reversed(list(earlier)):
            words = " " + _phrase(message) + " "
            if _phrase(message) in ends:
                continue
            if any(" " + _phrase(trigger) + " " in words for trigger in skill.triggers if _phrase(trigger) not in ends):
                break
            count += 1
        return count

    def as_dicts(self) -> list[dict]:
        return [asdict(skill) for skill in self.list() if skill.kind != "lesson"]
