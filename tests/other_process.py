"""One reusable second process for lock and special-file tests.

Starting an interpreter that imports kptncook costs far more than what these
tests do in it, and it is the part that gets slow on a busy machine. The
process is therefore started once, and its start is never part of a limit.

A job is a module-level function ``job(peer, *args)``. It talks to the test
through ``peer.send`` and ``peer.recv``, so tests wait for events instead of
fixed pauses. Jobs share the process: undo every patch a job makes.
"""

from __future__ import annotations

import multiprocessing
import os
import traceback
from typing import Any

from kptncook import filelock
from kptncook.config import clear_settings_cache

# Emergency exit for jobs that never return, such as a blocked FIFO open. No
# passing test waits for it, and no test measures time with it.
HANG_LIMIT_SECONDS = 30


def report_waiting(peer, patch) -> None:
    """Send ``"blocked"`` once this process has found a lock taken twice.

    The second refusal shows that it went back to waiting. A process that goes
    on without the lock reports its next step instead.
    """
    original = filelock.lock
    refusals = 0

    def lock(file):
        nonlocal refusals
        try:
            original(file)
        except filelock.AlreadyLocked:
            refusals += 1
            if refusals == 2:
                peer.send("blocked")
            raise

    patch.setattr(filelock, "lock", lock)


class FakeClock:
    """Stands in for the ``time`` module; only sleeping moves it.

    A wait without an end fails after a simulated minute instead of spinning.
    """

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        assert self.now < 60, "the wait has no end"


class _Peer:
    def __init__(self, connection) -> None:
        self._connection = connection

    def send(self, message: Any) -> None:
        self._connection.send(("message", message))

    def recv(self) -> Any:
        return self._connection.recv()


def _serve(connection) -> None:
    connection.send(("ready", None))
    while True:
        try:
            job, args, environ = connection.recv()
        except EOFError:
            return
        # A fresh process would inherit the environment of the running test.
        os.environ.clear()
        os.environ.update(environ)
        clear_settings_cache()
        try:
            result = job(_Peer(connection), *args)
        except BaseException:
            connection.send(("error", traceback.format_exc()))
        else:
            connection.send(("result", result))


class OtherProcess:
    def __init__(self) -> None:
        self._process: Any = None
        self._connection: Any = None
        self._busy = False

    def start(self, job, *args) -> None:
        assert not self._busy, "the previous job is still running"
        if self._process is None:
            context = multiprocessing.get_context("spawn")
            self._connection, child = context.Pipe()
            self._process = context.Process(target=_serve, args=(child,), daemon=True)
            self._process.start()
            child.close()
            assert self._connection.recv() == ("ready", None)
        self._busy = True
        self._connection.send((job, args, dict(os.environ)))

    def message(self) -> Any:
        """Return the next message of the running job."""
        return self._receive("message")

    def send(self, message: Any) -> None:
        self._connection.send(message)

    def result(self) -> Any:
        """Return what the job returned; it must have no unread messages."""
        return self._receive("result")

    def run(self, job, *args) -> Any:
        self.start(job, *args)
        return self.result()

    def _receive(self, expected: str) -> Any:
        if not self._connection.poll(HANG_LIMIT_SECONDS):
            self.stop()
            raise AssertionError("the other process is blocked")
        kind, value = self._connection.recv()
        if kind in ("result", "error"):
            self._busy = False
        assert kind == expected, f"expected a {expected}, got {kind}: {value}"
        return value

    def stop(self) -> None:
        if self._process is not None:
            self._connection.close()
            self._process.kill()
            self._process.join()
        self._process = self._connection = None
        self._busy = False

    def end_test(self) -> None:
        """Never hand a job that a failed test left behind to the next test."""
        if self._busy:
            self.stop()
