"""Directory sync with a narrow portability fallback, never hiding disk faults."""

from contextlib import suppress
import errno
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

_UNSUPPORTED = {errno.EINVAL, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP}


def fsync_directory(directory: Path | int, *, skip_unreadable: bool = False) -> None:
    """Sync directory entries where supported; propagate genuine I/O failures.

    An open descriptor is synced directly and remains owned by the caller.
    ``skip_unreadable`` tolerates permission errors when opening the directory,
    and on Windows also ENOENT when opening a drive or UNC root, which Windows
    can report for an existing root. Use it only for pre-existing ancestors
    (for example a mode 0711 home directory or a resolved drive root) whose
    links this tool did not create; sync errors still raise.
    """
    if isinstance(directory, int):
        _sync_directory_descriptor(directory)
        return
    try:
        fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError as exc:
        if exc.errno in _UNSUPPORTED or (os.name == "nt" and exc.errno == errno.EACCES):
            return
        # Windows can report ENOENT when opening an existing drive root.
        if (
            os.name == "nt"
            and skip_unreadable
            and exc.errno == errno.ENOENT
            and directory == directory.parent
        ):
            return
        if skip_unreadable and exc.errno in {errno.EACCES, errno.EPERM}:
            return
        raise
    try:
        _sync_directory_descriptor(fd)
    finally:
        close_directory_descriptor(fd)


def _sync_directory_descriptor(fd: int) -> None:
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in _UNSUPPORTED:
            raise


def close_directory_descriptor(fd: int) -> None:
    try:
        os.close(fd)
    except OSError:
        with suppress(Exception):
            logger.warning("Could not close directory sync descriptor.")
