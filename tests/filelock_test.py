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
