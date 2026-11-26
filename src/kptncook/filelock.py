"""Exclusive, non-blocking advisory file locks from the standard library.

POSIX uses ``fcntl.flock`` on the whole file. Windows uses ``msvcrt.locking``
on the first byte of the lock file. Both locks belong to the open file and are
released when it is closed.
"""

from __future__ import annotations

import errno
import os
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from types import TracebackType
from typing import IO, Protocol

if sys.platform == "win32":
    import msvcrt

    _BUSY = {errno.EACCES, errno.EDEADLOCK}

    def _lock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    _BUSY = {errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES}

    def _lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


class LockException(Exception):
    """Locking failed for a reason other than contention."""


class AlreadyLocked(LockException):
    """Another open file holds the lock."""


class _HasFileno(Protocol):
    def fileno(self) -> int: ...


def lock(file: _HasFileno | int) -> None:
    """Take the exclusive lock once, without waiting."""
    fd = file if isinstance(file, int) else file.fileno()
    try:
        _lock(fd)
    except OSError as exc:
        if exc.errno in _BUSY:
            raise AlreadyLocked() from exc
        raise LockException() from exc


def unlock(file: _HasFileno | int) -> None:
    """Drop the lock; an OS error is raised as ``LockException``."""
    try:
        _unlock(file if isinstance(file, int) else file.fileno())
    except OSError as exc:
        raise LockException() from exc


class Lock:
    """Open ``path`` for appending and lock it, retrying until ``timeout``.

    Opening errors propagate unchanged. Contention past the deadline raises
    ``AlreadyLocked``; ``timeout=0`` tries exactly once.
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        timeout: float,
        check_interval: float = 0.05,
        opener: Callable[[str, int], int] | None = None,
    ) -> None:
        self.path = path
        self.timeout = timeout
        self.check_interval = check_interval
        self.opener = opener
        self.handle: IO[str] | None = None

    def acquire(self) -> IO[str]:
        handle = open(self.path, "a", encoding="utf-8", opener=self.opener)
        try:
            deadline = time.monotonic() + self.timeout
            retried = False
            while True:
                try:
                    lock(handle)
                except AlreadyLocked:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise
                    time.sleep(min(self.check_interval, remaining))
                    if time.monotonic() >= deadline:
                        raise  # never take a lock released after the budget
                    retried = True
                    continue
                if retried and time.monotonic() > deadline:
                    # Never keep a lock won after the budget; closing drops it.
                    raise AlreadyLocked()
                break
        except BaseException:
            handle.close()
            raise
        self.handle = handle
        return handle

    def release(self) -> None:
        """Close the handle, which drops the lock even if the explicit unlock
        fails; callers' completed work and in-flight errors are never replaced."""
        handle, self.handle = self.handle, None
        if handle is not None:
            try:
                with suppress(LockException):
                    unlock(handle)
            finally:
                with suppress(OSError):
                    handle.close()

    def __enter__(self) -> IO[str]:
        return self.acquire()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()
