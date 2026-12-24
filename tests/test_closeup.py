"""The close-up kept for the phone: copied from the live face, its talking loop made only when nobody is using it."""
from __future__ import annotations

import io
import struct
import time

import pytest

from axiom_ai_engine import closeup
from axiom_ai_engine.closeup import Closeup
from axiom_ai_engine.face_live import LiveFace
from test_face_live import FAKE_FACE, call, make_wav, runtime, wait_for  # noqa: F401  (fixture)
from test_server import app  # noqa: F401  (fixture)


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


def test_a_fresh_start_or_a_reply_about_to_be_spoken_is_not_idle(app, runtime):  # noqa: F811
    server, services, _ = app
    assert not services._unused()  # just opened: she may be about to speak
    # A minute later. Both, because on a computer that has just started the clock itself is under a minute.
    services.opened = services.last_activity = time.monotonic() - 61
    assert services._unused()
    services.closeup._quiet = lambda: False
    assert call(server, "POST", "/api/settings", {"avatar_face": True, "avatar_face_runtime": str(runtime)})[0] == 200
    assert call(server, "POST", "/api/face/start", {})[0] == 200
    wait_for(lambda: services.face.state == "ready")
    services.last_activity = time.monotonic() - 61
    assert services._unused()
    assert call(server, "POST", "/api/face/begin", {})[0] == 200
    assert not services._unused()


BIG_FACE = FAKE_FACE.replace("import numpy as np", """import io
import numpy as np
from PIL import Image

def picture(w, h, seed):
    noise = np.random.default_rng(seed).integers(0, 255, (h // 8, w // 8, 3), dtype=np.uint8)
    out = io.BytesIO()
    Image.fromarray(noise).resize((w, h)).save(out, "JPEG", quality=95)
    return out.getvalue()

STILL, PATCHES = picture(1440, 1440, 0), [picture(960, 900, n) for n in range(1, 4)]""").replace("[10, 20, 74, 84], [128, 160], b\"STILL\"", "[240, 30, 1200, 930], [1440, 1440], STILL").replace("b\"JPG%d\" % self.sent", "PATCHES[self.sent % 3]")


def test_big_pictures_are_made_small_for_the_phone(keeper, runtime):  # noqa: F811
    Image = pytest.importorskip("PIL.Image")
    keep, face, settings, log, _ = keeper
    (runtime / "live" / "face.py").write_text(BIG_FACE)
    face.start(settings)
    wait_for(lambda: log, 50)
    assert log[0][0] == "closeup_kept", log
    assert keep.info() == {"box": [240, 30, 1200, 930], "size": [1440, 1440], "talk": True}  # where they are drawn stays
    size = lambda data: Image.open(io.BytesIO(data)).size  # noqa: E731
    assert size(keep.file("closeup-still")[0]) == (720, 720)
    for name in ("closeup-idle", "closeup-talk"):
        assert {size(frame) for frame in frames(keep.file(name)[0])} == {(480, 450)}
    assert len(keep.file("closeup-idle")[0]) < sum(map(len, face.idle)) / 3


def test_it_says_so_when_the_pictures_cannot_be_made_small(keeper, runtime):  # noqa: F811
    keep, face, settings, log, _ = keeper
    (runtime / "live" / "face.py").write_text(FAKE_FACE.replace("[128, 160]", "[1440, 1440]"))  # its pictures aren't real ones
    face.start(settings)
    wait_for(lambda: log)
    assert log == [("closeup_failed", {"kind": "ValueError", "why": "the pictures could not be made smaller"})] and keep.info() is None


def test_a_voice_that_fails_leaves_the_quiet_closeup(keeper):
    keep, face, settings, log, _ = keeper

    def broken(text):
        raise RuntimeError("C:\\Users\\someone")

    keep._say = broken
    face.start(settings)
    wait_for(lambda: log)
    assert log == [("closeup_failed", {"kind": "RuntimeError"})] and keep.info()["talk"] is False
