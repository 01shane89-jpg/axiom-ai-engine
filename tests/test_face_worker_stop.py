"""Stopping a long reply must not leave her face frozen (face_worker.stop_talking)."""
import queue
import threading
import time

from axiom_ai_engine.face_worker import STAGE_QUEUES, stop_talking


class FakeSdk:
    """Two stages joined by a full queue of 100, like the runtime in a long reply."""

    def __init__(self):
        for name in STAGE_QUEUES:
            setattr(self, name, queue.Queue(maxsize=100))
        self.stop = threading.Event()
        full = self.decode_f3d_queue
        for i in range(100):
            full.put(i)

        def filler():  # waits in put() on the full queue, as warp_f3d does
            while not self.stop.is_set():
                full.put("frame")

        def drainer():  # quits on stop without emptying, as decode_f3d does
            self.stop.wait()

        self.thread_list = [threading.Thread(target=filler, daemon=True), threading.Thread(target=drainer, daemon=True)]
        for thread in self.thread_list:
            thread.start()


class FakeSam:
    def __init__(self, sdk=None):
        self.sdk = sdk
        self.cancelled = 0

    def cancel(self):
        self.cancelled += 1
        if isinstance(self.sdk, FakeSdk):
            self.sdk.stop.set()

    def close(self):
        for thread in self.sdk.thread_list:
            thread.join(timeout=5)
        return not any(thread.is_alive() for thread in self.sdk.thread_list)


def test_stop_releases_a_stage_blocked_on_a_full_queue():
    sam = FakeSam(FakeSdk())
    time.sleep(0.05)  # the filler is now blocked in put()
    stop_talking(sam)
    assert sam.cancelled == 1
    assert sam.close(), "a stage stayed blocked: her face would freeze"
    for _ in range(100):  # the helper ends once the stages have
        if not any(t.name == "stop-talking" and t.is_alive() for t in threading.enumerate()):
            break
        time.sleep(0.02)
    assert not any(t.name == "stop-talking" and t.is_alive() for t in threading.enumerate())


def test_older_runtimes_are_only_cancelled():
    for sdk in (None, object()):
        sam = FakeSam()
        sam.sdk = sdk
        stop_talking(sam)
        assert sam.cancelled == 1
