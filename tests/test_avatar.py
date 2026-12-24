"""The avatar script is served like the other page files and loads before the app."""
from __future__ import annotations

import json

from test_server import app, request  # noqa: F401  (fixture)


def call(server, method, path, body=None, token=True):
    status, data, _ = request(server, method, path, body, token=token)
    return status, json.loads(data or b"{}")


def test_avatar_script_is_served(app):  # noqa: F811
    server, *_ = app
    status, data, headers = request(server, "GET", "/avatar.js", token=False)
    assert status == 200 and b"const AxiomAvatar" in data
    assert headers["Content-Type"].startswith("text/javascript")
    assert "script-src 'self'" in headers["Content-Security-Policy"]
    page = request(server, "GET", "/", token=False)[1]
    assert b'id="avatar-canvas"' in page
    assert page.index(b"/avatar.js") < page.index(b"/sam.js") < page.index(b"/app.js")
    # The old photo-bending face is gone.
    assert b"/face.js" not in page
    assert request(server, "GET", "/face.js", token=False)[0] == 404
    status, data, _ = request(server, "GET", "/sam.js", token=False)
    assert status == 200 and b"const AxiomSam" in data


def test_avatar_never_reroutes_sound_before_audio_runs(app):  # noqa: F811
    # Rerouting an <audio> into a suspended AudioContext would silence the answer.
    server, *_ = app
    data = request(server, "GET", "/avatar.js", token=False)[1].decode()
    reroute = data.index("createMediaElementSource")
    guard = data.rindex('state !== "running"', 0, reroute)
    assert guard < reroute


def test_avatar_picture_set_checked_and_removed(app, tmp_path):  # noqa: F811
    server, *_ = app
    assert call(server, "GET", "/api/avatar")[1]["picture"] is None
    picture = tmp_path / "face.png"
    picture.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 64)
    status, data = call(server, "POST", "/api/avatar", {"path": str(picture)})
    assert status == 200 and data["picture"].startswith("data:image/png;base64,")
    assert call(server, "GET", "/api/avatar")[1]["picture"] == data["picture"]
    # Not a picture (checked by its bytes, not its name): refused, the old one stays.
    fake = tmp_path / "evil.png"
    fake.write_text("<script>alert(1)</script>")
    status, data = call(server, "POST", "/api/avatar", {"path": str(fake)})
    assert status == 400 and "PNG" in data["error"]
    assert call(server, "GET", "/api/avatar")[1]["picture"] is not None
    assert request(server, "POST", "/api/avatar", {"path": str(tmp_path / "missing.png")})[0] == 400
    assert request(server, "POST", "/api/avatar", {"path": str(picture)}, token=False)[0] in (401, 403)
    assert call(server, "DELETE", "/api/avatar")[1]["picture"] is None


def test_avatar_picture_size_limit(tmp_path):
    from axiom_ai_engine.avatar import MAX_PICTURE_BYTES, AvatarError, AvatarStore
    import pytest
    big = tmp_path / "big.jpg"
    big.write_bytes(b"\xff\xd8\xff" + b"\0" * MAX_PICTURE_BYTES)
    with pytest.raises(AvatarError):
        AvatarStore(tmp_path / "home").set_from(str(big))


def test_avatar_fullbody_picture_is_its_own_slot(app, tmp_path):  # noqa: F811
    server, *_ = app
    assert call(server, "GET", "/api/avatar/fullbody")[1]["picture"] is None
    face = tmp_path / "face.png"
    face.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\1" * 64)
    body = tmp_path / "body.jpg"
    body.write_bytes(b"\xff\xd8\xff" + b"\2" * 64)
    assert call(server, "POST", "/api/avatar", {"path": str(face)})[0] == 200
    status, data = call(server, "POST", "/api/avatar/fullbody", {"path": str(body)})
    assert status == 200 and data["picture"].startswith("data:image/jpeg;base64,")
    # The two pictures don't replace or remove each other.
    assert call(server, "GET", "/api/avatar")[1]["picture"].startswith("data:image/png")
    assert call(server, "DELETE", "/api/avatar")[1]["picture"] is None
    assert call(server, "GET", "/api/avatar/fullbody")[1]["picture"] == data["picture"]
    # Checked by its bytes, and only with the app's token.
    fake = tmp_path / "evil.png"
    fake.write_text("<svg onload=alert(1)>")
    assert call(server, "POST", "/api/avatar/fullbody", {"path": str(fake)})[0] == 400
    assert request(server, "POST", "/api/avatar/fullbody", {"path": str(body)}, token=False)[0] in (401, 403)
    assert call(server, "DELETE", "/api/avatar/fullbody")[1]["picture"] is None


