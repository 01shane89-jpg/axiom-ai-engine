"""The top bar's readings: a missing number says why and is never shown as zero."""

from __future__ import annotations

import json

import pytest

from axiom_ai_engine import server as server_module
from axiom_ai_engine.gpustat import computer_name
from test_server import app, request  # noqa: F401  (fixture)

CARD = {"name": "Card", "load_percent": 0, "memory_used_mb": 1, "memory_total_mb": 8000, "temperature_c": 50}


@pytest.fixture
def cards(monkeypatch):
    asked = {"here": 0, "there": 0}
    there = {"gpus": [CARD]}

    def local():
        asked["here"] += 1
        return {"gpus": [CARD]}

    def remote(url, key, timeout=3.0):
        asked["there"] += 1
        return there

    monkeypatch.setattr(server_module, "local_gpus", local)
    monkeypatch.setattr(server_module, "remote_gpus", remote)
    return asked, there


def _with_other(services, state):
    plain = services.settings.load()
    services.settings.load = lambda: {**plain, "remote_model_url": "http://192.168.50.2:8080"}
    services.remote.state, services.remote.error = state, "" if state == "up" else "It isn't reachable."


def test_one_computer_shows_one_meter_and_is_not_asked_twice(app, cards):  # noqa: F811
    server, services, *_ = app
    machines = json.loads(request(server, "GET", "/api/meters")[1])["machines"]
    assert [m["name"] for m in machines] == [computer_name()] and machines[0]["gpu"]["load_percent"] == 0
    request(server, "GET", "/api/meters")
    assert cards[0] == {"here": 1, "there": 0}


def test_the_other_computer_is_read_only_while_it_is_connected(app, cards):  # noqa: F811
    server, services, *_ = app
    _with_other(services, "down")
    other = services._read_meters()["machines"][1]
    assert other["state"] == "down" and other["gpu"] is None and "reachable" in other["note"] and cards[0]["there"] == 0
    services.remote.state = "up"
    assert services._read_meters()["machines"][1]["gpu"] == CARD


def test_no_reading_is_not_zero(app, cards):  # noqa: F811
    server, services, *_ = app
    _with_other(services, "up")
    cards[1].update(gpus=[], note="Its report isn't running.")
    other = services._read_meters()["machines"][1]
    assert other["gpu"] is None and other["note"] == "Its report isn't running."
    assert "GPU: no reading" in request(server, "GET", "/app.js")[1].decode()


def test_locked_shows_nothing(app, cards):  # noqa: F811
    server, services, *_ = app
    services.guard.locked = lambda: True
    assert request(server, "GET", "/api/meters")[0] == 423
