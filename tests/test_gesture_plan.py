"""Her gestures land on the words that call for them, not at the start of the piece."""
import array
import io
import math
import shutil
import subprocess
import wave
from pathlib import Path

import pytest

from axiom_ai_engine.face_live import gesture_cue
from axiom_ai_engine.gesture_plan import APART, HANDS_UP, gesture_header, plan_gestures, word_times

MOVES = Path(__file__).resolve().parents[1] / "src" / "axiom_ai_engine" / "ui" / "moves.js"


def speech(*parts: tuple[float, float], rate: int = 24000) -> bytes:
    """(seconds of voice, seconds of silence after it), as a WAV."""
    samples = array.array("h")
    for voice, silence in parts:
        samples.extend(int(9000 * math.sin(i * 0.05)) for i in range(int(voice * rate)))
        samples.extend([0] * int(silence * rate))
    out = io.BytesIO()
    with wave.open(out, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(samples.tobytes())
    return out.getvalue()


def test_a_question_at_the_end_is_not_gestured_at_the_start():
    text = "The upload is finished and the map is up to date. Do you want me to run it again?"
    # The first sentence is said slowly, so counting letters alone would be early.
    [(name, start)] = plan_gestures(text, speech((5.0, 0.6), (2.0, 0.2)))
    assert name == "question" and start == pytest.approx(5.6 - HANDS_UP, abs=0.1)


def test_the_word_inside_a_sentence_sets_the_time():
    text = "I would keep that one because the others repeat the same old claims."
    said = word_times(text, speech((4.0, 0.3)), [text.index("because")])[0]
    assert 1.0 < said < 1.7
    assert plan_gestures(text, speech((4.0, 0.3))) == [("explain", pytest.approx(said - HANDS_UP, abs=0.011))]


def test_when_two_are_too_close_the_one_that_matters_more_stays():
    text = "Good morning, Shane, it is good to see you. Unfortunately the feed failed. Do you want the log?"
    close = plan_gestures(text, speech((2.0, 0.4), (1.5, 0.4), (1.2, 0.2)))
    assert [name for name, _ in close] == ["concern"]
    spread = plan_gestures(text, speech((8.0, 0.4), (8.0, 0.4), (4.0, 0.2)))
    assert [name for name, _ in spread] == ["warm", "concern", "question"]
    starts = [start for _, start in spread]
    assert all(b - a >= APART for a, b in zip(starts, starts[1:]))


def test_plain_or_unreadable_sound_never_breaks_speech():
    assert gesture_header("The report is in your downloads folder now.", b"not a wav") == ""
    assert gesture_header("Do you want the full list?", b"not a wav") == "question@0.00"
    assert gesture_header("Do you want the full list?", speech((0.0, 1.0))) == "question@0.00"
    assert gesture_header("Do you want the full list?", speech()) == "question@0.00"


def test_cue_says_which_word():
    text = "  The southern feed failed at four."
    name, place = gesture_cue(text)
    assert name == "concern" and text[place:].startswith("failed")


CHECK = r"""
const assert = require("node:assert/strict");
const moves = require(process.argv[2]);
assert.deepEqual(moves.read("question@3.20,warm@0.00"), [{ name: "warm", at: 0 }, { name: "question", at: 3.2 }]);
for (const bad of ["", null, "question", "<b>@1", "question@-1", "question@x"]) assert.deepEqual(moves.read(bad), []);
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
(async () => {
  let time = 0, done = [];
  const act = (name) => done.push(name);
  moves.follow("warm@0.00,question@0.30", () => time, act);
  assert.deepEqual(done, ["warm"]);
  await wait(500);  // the sound is held (her face is catching up): the gesture waits too
  assert.deepEqual(done, ["warm"]);
  time = 0.31; await wait(400);
  assert.deepEqual(done, ["warm", "question"]);
  // Stopped: nothing more. Long past: left out. A new piece replaces the old plan.
  let sound = 0; done = [];
  moves.follow("count@0.20", () => sound, act); sound = null; await wait(300);
  moves.follow("count@0.10,explain@5.00", () => 4.99, act);
  let old = 0;
  moves.follow("concern@0.20", () => old, act);
  moves.follow("", () => 0, act);
  old = 0.2; await wait(300);
  assert.deepEqual(done, ["explain"]);
})().catch((error) => { console.error(error); process.exit(1); });
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
def test_gestures_start_with_the_sound(tmp_path):
    script = tmp_path / "check.cjs"
    script.write_text(CHECK, encoding="utf-8")
    result = subprocess.run(["node", str(script), str(MOVES)], capture_output=True, text=True, timeout=60, encoding="utf-8")
    assert result.returncode == 0, result.stderr


def test_both_pages_load_the_shared_script():
    from axiom_ai_engine import door, server
    for module, page in ((server, "index.html"), (door, "door.html")):
        assert '<script src="/moves.js">' in (MOVES.parent / page).read_text(encoding="utf-8")
        assert '"/moves.js"' in Path(module.__file__).read_text(encoding="utf-8")
