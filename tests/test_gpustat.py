"""Read-only graphics check: here and on the other computer, key required, nothing changes."""
import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from axiom_ai_engine import gpustat
from axiom_ai_engine.gpustat import GpuReportServer, local_gpus, parse, remote_gpus, report_url

SMI = "NVIDIA GeForce RTX 5060 Laptop GPU, 37, 2318, 8151, 61\n"


def test_parse_reads_four_numbers():
    assert parse(SMI) == [{"name": "NVIDIA GeForce RTX 5060 Laptop GPU", "load_percent": 37, "memory_used_mb": 2318, "memory_total_mb": 8151, "temperature_c": 61}]
    assert parse("Card, [N/A], 10, 20, [N/A]")[0]["temperature_c"] is None


def test_local_uses_only_a_query(monkeypatch):
    seen = []
    report = local_gpus(run=lambda command: seen.append(command) or SMI)
    assert report["gpus"][0]["memory_used_mb"] == 2318
    assert seen[0][1].startswith("--query-gpu=") and len(seen[0]) == 3  # a query, nothing that sets anything


def test_report_url_only_for_private_addresses():
    assert report_url("http://192.168.1.50:8080", 8090) == "http://192.168.1.50:8090/gpu"
    assert report_url("http://192.168.1.50:8080", 0) == ""
    assert report_url("http://example.com:8080", 8090) == ""
    assert report_url("", 8090) == ""


def test_report_server_refuses_a_public_address():
    with pytest.raises(ValueError):
        GpuReportServer("8.8.8.8", 0, lambda: "k")


def _get(url, key=None, method="GET"):
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        with urlopen(Request(url, headers=headers, method=method), timeout=3) as response:
            return response.status, json.loads(response.read())
    except HTTPError as error:
        return error.code, None


def test_report_needs_the_key_and_is_read_only(monkeypatch):
    monkeypatch.setattr(gpustat, "private_host", lambda host: True)
    srv = GpuReportServer("127.0.0.1", 0, lambda: "secret-key", read=lambda: {"gpus": parse(SMI)})
    srv.start()
    try:
        base = f"http://127.0.0.1:{srv.port}"
        assert _get(base + "/gpu")[0] == 401
        assert _get(base + "/gpu", "wrong")[0] == 401
        status, body = _get(base + "/gpu", "secret-key")
        assert status == 200 and body["gpus"][0]["temperature_c"] == 61
        assert _get(base + "/anything", "secret-key")[0] == 404
        assert _get(base + "/gpu", "secret-key", method="POST")[0] == 405
        # Sam's side keeps only the name and four numbers.
        report = remote_gpus(base + "/gpu", "secret-key")
        assert report["gpus"][0] == parse(SMI)[0]
        assert "refused the model key" in remote_gpus(base + "/gpu", "wrong")["note"]
    finally:
        srv.stop()


def test_remote_away_is_a_plain_note():
    assert "isn't reachable" in remote_gpus("http://192.168.1.50:9/gpu", "k", timeout=0.2)["note"]
    assert "No other computer" in remote_gpus("", "k")["note"]


def test_sam_has_the_tool_and_it_reports_both_sides(tmp_path, monkeypatch):
    from axiom_ai_engine import server as server_module
    from axiom_ai_engine.server import Services
    monkeypatch.setattr(server_module, "local_gpus", lambda: {"gpus": parse(SMI)})
    services = Services(tmp_path)
    try:
        report = services.gpu_report()
        assert report["this_computer"]["gpus"][0]["load_percent"] == 37
        assert "No other computer" in report["other_computer"]["note"]
        assert report["chat_model_on"] == "this computer"
        team = services.make_team(client=None, settings=services.settings.load(), remember=None)
        assert "gpu_status" in [tool["function"]["name"] for tool in team.tools("lead")]
        assert "gpu_status" not in [tool["function"]["name"] for tool in team.tools("coder")]
    finally:
        services.remote.stop()


def test_serve_waits_for_its_address(monkeypatch, tmp_path):
    """Cable out at sign-in: the address isn't there yet, so it retries instead of quitting."""
    key = tmp_path / "model_key"
    key.write_text("k", encoding="utf-8")
    tries = []

    class Fake:
        port = 8090

        def __init__(self, host, port, key):
            tries.append(host)
            if len(tries) < 3:
                raise OSError("address not available")

        def serve_forever(self):
            raise KeyboardInterrupt

    monkeypatch.setattr(gpustat, "GpuReportServer", Fake)
    monkeypatch.setattr(gpustat.time, "sleep", lambda seconds: None)
    assert gpustat.main(["serve", "--host", "192.168.1.50", "--key-file", str(key)]) == 0
    assert len(tries) == 3
