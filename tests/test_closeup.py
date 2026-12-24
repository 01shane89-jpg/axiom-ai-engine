"""The close-up kept for the phone: copied from the live face, its talking loop made only when nobody is using it."""
from __future__ import annotations

import struct
import time

import pytest

from axiom_ai_engine import closeup
from axiom_ai_engine.closeup import Closeup
from axiom_ai_engine.face_live import LiveFace
from test_face_live import FAKE_FACE, make_wav, runtime, wait_for  # noqa: F401  (fixture)


@pytest.fixture
def keeper(home, runtime, monkeypatch):  # noqa: F811
    monkeypatch.setattr(closeup, "LOOK_AGAIN", 0.02)
    face, log, free = LiveFace(home), [], {"now": True}
    keep = Closeup(home, face, say=lambda text: make_wav(6), quiet=lambda: free["now"], record=lambda event, **more: log.append((event, more)))
    yield keep, face, {"avatar_face_runtime": str(runtime)}, log, free
    face.stop()


def frames(data):
    out, at = [], 0
    while at < len(data):
        length = struct.unpack_from("<I", data, at)[0]
        out.append(data[at + 4:at + 4 + length])
        at += 4 + length
    return out


def test_it_is_kept_as_soon_as_the_face_has_loaded(keeper):
    keep, face, settings, log, _ = keeper
    assert keep.info() is None
    with pytest.raises(KeyError):
        keep.file("closeup-still")
    face.start(settings)
    wait_for(lambda: log)
    assert keep.info() == {"box": [10, 20, 74, 84], "size": [128, 160], "talk": True}
    assert keep.file("closeup-still") == (b"STILL", "image/jpeg")
    assert len(frames(keep.file("closeup-idle")[0])) == 140
    talk = frames(keep.file("closeup-talk")[0])
    assert log == [("closeup_kept", {"frames": len(talk)})]
    assert talk[0] == b"JPG6" and 100 < len(talk) < 150  # the start and the end are left out
    assert sorted(path.name for path in keep.folder.iterdir()) == ["closeup.json", "idle.bin", "still.jpg", "talk.bin"]


def test_it_is_made_once_for_each_look(keeper, runtime):  # noqa: F811
    keep, face, settings, log, _ = keeper
    face.start(settings)
    wait_for(lambda: log)
    face.stop()
    made = (keep.folder / "talk.bin").stat().st_mtime_ns
    face.start(settings)
    wait_for(lambda: face.state == "ready")
    time.sleep(0.2)
    assert len(log) == 1 and (keep.folder / "talk.bin").stat().st_mtime_ns == made
    face.stop()
    (runtime / "live" / "face.py").write_text(FAKE_FACE.replace("STILL", "OTHER"))
    face.start(settings)
    wait_for(lambda: len(log) == 2)
    assert keep.file("closeup-still")[0] == b"OTHER"


def test_whoever_talks_with_it_goes_first(keeper):
    keep, face, settings, log, free = keeper
    free["now"] = False
    face.start(settings)
    wait_for(lambda: keep.info())
    time.sleep(0.1)
    assert keep.info()["talk"] is False and face.session is None  # waiting, not in the way
    mine = []

    def say(text):
        if not mine:
            free["now"] = False  # someone starts an answer just now
            mine.append(face.begin())
        return make_wav(6)

    keep._say = say
    free["now"] = True
    wait_for(lambda: mine)
    time.sleep(0.1)
    assert face.session.id == mine[0] and not face.session.stopped
    free["now"] = True
    wait_for(lambda: log)
    assert log[0][0] == "closeup_kept"


def test_a_voice_that_fails_leaves_the_quiet_closeup(keeper):
    keep, face, settings, log, _ = keeper

    def broken(text):
        raise RuntimeError("C:\\Users\\someone")

    keep._say = broken
    face.start(settings)
    wait_for(lambda: log)
    assert log == [("closeup_failed", {"kind": "RuntimeError"})] and keep.info()["talk"] is False