def test_avatar_sitting_pictures_are_their_own_slots(app, tmp_path):  # noqa: F811
    server, *_ = app
    sit = tmp_path / "sit.png"
    sit.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\3" * 64)
    down = tmp_path / "down.webp"
    down.write_bytes(b"RIFF\0\0\0\0WEBP" + b"\4" * 64)
    body = tmp_path / "body.jpg"
    body.write_bytes(b"\xff\xd8\xff" + b"\2" * 64)
    assert call(server, "POST", "/api/avatar/fullbody", {"path": str(body)})[0] == 200
    for slot in ("sitting", "sitting-work"):
        assert call(server, "GET", f"/api/avatar/{slot}")[1]["picture"] is None
    assert call(server, "POST", "/api/avatar/sitting", {"path": str(sit)})[1]["picture"].startswith("data:image/png")
    assert call(server, "POST", "/api/avatar/sitting-work", {"path": str(down)})[1]["picture"].startswith("data:image/webp")
    # None of the pictures replace each other.
    assert call(server, "GET", "/api/avatar/fullbody")[1]["picture"].startswith("data:image/jpeg")
    assert call(server, "DELETE", "/api/avatar/sitting-work")[1]["picture"] is None
    assert call(server, "GET", "/api/avatar/sitting")[1]["picture"].startswith("data:image/png")
    # Checked by its bytes, only with the app's token, and no other slot names.
    fake = tmp_path / "evil.png"
    fake.write_text("<svg onload=alert(1)>")
    assert call(server, "POST", "/api/avatar/sitting", {"path": str(fake)})[0] == 400
    assert request(server, "POST", "/api/avatar/sitting", {"path": str(sit)}, token=False)[0] in (401, 403)
    assert call(server, "POST", "/api/avatar/sitting-other", {"path": str(sit)})[0] == 404
    # Each sitting picture has its own lip colour match, blended as she looks down at her hands.
    script = request(server, "GET", "/sam.js", token=False)[1].decode()
    assert "SEAT_GAIN_DOWN = [" in script and "(SEAT_GAIN_DOWN[i]-g)*seated.at[5]" in script


def test_avatar_store_refuses_unknown_slot(tmp_path):
    import pytest
    from axiom_ai_engine.avatar import AvatarStore
    with pytest.raises(ValueError):
        AvatarStore(tmp_path).load("../secrets")


def test_sam_panel_has_full_body_switch(app):  # noqa: F811
    server, *_ = app
    page = request(server, "GET", "/", token=False)[1]
    assert b'id="sam-body"' in page and b"data-sam-figure" in page and b'id="avatar-body-use"' in page
    script = request(server, "GET", "/sam.js", token=False)[1].decode()
    # Her voice is never held back for a face that isn't on screen.
    assert "faceShown() && view.after" in script


def test_avatar_clips_set_served_and_checked(app, tmp_path):  # noqa: F811
    server, *_ = app
    assert call(server, "GET", "/api/avatar/clips")[1]["clips"] == []
    video = tmp_path / "sam-idle.mp4"
    video.write_bytes(b"\0\0\0\x18ftypisom" + b"\3" * 64)
    status, data = call(server, "POST", "/api/avatar/clips/idle", {"path": str(video)})
    assert status == 200 and data["clips"] == ["idle"]
    status, payload, headers = request(server, "GET", "/api/avatar/clips/idle")
    assert status == 200 and headers["Content-Type"] == "video/mp4" and payload == video.read_bytes()
    assert request(server, "GET", "/api/avatar/clips/sit")[0] == 404
    # Not a video, an unknown clip name, or no token: refused.
    fake = tmp_path / "evil.mp4"
    fake.write_text("<script>alert(1)</script>")
    assert call(server, "POST", "/api/avatar/clips/talk", {"path": str(fake)})[0] == 400
    assert request(server, "POST", "/api/avatar/clips/..%2Fsecret", {"path": str(video)})[0] == 404
    assert request(server, "GET", "/api/avatar/clips/idle", token=False)[0] in (401, 403)
    assert call(server, "DELETE", "/api/avatar/clips/idle")[1]["clips"] == []


