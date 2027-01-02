"""Where might this photo have been taken (photo.py)."""

from __future__ import annotations

import base64
import io
import json
import time

import pytest
from PIL import Image

from axiom_ai_engine import photo, room
from axiom_ai_engine.engine import build_args, vision_file
from axiom_ai_engine.config import DEFAULT_SETTINGS
from test_server import app, request  # noqa: F401

SHA = "ab" * 32
GOOD = {"clues": ["A sign in Japanese"], "places": [{"name": "Naha, Japan", "why": "The sign", "lat": 26.2124, "lon": 127.6809, "within_m": 5000, "sure": "medium"}]}


def jpeg(size=(320, 200), **extra):
    out = io.BytesIO()
    Image.new("RGB", size, (90, 120, 150)).save(out, "JPEG", **extra)
    return out.getvalue()


class Sam:
    def __init__(self, text):
        self.text, self.seen = text, []

    def chat(self, messages, **options):
        self.seen.append((messages, options))
        return {"content": self.text}


def body(by="sam", data=None, **more):
    return {"by": by, "view": "ground", "hint": "", "sha256": SHA, "photo": base64.b64encode(data or jpeg()).decode(), **more}


def wait(server):
    for _ in range(300):
        state = json.loads(request(server, "GET", "/api/photo")[1])
        if not state["busy"]:
            return state
        time.sleep(0.02)
    raise AssertionError("the photo was never read")


def test_off_until_it_is_switched_on(app):  # noqa: F811
    server, services, _ = app
    assert services.settings.load()["photo_places"] is False
    assert json.loads(request(server, "GET", "/api/photo")[1])["on"] is False
    assert request(server, "POST", "/api/photo", body())[0] == 403


def test_sam_reads_it_here_and_claude_is_never_asked(app, monkeypatch):  # noqa: F811
    server, services, _ = app
    services.settings.update({"photo_places": True})
    sam = Sam(json.dumps(GOOD))
    monkeypatch.setattr(services.photos, "_sam", lambda: sam)
    monkeypatch.setattr(room, "run_events", lambda *a, **k: pytest.fail("Claude was asked"))
    assert request(server, "POST", "/api/photo", body(hint="Japan,\n maybe"))[0] == 200
    result = wait(server)["result"]
    assert result["format"] == "photoplace-suggest-v1" and result["photo_sha256"] == SHA and result["view"] == "ground"
    assert result["places"] == GOOD["places"] and result["by"] == "Sam's own model, through Sam"
    messages, options = sam.seen[0]
    assert options["schema"]["required"] == ["clues", "places"]
    assert messages[1]["content"][0]["image_url"]["url"].startswith("data:image/jpeg;base64,") and "Japan, maybe" in messages[1]["content"][1]["text"]
    assert not any("Naha" in path.read_text(errors="replace") for path in services.home.rglob("*") if path.is_file())


def test_sams_own_high_is_not_passed_on(app, monkeypatch):  # noqa: F811
    server, services, _ = app
    services.settings.update({"photo_places": True})
    place = GOOD["places"][0]
    monkeypatch.setattr(services.photos, "_sam", lambda: Sam(json.dumps({"clues": [], "places": [{**place, "sure": "high"}, {**place, "sure": "low"}]})))
    assert request(server, "POST", "/api/photo", body())[0] == 200
    assert [item["sure"] for item in wait(server)["result"]["places"]] == ["medium", "low"]


