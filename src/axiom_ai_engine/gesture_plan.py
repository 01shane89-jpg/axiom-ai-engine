"""When Sam makes her hand gestures while she speaks one piece of an answer.

A spoken piece can be several sentences long. Each sentence is looked at on its own
(face_live.gesture_cue: which gesture, and which word calls for it), the time that word is
said is worked out from the recording, and the gesture starts a little earlier, so that her
hands are up as she says it. Where two would run into each other, the one that matters more
stays. Only the words and the sound just made are used; no model and no extra files.
"""

from __future__ import annotations

import array
import io
import re
import sys
import wave

from .face_live import gesture_cue

HANDS_UP = 0.8     # s from the start of a gesture clip until her hands are up (measured on the clips)
APART = 5.6        # s between two gesture starts: a clip (3 to 3.6 s) and the rest after it (1.8 s)
STEP = 0.02        # s per loudness reading
SENTENCE_GAP = 0.2  # s: a silence this long can be the end of a sentence
REACH = 1.2        # s: how far from its expected time a sentence end is looked for
RANK = ("concern", "question", "count", "emphasis", "explain", "warm")
_SENTENCE_END = re.compile(r"[.!?]+[\"')\]]*\s+")
MIN_SENTENCE = 12  # characters: "No." or "1." belongs to the sentence after it


def _sentences(text: str) -> list[tuple[int, str]]:
    """The sentences of a piece, each with where it starts."""

    found, start = [], 0
    for match in _SENTENCE_END.finditer(text):
        if match.end() - start >= MIN_SENTENCE:
            found.append((start, text[start:match.end()].strip()))
            start = match.end()
    if text[start:].strip():
        found.append((start, text[start:].strip()))
    return found


def _spoken_length(text: str) -> float:
    """How long a text takes to say, in letters: a digit is said as a word."""

    return sum(4.0 if char.isdigit() else 1.0 if char.isalpha() else 0.0 for char in text)


def _voiced(wav: bytes) -> list[bool]:
    """For each STEP of the sound, whether she is speaking."""

    with wave.open(io.BytesIO(wav)) as reader:
        if reader.getsampwidth() != 2:
            return []
        samples = array.array("h")
        rate, channels = reader.getframerate(), reader.getnchannels()
        samples.frombytes(reader.readframes(reader.getnframes()))
    if sys.byteorder == "big":
        samples.byteswap()
    size = max(1, round(rate * STEP)) * channels
    # Every 8th sample is plenty for loudness and keeps this to a few milliseconds.
    levels = [sum(map(abs, part)) / len(part) for at in range(0, len(samples), size) if (part := samples[at:at + size:8])]
    floor = max(levels, default=0) * 0.04
    return [level > floor for level in levels]


def word_times(text: str, wav: bytes, places: list[int]) -> list[float]:
    """About when the words at these places in the text are said, in seconds.

    Speech runs at a fairly even pace once its silences are left out; each sentence end is
    then moved to the silence nearest to it, so an error doesn't build up along the piece.
    """

    voiced = _voiced(wav)
    total = sum(voiced)
    length = _spoken_length(text)
    if not total or not length:
        return [0.0 for _ in places]
    spoken_by = [0]
    for on in voiced:
        spoken_by.append(spoken_by[-1] + on)

    gaps, at = [], 0
    while at < len(voiced):
        end = at
        while end < len(voiced) and not voiced[end]:
            end += 1
        if end > at and at > 0 and end < len(voiced) and (end - at) * STEP >= SENTENCE_GAP:
            gaps.append((at, end))
        at = max(end, at + 1)

    # Known points: (letters said, steps spoken), from the start through each sentence end.
    points = [(0.0, 0.0)]
    for start, _ in _sentences(text)[1:]:
        letters = _spoken_length(text[:start])
        base_letters, base_spoken = points[-1]
        expected = base_spoken + (letters - base_letters) / (length - base_letters) * (total - base_spoken)
        near = [spoken_by[gap[0]] for gap in gaps if spoken_by[gap[0]] > base_spoken and abs(spoken_by[gap[0]] - expected) * STEP <= REACH]
        if near:
            points.append((letters, min(near, key=lambda spoken: abs(spoken - expected))))
    points.append((length, float(total)))

    times = []
    for place in places:
        letters = _spoken_length(text[:place])
        index = next((i for i in range(1, len(points)) if letters < points[i][0]), len(points) - 1)
        (l0, s0), (l1, s1) = points[index - 1], points[index]
        spoken = s0 + (letters - l0) / max(1e-9, l1 - l0) * (s1 - s0)
        # The first step that is spoken after that much speech.
        step = next((i for i in range(len(voiced)) if voiced[i] and spoken_by[i] >= int(spoken)), len(voiced) - 1)
        times.append(step * STEP)
    return times


def plan_gestures(text: str, wav: bytes) -> list[tuple[str, float]]:
    """Her gestures for one spoken piece: (gesture, seconds into the sound to start it)."""

    text = str(text or "")
    cues = [(name, start + place) for start, sentence in _sentences(text) for name, place in [gesture_cue(sentence)] if name]
    if not cues:
        return []
    try:
        times = word_times(text, wav, [place for _, place in cues])
    except (wave.Error, EOFError, ValueError):  # not a sound this can read: as the piece starts
        cues, times = cues[:1], [0.0]
    kept: list[tuple[str, float]] = []
    for name, said in sorted(zip((name for name, _ in cues), times), key=lambda cue: (RANK.index(cue[0]), cue[1])):
        start = round(max(0.0, said - HANDS_UP), 2)
        if all(abs(start - other) >= APART for _, other in kept):
            kept.append((name, start))
    return sorted(kept, key=lambda move: move[1])


def gesture_header(text: str, wav: bytes) -> str:
    """The plan as the page reads it: "concern@0.00,question@7.42" ("" = she keeps still)."""

    return ",".join(f"{name}@{start:.2f}" for name, start in plan_gestures(text, wav))