def test_body_pose_setting_is_checked(app):  # noqa: F811
    server, *_ = app
    assert call(server, "POST", "/api/settings", {"avatar_body_pose": "sit"})[0] == 200
    assert call(server, "POST", "/api/settings", {"avatar_body_pose": "dance"})[0] == 400


def test_gesture_and_posture_clips_are_accepted(app, tmp_path):  # noqa: F811
    server, *_ = app
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"\0\0\0\x18ftypisom" + b"\4" * 64)
    for name in ("shift", "work", "sit-shift", "question", "count"):
        assert call(server, "POST", f"/api/avatar/clips/{name}", {"path": str(video)})[0] == 200
    assert set(call(server, "GET", "/api/avatar/clips")[1]["clips"]) == {"shift", "work", "sit-shift", "question", "count"}
    assert request(server, "POST", "/api/avatar/clips/dance", {"path": str(video)})[0] == 404
    page = request(server, "GET", "/", token=False)[1]
    assert b"data-sam-work" in page
    script = request(server, "GET", "/sam.js", token=False)[1].decode()
    # A gesture plays once (no loop) and returns to rest; working ends when she speaks.
    assert "show(clip, false)" in script and 'classList.contains("sam-speaking")) return "work"' in script


def test_mouth_tracks_are_checked_strictly(app):  # noqa: F811
    server, services, *_ = app
    folder = services.avatar.folder
    folder.mkdir(parents=True, exist_ok=True)
    assert call(server, "GET", "/api/avatar/mouths")[1]["mouths"] is None
    (folder / "mouths.json").write_text(json.dumps({
        "head": [290, 370, 60], "fullbody": [512, 300, 40, 0],
        "clips": {"idle": {"fps": 25, "frames": [[360, 250, 30, 2.5]] * 3}, "evil": {"fps": 25, "frames": [[1, 2, 3, 4]]},
                  "talk": {"fps": 25, "frames": [["<script>", 0, 0, 0]]}}}))
    mouths = call(server, "GET", "/api/avatar/mouths")[1]["mouths"]
    # A bad entry anywhere makes the whole file unused; unknown clip names are dropped.
    assert mouths is None
    (folder / "mouths.json").write_text(json.dumps({
        "head": [290, 370, 60], "fullbody": [512, 300, 40, 0],
        "clips": {"idle": {"fps": 25, "frames": [[360, 250, 30, 2.5]] * 3}, "evil": {"fps": 25, "frames": [[1, 2, 3, 4]]}}}))
    mouths = call(server, "GET", "/api/avatar/mouths")[1]["mouths"]
    assert mouths["head"] == [290, 370, 60] and list(mouths["clips"]) == ["idle"]
    (folder / "mouths.json").write_text(json.dumps({"head": [661, 615, 134, -3.65], "clips": {}}))
    assert call(server, "GET", "/api/avatar/mouths")[1]["mouths"]["head"] == [661, 615, 134, -3.65]
    (folder / "mouths.json").write_text("not json")
    assert call(server, "GET", "/api/avatar/mouths")[1]["mouths"] is None
    assert request(server, "GET", "/api/avatar/mouths", token=False)[0] in (401, 403)
    script = request(server, "GET", "/sam.js", token=False)[1].decode()
    # In full body with her lips shown, her voice waits for her face again.
    assert "view.mouthOn ||" in script


