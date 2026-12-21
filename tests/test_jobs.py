from __future__ import annotations

import http.client
import json
import threading
import time

import pytest

from axiom_ai_engine.jobs import GpuArbiter, JobError, JobQueue
from axiom_ai_engine.server import AppServer, Services


class FakeChat:
    def __init__(self, loaded: bool = True) -> None:
        self.loaded = loaded
        self.calls: list[str] = []

    def unload(self) -> bool:
        self.calls.append("unload")
        was, self.loaded = self.loaded, False
        return was

    def reload(self) -> None:
        self.calls.append("reload")
        self.loaded = True


def make_queue(home, handlers, chat=None):
    chat = chat or FakeChat()
    return JobQueue(home, GpuArbiter(chat.unload, chat.reload), handlers, autostart=False), chat


def picture(context):
    context.use_gpu()
    for step in range(4):
        context.report(progress=(step + 1) / 4, stage=f"Step {step + 1} of 4")
    return {"file": "outputs/x.png"}


def test_job_runs_with_the_card_and_gives_it_back(home):
    queue, chat = make_queue(home, {"picture": picture})
    job = queue.submit("picture", "A harbour at dawn", {"prompt": "harbour"}, by_ai=True)
    assert queue.get(job.id)["state"] == "queued"
    assert queue.run_next() is True
    done = queue.get(job.id)
    assert done["state"] == "complete" and done["progress"] == 1.0 and done["result"] == {"file": "outputs/x.png"}
    assert done["attempts"] == 1 and done["by_ai"] is True
    assert chat.calls == ["unload", "reload"] and chat.loaded
    assert queue.run_next() is False


def test_chat_is_not_reloaded_if_it_was_not_loaded(home):
    queue, chat = make_queue(home, {"picture": picture}, FakeChat(loaded=False))
    queue.submit("picture", "p", {})
    queue.run_next()
    assert chat.calls == ["unload"]


def test_failures_are_kept_not_swallowed(home):
    def broken(context):
        context.use_gpu()
        raise RuntimeError("model file is damaged")

    queue, chat = make_queue(home, {"broken": broken})
    job = queue.submit("broken", "b", {})
    queue.run_next()
    failed = queue.get(job.id)
    assert failed["state"] == "failed" and "model file is damaged" in failed["error"]
    assert chat.loaded  # the chat model comes back even after a failure


def test_jobs_run_one_at_a_time_in_order(home):
    order = []
    queue, _ = make_queue(home, {"note": lambda context: order.append(context.job.title) or {}})
    for name in ("first", "second", "third"):
        queue.submit("note", name, {})
        time.sleep(0.002)
    while queue.run_next():
        pass
    assert order == ["first", "second", "third"]


def test_cancel_before_and_during(home):
    started = threading.Event()

    def slow(context):
        started.set()
        for _ in range(500):
            context.report(stage="Working")
            time.sleep(0.01)
        return {}

    queue, chat = make_queue(home, {"slow": slow})
    waiting = queue.submit("slow", "waiting", {})
    assert queue.cancel(waiting.id)["state"] == "cancelled"
    running = queue.submit("slow", "running", {})
    worker = threading.Thread(target=queue.run_next)
    worker.start()
    assert started.wait(5)
    queue.cancel(running.id)
    worker.join(5)
    assert queue.get(running.id)["state"] == "cancelled"
    with pytest.raises(KeyError):
        queue.cancel("j000000000000")


def test_jobs_survive_the_app_closing(home):
    queue, _ = make_queue(home, {"picture": picture})
    job = queue.submit("picture", "p", {})
    # Pretend the app closed while the job ran.
    saved = json.loads((home / "jobs.json").read_text())
    saved[0]["state"], saved[0]["attempts"] = "running", 1
    (home / "jobs.json").write_text(json.dumps(saved))
    reopened, _ = make_queue(home, {"picture": picture})
    assert reopened.get(job.id)["state"] == "queued"
    reopened.run_next()
    assert reopened.get(job.id)["state"] == "complete" and reopened.get(job.id)["attempts"] == 2
    # A job that was interrupted twice is reported, not retried forever.
    saved = json.loads((home / "jobs.json").read_text())
    saved[0]["state"], saved[0]["attempts"] = "running", 2
    (home / "jobs.json").write_text(json.dumps(saved))
    again, _ = make_queue(home, {"picture": picture})
    assert again.get(job.id)["state"] == "failed"


def test_damaged_jobs_file_does_not_stop_the_app(home):
    (home / "jobs.json").write_text("{not json")
    queue, _ = make_queue(home, {})
    assert queue.list() == []


def test_unknown_kind_and_busy_card(home):
    queue, _ = make_queue(home, {})
    with pytest.raises(JobError):
        queue.submit("rm -rf", "x", {})
    arbiter = GpuArbiter(lambda: False, lambda: None)
    arbiter.acquire("j1")
    with pytest.raises(JobError):
        arbiter.acquire("j2")
    arbiter.release("j1")
    arbiter.acquire("j2")


def test_background_worker_picks_up_jobs(home):
    chat = FakeChat()
    queue = JobQueue(home, GpuArbiter(chat.unload, chat.reload), {"picture": picture})
    try:
        job = queue.submit("picture", "p", {})
        deadline = time.monotonic() + 5
        while queue.get(job.id)["state"] != "complete" and time.monotonic() < deadline:
            time.sleep(0.02)
        assert queue.get(job.id)["state"] == "complete"
    finally:
        queue.stop()


# ---- through the app -----------------------------------------------------------------


def call(server, method, path, body=None):
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    headers = {"Host": f"127.0.0.1:{server.port}", "X-Axiom-Token": server.token}
    payload = None
    if body is not None:
        payload = json.dumps(body)
        headers["Content-Type"] = "application/json"
    connection.request(method, path, body=payload, headers=headers)
    response = connection.getresponse()
    data = json.loads(response.read() or b"{}")
    connection.close()
    return response.status, data


def test_jobs_api_and_chat_while_the_card_is_busy(home):
    release = threading.Event()
    holding = threading.Event()

    def hold(context):
        context.use_gpu()
        holding.set()
        while not release.is_set():
            context.report(stage="Painting")
            time.sleep(0.01)
        return {}

    services = Services(home, job_handlers={"hold": hold})
    services.engine.mode, services.engine.state = "managed", "ready"  # pretend a chat model is loaded
    reloads = []
    services.engine.resume_after_gpu = lambda: reloads.append(True)  # type: ignore[method-assign]
    services.arbiter._reload_chat = services.engine.resume_after_gpu
    server = AppServer(services)
    server.start()
    try:
        job = services.jobs.submit("hold", "A picture", {})
        assert holding.wait(5)
        assert services.engine.status()["state"] == "paused"
        conversation = call(server, "POST", "/api/conversations", {})[1]
        status, data = call(server, "POST", f"/api/conversations/{conversation['id']}/messages", {"text": "hi"})
        assert status == 409 and "busy with a job" in data["error"]
        status, data = call(server, "GET", "/api/jobs")
        assert status == 200 and data["gpu_busy_with"] == job.id and data["jobs"][0]["state"] == "running"
        status, data = call(server, "POST", f"/api/jobs/{job.id}/cancel")
        assert status == 200
        deadline = time.monotonic() + 5
        while services.jobs.get(job.id)["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.02)
        assert services.jobs.get(job.id)["state"] == "cancelled" and reloads == [True]
        assert call(server, "GET", "/api/jobs/j000000000000")[0] == 404
    finally:
        release.set()
        services.jobs.stop()
        server.stop()
