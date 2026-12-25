"""Sam's live face: the worker protocol, frame timing and the routes, with a fake runtime.

The real runtime (Ditto, TensorRT, her picture) only exists on the laptop. The fake one
here has the same small API as its live/face.py and makes one tiny "frame" per 640
samples of 16 kHz sound, the way the real model does.
"""
from __future__ import annotations

import io
import json
import os
import struct
import sys
import time
import wave

import pytest

from pathlib import Path

from axiom_ai_engine import face_live
from axiom_ai_engine.face_live import FaceError, LiveFace, check_runtime, pad_wav_to_frames
from test_server import app, request  # noqa: F401  (fixture)

FAKE_FACE = '''
import numpy as np

class Sam:
    def __init__(self):
        self.box, self.size, self.still, self.open = [10, 20, 74, 84], [128, 160], b"STILL", False
        self.prepare()

    def prepare(self):
        self.open, self.fed, self.sent, self.stopped, self.cb = True, 0, 0, False, None

    def begin(self, cb):
        if not self.open:
            self.prepare()
        self.cb = cb

    def feed(self, pcm):
        assert pcm.dtype == np.float32
        self.fed += len(pcm)
        while not self.stopped and (self.sent + 1) * 640 <= self.fed:
            self.cb(self.sent, b"JPG%d" % self.sent)
            self.sent += 1

    def finish(self):
        self.close()

    def cancel(self):
        self.stopped = True

    def close(self):
        self.open = False
'''