def test_working_moves_and_tap_points(app, tmp_path):  # noqa: F811
    server, services, *_ = app
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"\0\0\0\x18ftypisom" + b"\4" * 64)
    for name in ("work", "work2", "work3", "work4"):
        assert call(server, "POST", f"/api/avatar/clips/{name}", {"path": str(video)})[0] == 200
        assert request(server, "GET", f"/api/avatar/clips/{name}")[0] == 200
    assert request(server, "POST", "/api/avatar/clips/work5", {"path": str(video)})[0] == 404
    folder = services.avatar.folder
    track = {"fps": 16, "frames": [[360, 250, 40, 0]] * 4}
    (folder / "mouths.json").write_text(json.dumps({"head": [661, 615, 134], "clips": {
        "work2": {**track, "taps": [{"frame": 3, "x": 300, "y": 520}, {"frame": 1, "x": 420.5, "y": 510}]},
        "idle": {**track, "taps": [{"frame": 1, "x": 1, "y": 1}]}}}))
    clips = call(server, "GET", "/api/avatar/mouths")[1]["mouths"]["clips"]
    # Taps are kept in frame order, and only on working clips.
    assert [tap["frame"] for tap in clips["work2"]["taps"]] == [1, 3] and "taps" not in clips["idle"]
    # A tap past the clip's end, or that isn't numbers, makes the whole file unused.
    for bad in ({"frame": 4, "x": 1, "y": 1}, {"frame": 0, "x": "<b>", "y": 1}, {"frame": 0, "x": 1}):
        (folder / "mouths.json").write_text(json.dumps({"head": [661, 615, 134], "clips": {"work": {**track, "taps": [bad]}}}))
        assert call(server, "GET", "/api/avatar/mouths")[1]["mouths"] is None
    script = request(server, "GET", "/sam.js", token=False)[1].decode()
    assert "pickWork()" in script and "clipTaps(box, ratio)" in script
    # The move with two raised fists stays out of the rotation.
    assert 'const WORK = ["work", "work2", "work4"];' in script
    # Clips finishing their load start again from rest, even if one is already playing.
    loaded = script[script.index("async function setClips"):script.index("const WORK = [")]
    assert loaded.count("stillFigure();") == 2 and loaded.index("await loadMouths()") > loaded.rindex("stillFigure();")
    # Digits behind her are cut out by her outline before the front ones are drawn.
    assert script.index('"destination-out"') < script.index("front.forEach(put)")
    # A clip being replaced stays solid under the new one, so she doesn't dim at the change.
    style = request(server, "GET", "/style.css", token=False)[1].decode()
    assert 'classList.replace("on", "under")' in script and ".sam-figure video.under { opacity: 1;" in style


def test_mouth_tracks_take_nose_height_and_colour_gain(app):  # noqa: F811
    server, services, *_ = app
    folder = services.avatar.folder
    folder.mkdir(parents=True, exist_ok=True)
    frames = [[360, 250, 40, 0, 0.31], [360, 251, 40, 1, 0.22]]
    (folder / "mouths.json").write_text(json.dumps({"head": [661, 615, 134], "clips": {
        "sit": {"fps": 16, "frames": frames, "gain": [1.21, 1.09, 1.11]}}}))
    sit = call(server, "GET", "/api/avatar/mouths")[1]["mouths"]["clips"]["sit"]
    assert sit["frames"][1][4] == 0.22 and sit["gain"] == [1.21, 1.09, 1.11]
    # A nose height or gain out of range makes the whole file unused.
    for bad in ({"frames": [[360, 250, 40, 0, -1]]}, {"frames": [[360, 250, 40, 0]], "gain": [9, 1, 1]},
                {"frames": [[360, 250, 40, 0]], "gain": [1, 1]}):
        (folder / "mouths.json").write_text(json.dumps({"head": [661, 615, 134], "clips": {"sit": {"fps": 16, **bad}}}))
        assert call(server, "GET", "/api/avatar/mouths")[1]["mouths"] is None
    script = request(server, "GET", "/sam.js", token=False)[1].decode()
    assert "reachUp(nose)" in script and "NOSE_GAP = 0.02" in script
