"""Special lock names must never block before the lock deadline."""

import os
import stat
from pathlib import Path

import pytest

from kptncook.services import mealie_sync, workflows


def try_lock(peer, directory):
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(mealie_sync, "SYNC_LOCK_DIR", Path(directory))
        patch.setattr(mealie_sync, "SYNC_LOCK_TIMEOUT_SECONDS", 0.1)
        try:
            with mealie_sync._mealie_sync_lock():
                return "entered"
        except workflows.UserFacingError:
            return "refused"


@pytest.mark.parametrize("kind", ["fifo", "symlink", "hardlink", "public"])
def test_unsafe_lock_name_refused_promptly(tmp_path, monkeypatch, other_process, kind):
    if os.name == "nt" and kind in ("fifo", "public"):
        pytest.skip("Windows has neither FIFOs nor POSIX permissions")
    directory = tmp_path / "locks"
    monkeypatch.setattr(mealie_sync, "SYNC_LOCK_DIR", directory)
    with mealie_sync._mealie_sync_lock():
        pass
    lock = next(directory.iterdir())
    lock.unlink()
    other = tmp_path / "unrelated"
    other.write_bytes(b"Keep this synthetic content")
    other.chmod(0o600)
    if kind == "fifo":
        os.mkfifo(lock, 0o600)
    elif kind == "symlink":
        lock.symlink_to(other)
    elif kind == "hardlink":
        os.link(other, lock)
    else:
        lock.write_bytes(b"")
        lock.chmod(0o644)
    # Opening a FIFO must not block, so the attempt runs where it can be killed.
    assert other_process.run(try_lock, str(directory)) == "refused"
    assert other.read_bytes() == b"Keep this synthetic content"


class _ReportedOs:
    """``os`` as seen by the workflow, with a chosen platform and file mode."""

    def __init__(self, name, mode):
        self.name = name
        self._mode = mode

    def __getattr__(self, attribute):
        return getattr(os, attribute)

    def fstat(self, fd):
        info = list(os.fstat(fd))
        info[stat.ST_MODE] = self._mode
        return os.stat_result(info)


@pytest.mark.parametrize(
    ("platform", "mode", "admitted"),
    [
        # Windows has no POSIX permissions: every writable file reports 0666.
        ("nt", stat.S_IFREG | 0o666, True),
        ("nt", stat.S_IFIFO | 0o666, False),
        ("posix", stat.S_IFREG | 0o666, False),
    ],
)
def test_permission_bits_are_only_checked_on_posix(
    tmp_path, monkeypatch, platform, mode, admitted
):
    monkeypatch.setattr(mealie_sync, "SYNC_LOCK_DIR", tmp_path / "locks")
    monkeypatch.setattr(mealie_sync, "os", _ReportedOs(platform, mode))
    if admitted:
        with mealie_sync._mealie_sync_lock() as warnings:
            assert warnings == []
        assert warnings == []
    else:
        with pytest.raises(workflows.UserFacingError, match="sync lock"):
            with mealie_sync._mealie_sync_lock():
                pytest.fail("An unsafe lock file admitted sync")


def test_replaced_name_refuses_and_closes_open_descriptor(tmp_path, monkeypatch):
    monkeypatch.setattr(mealie_sync, "SYNC_LOCK_DIR", tmp_path / "locks")
    acquire = mealie_sync.filelock.Lock.acquire
    opened = []

    def replace_name(lock):
        handle = acquire(lock)
        opened.append(handle)
        name = Path(handle.name)
        name.rename(name.with_suffix(".old"))
        name.touch(mode=0o600)
        return handle

    monkeypatch.setattr(mealie_sync.filelock.Lock, "acquire", replace_name)
    with pytest.raises(workflows.UserFacingError, match="sync lock"):
        with mealie_sync._mealie_sync_lock():
            pytest.fail("A replaced lock name admitted sync")
    assert opened[0].closed