def test_claude_gets_the_photo_with_no_tools(tmp_path, monkeypatch):
    seen = {}

    def run(command, prompt, folder, stop, on_event, seconds=0):
        seen.update(command=command, prompt=prompt)
        on_event({"type": "system", "subtype": "init", "tools": [], "mcp_servers": [], "apiKeySource": "none", "model": "claude-opus-5-6"})
        on_event({"type": "result", "result": "Here you go: " + json.dumps(GOOD), "usage": {}})
        return 0

    monkeypatch.setattr(room, "run_events", run)
    reader = photo.PhotoReader(lambda: pytest.fail("Sam was asked"), room.ClaudeSeat(), tmp_path / "seat" / "empty")
    picture = jpeg()
    reader.start(picture, by="claude", view="ground", hint="", photo_sha256=SHA)
    for _ in range(200):
        if not reader.busy():
            break
        time.sleep(0.02)
    assert reader.state()["result"]["by"] == "Claude Opus 5.6, through Sam"
    command = seen["command"]
    assert command[command.index("--tools") + 1] == "" and command[command.index("--input-format") + 1] == "stream-json"
    content = json.loads(seen["prompt"])["message"]["content"]
    assert base64.b64decode(content[0]["source"]["data"]) == picture and content[1]["type"] == "text"


def test_a_photo_that_still_says_where_it_was_taken_is_refused(app):  # noqa: F811
    server, services, _ = app
    services.settings.update({"photo_places": True})
    exif = Image.Exif()
    exif[0x8825] = {1: "N", 2: (26.0, 12.0, 0.0)}
    status, data, _ = request(server, "POST", "/api/photo", body(data=jpeg(exif=exif)))
    assert status == 400 and b"carries details" in data
    assert request(server, "POST", "/api/photo", body(data=jpeg(comment=b"Naha")))[0] == 400


@pytest.mark.parametrize("change", [{"photo": "%%%"}, {"photo": base64.b64encode(b"GIF89a....").decode()}, {"by": "chatgpt"}, {"view": "space"}, {"sha256": "x"}, {"photo": base64.b64encode(jpeg((2000, 900))).decode()}])
def test_anything_else_is_refused(app, change):  # noqa: F811
    server, services, _ = app
    services.settings.update({"photo_places": True})
    assert request(server, "POST", "/api/photo", {**body(), **change})[0] == 400


def test_only_real_positions_are_passed_on():
    place = GOOD["places"][0]
    bad = [{**place, "lat": 91}, {**place, "lat": "26"}, {**place, "lat": 0, "lon": 0}, {**place, "lon": float("nan")}, {**place, "name": " "}, "Naha"]
    result = photo.suggestion(json.dumps({"clues": ["x" * 500, 7], "places": bad + [{**place, "within_m": 9e9, "sure": "certain", "extra": 1}] * 9}), by="Sam", view="above", photo_sha256=SHA)
    assert len(result["places"]) == 5 and result["places"][0] == {**place, "within_m": 500000, "sure": "low"}
    assert [len(clue) for clue in result["clues"]] == [200]
    assert photo.suggestion('{"clues": [], "places": []}', by="Sam", view="above", photo_sha256=SHA)["places"] == []
    with pytest.raises(photo.PhotoError):
        photo.suggestion("I think it is Naha.", by="Sam", view="above", photo_sha256=SHA)


def test_her_eyes_open_only_with_the_setting_and_the_file(tmp_path):
    model = tmp_path / "Qwen3.5-9B-Q4_K_M.gguf"
    model.write_bytes(b"GGUF")
    settings = {**DEFAULT_SETTINGS, "photo_places": True}
    assert "--mmproj" not in build_args("llama-server", str(model), 1, settings)
    eyes = tmp_path / "mmproj-Qwen3.5-9B-BF16.gguf"
    eyes.write_bytes(b"GGUF")
    args = build_args("llama-server", str(model), 1, settings)
    assert args[args.index("--mmproj") + 1] == str(eyes) and "--no-mmproj-offload" in args
    assert "--mmproj" not in build_args("llama-server", str(model), 1, DEFAULT_SETTINGS)
    (tmp_path / "Other-7B-Q4_K_M.gguf").write_bytes(b"GGUF")
    assert vision_file(str(tmp_path / "Other-7B-Q4_K_M.gguf")) is None  # another model's eyes don't fit
    assert vision_file(str(model)) == eyes
