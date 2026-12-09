import os

import pytest

from kptncook import filelock


def test_second_open_file_reports_contention_until_release(tmp_path):
    path = tmp_path / "synthetic.lock"
    holder = filelock.Lock(path, timeout=0)
    holder.acquire()
    try:
        with pytest.raises(filelock.AlreadyLocked):
            filelock.Lock(path, timeout=0.1, check_interval=0.02).acquire()
    finally:
        holder.release()
    assert holder.handle is None
    with filelock.Lock(path, timeout=0) as handle:
        assert not handle.closed
    assert handle.closed


def test_non_contention_errors_are_not_reported_as_busy():
    with pytest.raises(filelock.LockException) as excinfo:
        filelock.lock(10**6)  # not an open descriptor: EBADF
    assert not isinstance(excinfo.value, filelock.AlreadyLocked)


def test_lock_released_after_the_wait_budget_is_not_taken(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.lock"
    holder = filelock.Lock(path, timeout=0)
    holder.acquire()
    clock = [0.0]

    def sleep(seconds):
        clock[0] += seconds + 1.0  # overshoot the deadline while sleeping
        holder.release()

    monkeypatch.setattr(filelock.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(filelock.time, "sleep", sleep)
    waiter = filelock.Lock(path, timeout=0.5, check_interval=0.1)
    with pytest.raises(filelock.AlreadyLocked):
        waiter.acquire()
    assert waiter.handle is None
    monkeypatch.undo()
    with filelock.Lock(path, timeout=0):
        pass


def test_release_closes_handle_when_unlock_fails(tmp_path, monkeypatch):
    lock = filelock.Lock(tmp_path / "synthetic.lock", timeout=0)
    handle = lock.acquire()

    def fail(fd):
        raise OSError("synthetic unlock failure")

    monkeypatch.setattr(filelock, "_unlock", fail)
    with pytest.raises(filelock.LockException) as excinfo:
        lock.release()
    assert isinstance(excinfo.value.__cause__, OSError)
    assert handle.closed
    assert lock.handle is None


def test_context_exit_logs_release_failure_and_keeps_completed_work(
    tmp_path, monkeypatch, caplog
):
    def fail(fd):
        raise OSError("synthetic unlock failure")

    with caplog.at_level("WARNING", logger="kptncook.filelock"):
        with filelock.Lock(tmp_path / "synthetic.lock", timeout=0) as handle:
            monkeypatch.setattr(filelock, "_unlock", fail)
    assert handle.closed
    assert "synthetic unlock failure" in caplog.text


def test_context_exit_keeps_in_flight_error_on_release_failure(tmp_path, monkeypatch):
    def fail(fd):
        raise OSError("synthetic unlock failure")

    with pytest.raises(RuntimeError, match="synthetic work failure"):
        with filelock.Lock(tmp_path / "synthetic.lock", timeout=0):
            monkeypatch.setattr(filelock, "_unlock", fail)
            raise RuntimeError("synthetic work failure")


def test_acquire_keeps_contention_when_close_fails(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.lock"
    holder = filelock.Lock(path, timeout=0)
    holder.acquire()
    try:
        closed = []

        def failing_opener(name, flags):
            fd = os.open(name, flags, 0o600)
            closed.append(fd)
            return fd

        waiter = filelock.Lock(path, timeout=0, opener=failing_opener)
        real_open = open

        class ClosingFails:
            def __init__(self, handle):
                self._handle = handle

            def fileno(self):
                return self._handle.fileno()

            def close(self):
                self._handle.close()
                raise OSError("synthetic close failure")

        monkeypatch.setattr(
            "builtins.open", lambda *a, **k: ClosingFails(real_open(*a, **k))
        )
        with pytest.raises(filelock.AlreadyLocked):
            waiter.acquire()
        assert waiter.handle is None
    finally:
        monkeypatch.undo()
        holder.release()


def test_lock_won_after_the_deadline_is_dropped(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.lock"
    holder = filelock.Lock(path, timeout=0)
    holder.acquire()
    clock = [0.0]
    original = filelock.lock
    calls = []

    def sleep(seconds):
        clock[0] += seconds
        holder.release()

    def late_lock(handle):
        calls.append(handle)
        if len(calls) == 2:
            clock[0] += 1.0  # paused past the deadline before the retry
        return original(handle)

    monkeypatch.setattr(filelock.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(filelock.time, "sleep", sleep)
    monkeypatch.setattr(filelock, "lock", late_lock)
    waiter = filelock.Lock(path, timeout=0.5, check_interval=0.1)
    with pytest.raises(filelock.AlreadyLocked):
        waiter.acquire()
    assert len(calls) == 2
    assert calls[0].closed
    assert waiter.handle is None
    monkeypatch.undo()
    with filelock.Lock(path, timeout=0):
        pass


def test_interrupted_unlock_still_closes_the_handle(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.lock"
    lock = filelock.Lock(path, timeout=0)
    handle = lock.acquire()

    def interrupt(fd):
        raise KeyboardInterrupt

    monkeypatch.setattr(filelock, "_unlock", interrupt)
    with pytest.raises(KeyboardInterrupt):
        lock.release()
    assert handle.closed
    monkeypatch.undo()
    with filelock.Lock(path, timeout=0):
        pass


def test_unlock_errors_are_lock_exceptions():
    with pytest.raises(filelock.LockException) as excinfo:
        filelock.unlock(10**6)  # not an open descriptor: EBADF
    assert isinstance(excinfo.value.__cause__, OSError)