def make_wav(seconds: float, rate: int = 24000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(struct.pack("<h", 1000) * int(seconds * rate))
    return buffer.getvalue()


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    folder = tmp_path / "avatar-ditto"
    (folder / "live").mkdir(parents=True)
    (folder / "live" / "face.py").write_text(FAKE_FACE)
    scripts = folder / ".venv" / ("Scripts" if os.name == "nt" else "bin")
    scripts.mkdir(parents=True)
    (scripts / ("python.exe" if os.name == "nt" else "python")).write_bytes(b"")
    # The runtime's own Python is found by path; run this Python in its place (Windows
    # can't make the link a real runtime would have).
    found = face_live.runtime_python
    monkeypatch.setattr(face_live, "runtime_python", lambda path: found(path) and Path(sys.executable))
    return folder


def wait_for(check, timeout=20.0):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        value = check()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("timed out")


def unpack(data: bytes) -> dict[int, bytes]:
    frames, at = {}, 0
    while at < len(data):
        index, length = struct.unpack("<II", data[at:at + 8])
        frames[index] = data[at + 8:at + 8 + length]
        at += 8 + length
    return frames


def test_speech_is_padded_to_whole_frames():
    padded, rate, frames, floats = pad_wav_to_frames(make_wav(0.05))  # 1200 samples at 24 kHz
    assert (rate, frames) == (24000, 2)  # 1.25 frames -> 2
    with wave.open(io.BytesIO(padded)) as reader:
        assert reader.getnframes() == 2 * 960
    assert len(floats) == 2 * 960 * 4


def test_runtime_folder_is_checked(tmp_path, runtime):
    with pytest.raises(FaceError):
        check_runtime("")
    with pytest.raises(FaceError):
        check_runtime(str(tmp_path / "missing"))
    with pytest.raises(FaceError):
        check_runtime(str(tmp_path))  # no live/face.py
    python, live = check_runtime(str(runtime))
    assert live == runtime / "live" and python.exists()
    (runtime / ".venv").rename(runtime / "no-venv")
    with pytest.raises(FaceError):
        check_runtime(str(runtime))  # no Python in the runtime


def test_reply_frames_follow_the_sound_in_order(home, runtime):
    face = LiveFace(home)
    try:
        face.start({"avatar_face_runtime": str(runtime)})
        wait_for(lambda: face.status()["state"] == "ready")
        status = face.status()
        assert status["box"] == [10, 20, 74, 84] and status["size"] == [128, 160] and face.still == b"STILL"
        assert len(face.idle) == 140  # 6 s of quiet makes her idle loop
        session = face.begin()
        # Pieces sent out of order still land on the timeline in order.
        import threading
        results = {}
        late = threading.Thread(target=lambda: results.setdefault(1, face.feed(session, 1, make_wav(0.5))))
        late.start()
        time.sleep(0.1)
        results[0] = face.feed(session, 0, make_wav(0.3))
        late.join(5)
        assert results[0][1:] == (0, 8) and results[1][1:] == (8, 13)  # start frame, frame count
        face.clock(session, 0.0)
        face.end(session)
        wait_for(lambda: face.frames(session, -1)[1]["done"])
        data, info = face.frames(session, -1)
        frames = unpack(data)
        assert info["planned"] == 21
        # 21 frames of speech plus 0.4 s (10 frames) of quiet so her mouth closes.
        assert sorted(frames) == list(range(31)) and frames[5] == b"JPG5"
        assert unpack(face.frames(session, 29)[0]).keys() == {30}
    finally:
        face.stop()
    assert face.status()["state"] == "off"


def test_cancel_stops_the_reply_and_a_new_one_starts(home, runtime):
    face = LiveFace(home)
    try:
        face.start({"avatar_face_runtime": str(runtime)})
        wait_for(lambda: face.status()["state"] == "ready")
        first = face.begin()
        face.feed(first, 0, make_wav(0.2))
        face.cancel(first)
        with pytest.raises(FaceError):
            face.feed(first, 1, make_wav(0.2))  # out of turn after a stop
        second = face.begin()
        assert second != first
        with pytest.raises(FaceError):
            face.frames(first, -1)  # the old reply is over
        face.feed(second, 0, make_wav(0.2))
        face.end(second)
        wait_for(lambda: face.frames(second, -1)[1]["done"])
        assert sorted(unpack(face.frames(second, -1)[0])) == list(range(15))
    finally:
        face.stop()


def test_a_broken_runtime_reports_an_error(home, runtime):
    (runtime / "live" / "face.py").write_text("raise RuntimeError('no card')\n")
    face = LiveFace(home)
    try:
        face.start({"avatar_face_runtime": str(runtime)})
        wait_for(lambda: face.status()["state"] == "error")
        assert "could not load" in face.status()["error"]
        with pytest.raises(FaceError):
            face.begin()
    finally:
        face.stop()


def call(server, method, path, body=None):
    status, data, headers = request(server, method, path, body)
    return status, data, headers


def test_face_routes_are_off_until_turned_on(app, runtime):  # noqa: F811
    server, services, _ = app
    status, data, _ = call(server, "GET", "/api/face/status")
    assert status == 200 and json.loads(data)["enabled"] is False
    assert call(server, "POST", "/api/face/start", {})[0] == 409
    assert call(server, "POST", "/api/face/begin", {})[0] == 409
    assert call(server, "GET", "/api/face/frames?session=../etc&after=0")[0] == 400
    assert call(server, "POST", "/api/face/clock", {"session": "f" + "0" * 16, "t": "soon"})[0] == 400
    # A bad face field on speech is refused before anything is said.
    assert call(server, "POST", "/api/voice/speak", {"text": "hi", "face": {"session": 1}})[0] == 400
    # The runtime folder must exist.
    assert call(server, "POST", "/api/settings", {"avatar_face_runtime": str(runtime / "nope")})[0] == 400
    # Without the token nothing answers.
    assert request(server, "GET", "/api/face/status", token=False)[0] == 403


def test_speech_with_face_end_to_end(app, runtime, monkeypatch):  # noqa: F811
    server, services, _ = app
    monkeypatch.setattr(services.tts, "synthesize", lambda text, settings, language=None: make_wav(0.3))
    assert call(server, "POST", "/api/settings", {"avatar_face": True, "avatar_face_runtime": str(runtime)})[0] == 200
    assert call(server, "POST", "/api/face/start", {})[0] == 200
    wait_for(lambda: json.loads(call(server, "GET", "/api/face/status")[1])["state"] == "ready")
    status, data, headers = call(server, "GET", "/api/face/still")
    assert status == 200 and data == b"STILL" and headers["Content-Type"] == "image/jpeg"
    status, data, _ = call(server, "GET", "/api/face/idle")
    assert status == 200 and data.startswith(struct.pack("<I", 4) + b"JPG0")
    session = json.loads(call(server, "POST", "/api/face/begin", {})[1])["session"]
    status, wav, headers = call(server, "POST", "/api/voice/speak", {"text": "Hello", "face": {"session": session, "seq": 0}})
    assert status == 200 and headers["X-Face-Start"] == "0" and headers["X-Face-Frames"] == "8"
    with wave.open(io.BytesIO(wav)) as reader:
        assert reader.getnframes() == 8 * 960
    # Speech without a face session plays as before, with no face headers.
    status, _, headers = call(server, "POST", "/api/voice/speak", {"text": "Hello"})
    assert status == 200 and "X-Face-Start" not in headers
    assert call(server, "POST", "/api/face/clock", {"session": session, "t": 0.1})[0] == 200
    assert call(server, "POST", "/api/face/end", {"session": session})[0] == 200
    wait_for(lambda: call(server, "GET", f"/api/face/frames?session={session}&after=-1")[2].get("X-Face-Done") == "1")
    status, data, headers = call(server, "GET", f"/api/face/frames?session={session}&after=-1")
    assert sorted(unpack(data)) == list(range(18)) and headers["X-Face-Planned"] == "8"
    # A GPU job takes the card: her face lets go too.
    services.arbiter.acquire("job1")
    assert services.face.status()["state"] == "off"
    assert call(server, "POST", "/api/face/start", {})[0] == 409
    services.arbiter.release("job1")
    entries = [entry["event"] for entry in services.audit.tail()]
    assert "face_started" in entries


def test_end_can_come_before_the_last_piece_arrives(home, runtime):
    # The window says "that's all" as soon as it has asked for the last piece; the end
    # waits for pieces still being made, so none is lost and her mouth finishes.
    import threading
    face = LiveFace(home)
    try:
        face.start({"avatar_face_runtime": str(runtime)})
        wait_for(lambda: face.status()["state"] == "ready")
        session = face.begin()
        face.feed(session, 0, make_wav(0.2))
        ender = threading.Thread(target=face.end, args=(session, 2))
        ender.start()
        time.sleep(0.2)
        assert ender.is_alive()  # still waiting for piece 1
        face.feed(session, 1, make_wav(0.2))
        ender.join(5)
        wait_for(lambda: face.frames(session, -1)[1]["done"])
        assert sorted(unpack(face.frames(session, -1)[0])) == list(range(20))  # 5 + 5 + 10 quiet
    finally:
        face.stop()


def test_end_rejects_a_bad_piece_count(app):  # noqa: F811
    server, *_ = app
    assert call(server, "POST", "/api/face/end", {"session": "f" + "0" * 16, "pieces": "all"})[0] == 400


def test_sync_report_is_numbers_only(app):  # noqa: F811
    server, services, _ = app
    session = "f" + "1" * 16
    assert call(server, "POST", "/api/face/report", {"session": session, "speaking": 250, "held": 3, "worstLag": 2, "stalls": 1, "stalledMs": 400})[0] == 200
    line = json.loads((services.home / "face-sync.log").read_text().splitlines()[-1])
    assert line["stalls"] == 1 and line["speaking"] == 250 and line["session"] == session
    assert call(server, "POST", "/api/face/report", {"session": session, "held": "lots"})[0] == 400
    assert call(server, "POST", "/api/face/report", {"session": "x", "held": 1})[0] == 400


def test_mood_for_reads_the_words():
    from axiom_ai_engine.face_live import mood_for
    assert mood_for("Hi, I'm Sam. Good news, the build works.") == "warm"
    assert mood_for("Unfortunately two people were injured in the attack.") == "concerned"
    assert mood_for("Do you want me to keep watching that area?") == "question"
    assert mood_for("Sorry, is that the right file?") == "concerned"  # bad news beats a question
    assert mood_for("The ship left port at nine.") == "neutral"
    assert mood_for("That's wonderful news, you passed the whole thing on your very first try!") == "warm"
    assert mood_for("That never works on this laptop.") == "neutral"
    assert mood_for("It isn't ready yet.") == "neutral"
    assert mood_for("Not bad at all, and the fix works.") == "warm"


def test_moods_reach_a_runtime_that_has_them_and_old_ones_ignore_them(home, runtime):
    # A runtime with set_mood gets the mood for each piece before its sound.
    face_py = runtime / "live" / "face.py"
    face_py.write_text(FAKE_FACE + '''
    def set_mood(self, mood, strength, start, frames):
        from pathlib import Path
        with open(Path(__file__).with_name("moods.log"), "a") as log:
            log.write(f"{mood} {strength} {start} {frames} fed={self.fed}\\n")
''')
    face = LiveFace(home)
    try:
        face.start({"avatar_face_runtime": str(runtime)})
        wait_for(lambda: face.status()["state"] == "ready")
        session = face.begin()
        face.feed(session, 0, make_wav(0.3), mood="warm", strength=0.5)
        face.feed(session, 1, make_wav(0.5), mood="question", strength=0.5)
        face.feed(session, 2, make_wav(0.2))  # no mood: nothing sent
        face.clock(session, 0.0)
        face.end(session)
        wait_for(lambda: face.frames(session, -1)[1]["done"])
    finally:
        face.stop()
    lines = (runtime / "live" / "moods.log").read_text().splitlines()
    assert lines == ["warm 0.5 0 8 fed=0", "question 0.5 8 13 fed=5120"]


def test_speech_route_sends_moods_only_when_turned_on(app, runtime, monkeypatch):  # noqa: F811
    server, services, holder = app
    sent = []
    monkeypatch.setattr(services.face, "feed", lambda session, seq, audio, mood="", strength=0.0: sent.append((mood, strength)) or (audio, 0, 1))
    monkeypatch.setattr(services.tts, "synthesize", lambda text, settings, language=None: make_wav(0.2))
    for strength, want in ((0.5, ("question", 0.5)), (0.0, ("", 0.0))):
        current = json.loads(request(server, "GET", "/api/state")[1])["settings"]
        assert request(server, "POST", "/api/settings", {**current, "avatar_face_moods": strength})[0] == 200
        request(server, "POST", "/api/voice/speak", {"text": "Shall we go on?", "face": {"session": "s", "seq": 0}})
        assert sent[-1] == want
    current = json.loads(request(server, "GET", "/api/state")[1])["settings"]
    assert request(server, "POST", "/api/settings", {**current, "avatar_face_moods": 2})[0] == 400


def test_gesture_for_picks_by_meaning_and_mostly_none():
    from axiom_ai_engine.face_live import GESTURES, gesture_for
    assert gesture_for("Unfortunately the feed failed overnight.") == "concern"
    assert gesture_for("Do you want me to send it now?") == "question"
    assert gesture_for("Good morning, Shane.") == "warm"
    assert gesture_for("First, the port closures in the south are spreading.") == "count"
    assert gesture_for("There are three things to watch in the north today.") == "count"
    assert gesture_for("This one is really important for the brief tomorrow.") == "emphasis"
    assert gesture_for("It slowed down because the card was in silent mode.") == "explain"
    # Plain statements and short asides: she keeps still.
    assert gesture_for("The report is in your downloads folder now.") == ""
    assert gesture_for("Okay.") == ""
    assert gesture_for("") == ""
    # Worry wins over a greeting; a no-word stops the greeting smile.
    assert gesture_for("Hi, sorry, the upload failed.") == "concern"
    assert {gesture_for(t) for t in ["Thanks!", "Hello there"]} <= set(GESTURES) | {""}


def test_speech_route_says_which_gesture(app):  # noqa: F811
    server, services, *_ = app
    services.tts.synthesize = lambda text, settings, language=None: make_wav(0.3)
    status, _, headers = request(server, "POST", "/api/voice/speak", {"text": "Do you want the full list?"})
    assert status == 200 and headers.get("X-Sam-Gesture") == "question@0.00"
    status, _, headers = request(server, "POST", "/api/voice/speak", {"text": "The file is saved."})
    assert status == 200 and headers.get("X-Sam-Gesture") == ""


def test_gesture_for_overnight_misfits():
    """Misfits found in the 23 Dec overnight run on 30 real replies."""
    from axiom_ai_engine.face_live import gesture_for
    # Everyday intelligence words are not bad news.
    assert gesture_for("This reduces the risk of losing the whole archive tonight.") != "concern"
    assert gesture_for("There are missing details in the threat intelligence report.") != "concern"
    assert gesture_for("I'm sorry to hear your dog died this morning.") == "concern"
    # "First" inside a name is not a list; a numbered line is.
    assert gesture_for("Pack the First Aid Kit before you go out on the trail.") != "count"
    assert gesture_for("1. Check the port closures in the south first.") == "count"
    # Thanks back and goodnights are warm.
    assert gesture_for("You're welcome!") == "warm"
    assert gesture_for("Goodnight, Shane.") == "warm"
