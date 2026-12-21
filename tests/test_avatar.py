"""The avatar script is served like the other page files and loads before the app."""
from __future__ import annotations

from test_server import app, request  # noqa: F401  (fixture)


def test_avatar_script_is_served(app):  # noqa: F811
    server, *_ = app
    status, data, headers = request(server, "GET", "/avatar.js", token=False)
    assert status == 200 and b"const AxiomAvatar" in data
    assert headers["Content-Type"].startswith("text/javascript")
    assert "script-src 'self'" in headers["Content-Security-Policy"]
    page = request(server, "GET", "/", token=False)[1]
    assert b'id="avatar-canvas"' in page
    assert page.index(b"/avatar.js") < page.index(b"/app.js")


def test_avatar_never_reroutes_sound_before_audio_runs(app):  # noqa: F811
    # Rerouting an <audio> into a suspended AudioContext would silence the answer.
    server, *_ = app
    data = request(server, "GET", "/avatar.js", token=False)[1].decode()
    reroute = data.index("createMediaElementSource")
    guard = data.rindex('state !== "running"', 0, reroute)
    assert guard < reroute
