"""
Environment configuration helpers for kptncook.
"""

from __future__ import annotations

import os
import stat
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from io import StringIO
from pathlib import Path

from dotenv import dotenv_values, set_key

from . import filelock
from .durability import fsync_directory

DEFAULT_API_KEY = "6q7QNKy-oIgk-IMuWisJ-jfN7s6"
ENV_FILE_MODE = 0o600
MAX_ENV_BYTES = 64 * 1024
ENV_READ_ERROR = (
    "Could not read configuration; expected a regular UTF-8 file of at most 64 KiB"
)
ENV_LOCK_TIMEOUT_SECONDS = 30.0
ENV_BUSY_MESSAGE = "Configuration is busy; retry after the current writer finishes"


class ConfigurationBusyError(OSError):
    """Another writer holds the configuration lock (message is value-free)."""


class ConfigurationKeyChangedError(OSError):
    """Setup cannot publish a token after a change to its authentication key."""

    def __init__(self) -> None:
        super().__init__("KptnCook API key changed or is missing. Rerun setup.")


class ConfigurationPublishedError(OSError):
    """Complete credentials are visible, but their crash durability is uncertain."""

    def __init__(self) -> None:
        super().__init__(
            "Configuration was published; durability is uncertain. "
            "Keep the visible file, check storage health and verify configuration "
            "before retrying."
        )


def _default_env_dir() -> Path:
    """Resolve the directory that holds the ``.env`` file.

    Honors ``KPTNCOOK_HOME`` so the config file lands in the same directory as
    the rest of kptncook's data (matching ``Settings.root``). This keeps the
    scaffolded ``.env`` and the file the app reads in sync, e.g. inside the
    Docker image where ``KPTNCOOK_HOME=/data`` is the mounted volume.
    """
    home = os.environ.get("KPTNCOOK_HOME")
    if home:
        return Path(os.path.expandvars(home)).expanduser()
    return Path.home() / ".kptncook"


ENV_PATH = _default_env_dir() / ".env"
ENV_TEMPLATE = f"""# kptncook configuration
#
# Required
KPTNCOOK_API_KEY={DEFAULT_API_KEY}
#
# Optional: access token for favorites
KPTNCOOK_ACCESS_TOKEN=
#
# Optional: Mealie sync
# MEALIE_URL=https://mealie.example.com/api
# MEALIE_API_TOKEN=
# MEALIE_USERNAME=
# MEALIE_PASSWORD=
#
# Optional: API defaults
# KPTNCOOK_LANG=de
# KPTNCOOK_STORE=de
# KPTNCOOK_PREFERENCES=rt:diet_vegetarian,
#
# Optional: password manager integration
# KPTNCOOK_USERNAME_COMMAND="op read op://Personal/KptnCook/username"
# KPTNCOOK_PASSWORD_COMMAND="op read op://Personal/KptnCook/password"
#
# Optional: ingredient grouping
# KPTNCOOK_GROUP_INGREDIENTS_BY_TYP=true
# KPTNCOOK_INGREDIENT_GROUP_LABELS="regular:You need,basic:Pantry"
"""


def _tighten_env_permissions(env_path: Path) -> None:
    """Best-effort hardening for secret-bearing env files.

    Skip the chmod when the mode is already owner-only: a same-mode chmod still
    bumps the inode's ctime, which runtime readers treat as an in-place edit.
    """
    try:
        if stat.S_IMODE(env_path.stat().st_mode) != ENV_FILE_MODE:
            env_path.chmod(ENV_FILE_MODE)
    except OSError:
        pass


def _atomic_write_env(
    env_path: Path, content: str, *, assignments: Mapping[str, str] | None = None
) -> str:
    """Replace ``env_path`` with ``content`` without a window of exposure or loss.

    The content goes to a temporary file in the same directory that is created
    owner-only (``mkstemp`` uses ``O_CREAT | O_EXCL`` and mode 0600), is fsynced
    and then moved over the target with ``os.replace``. Readers see either the
    old file or the complete new one, never an empty or partial file, and the
    secrets are never readable by other users. If ``env_path`` is a symlink the
    file it points to is replaced, so the link itself is kept.
    Return the published content from staging, without reopening the target.
    """
    target = Path(os.path.realpath(env_path)) if env_path.is_symlink() else env_path
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=target.parent, prefix=f".{target.name}.", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            if handle.write(content) != len(content):
                raise OSError("Incomplete configuration staging write")
        for key, value in (assignments or {}).items():
            # set_key escapes single quotes; also escape backslashes because
            # python-dotenv decodes doubled backslashes in single-quoted values.
            set_key(tmp_path, key, value.replace("\\", "\\\\"), quote_mode="always")
        with tmp_path.open("r+", encoding="utf-8") as handle:
            if os.fstat(handle.fileno()).st_size > MAX_ENV_BYTES:
                raise OSError(
                    "Could not write configuration; expected a file of at most 64 KiB"
                )
            if assignments:
                content = handle.read()
            if hasattr(os, "fchmod"):
                os.fchmod(handle.fileno(), ENV_FILE_MODE)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise
    try:
        fsync_directory(target.parent)
    except OSError:
        # Replacement has happened: do not roll back or remove visible secrets.
        raise ConfigurationPublishedError() from None
    return content


@contextmanager
def _locked_env_path(env_path: Path) -> Iterator[Path]:
    """Serialize cooperating writers on a stable sibling of the resolved target.

    Never remove the lock file: waiting writers must all lock the same inode,
    even though atomic publication replaces the env file's inode.
    """
    target = env_path.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target.with_name(f".{target.name}.lock")
    opened: os.stat_result | None = None

    def open_lock(path: str, flags: int) -> int:
        nonlocal opened
        if lock_path.is_symlink():
            raise OSError("Unsafe configuration lock file")
        fd = os.open(
            path,
            flags | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0),
            ENV_FILE_MODE,
        )
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
                raise OSError("Unsafe configuration lock file")
            return fd
        except BaseException:
            os.close(fd)
            raise

    lock = filelock.Lock(
        lock_path,
        timeout=ENV_LOCK_TIMEOUT_SECONDS,
        check_interval=0.05,
        opener=open_lock,
    )
    try:
        handle = lock.acquire()
    except filelock.AlreadyLocked:
        raise ConfigurationBusyError(ENV_BUSY_MESSAGE) from None
    except filelock.LockException:
        raise OSError("Could not lock configuration file") from None
    try:
        assert opened is not None
        named = lock_path.lstat()
        current = os.fstat(handle.fileno())
        if (
            not stat.S_ISREG(named.st_mode)
            or named.st_nlink != 1
            or current.st_nlink != 1
            or (opened.st_dev, opened.st_ino) != (named.st_dev, named.st_ino)
        ):
            raise OSError("Configuration lock file changed")
        yield target
    finally:
        lock.release_and_log()


def scaffold_env_file(
    env_path: Path = ENV_PATH, *, report_busy: bool = False, api_key: str | None = None
) -> bool:
    """Create the starter file; always report uncertain publication.

    ``api_key`` replaces the template's default key in a newly created file.
    ``report_busy`` also re-raises lock contention. Other pre-publication I/O
    failures return False, preserving the existing scaffold contract.
    """
    try:
        with _locked_env_path(env_path) as target:
            if _read_env_content(target):
                return False
            _atomic_write_env(
                target,
                ENV_TEMPLATE,
                assignments={"KPTNCOOK_API_KEY": api_key} if api_key else None,
            )
            _tighten_env_permissions(target)
    except ConfigurationPublishedError:
        raise
    except ConfigurationBusyError:
        if report_busy:
            raise
        return False
    except OSError:
        return False
    return True


def read_env_values(env_path: Path) -> dict[str, str]:
    return _parse_env_values(_read_env_content(env_path))


def read_dotenv(env_path: Path) -> dict[str, str | None]:
    """Load a runtime dotenv with universal newlines and bare keys preserved."""
    return dotenv_values(stream=StringIO(_read_env_content(env_path), newline=None))


def _parse_env_values(content: str) -> dict[str, str]:
    return {
        key: value
        for key, value in dotenv_values(stream=StringIO(content)).items()
        if value is not None
    }


def _read_env_content(env_path: Path) -> str:
    """Read a complete snapshot from one regular, bounded descriptor."""
    try:
        target = env_path.resolve()
        try:
            fd = os.open(
                target,
                os.O_RDONLY
                | getattr(os, "O_NONBLOCK", 0)
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_BINARY", 0),
            )
        except FileNotFoundError:
            return ""
        with os.fdopen(fd, "rb") as handle:
            opened = os.fstat(handle.fileno())
            if not stat.S_ISREG(opened.st_mode) or opened.st_size > MAX_ENV_BYTES:
                raise OSError
            content = handle.read(MAX_ENV_BYTES + 1)
            current = os.fstat(handle.fileno())
            if (
                len(content) != opened.st_size
                or current.st_size != opened.st_size
                or current.st_mtime_ns != opened.st_mtime_ns
                or current.st_mode != opened.st_mode
            ):
                raise OSError
            # Atomic replacement can drop a link and update ctime on the
            # opened inode while leaving its content intact.
            if (
                current.st_ctime_ns != opened.st_ctime_ns
                and current.st_nlink >= opened.st_nlink
            ):
                raise OSError
        return content.decode("utf-8")
    except (OSError, UnicodeError, RuntimeError):
        raise OSError(ENV_READ_ERROR) from None


def initialize_env_value(env_path: Path, key: str, value: str) -> bool:
    """Set a missing or blank value under the writer lock and report if stored."""
    with _locked_env_path(env_path) as target:
        content = _read_env_content(target)
        if _parse_env_values(content).get(key, "").strip():
            return False
        _atomic_write_env(target, content, assignments={key: value})
        _tighten_env_permissions(target)
        return True


def upsert_env_value(
    env_path: Path, key: str, value: str, *, expected_api_key: str | None = None
) -> None:
    """Set ``key`` in the env file, keeping every other line.

    Only a missing file counts as empty. Any other read error is raised so an
    unreadable file is never replaced by one that holds just ``key``.
    If supplied, ``expected_api_key`` must match the parsed key under the lock.
    """
    with _locked_env_path(env_path) as target:
        content = _read_env_content(target)
        if expected_api_key is not None:
            current_key = _parse_env_values(content).get("KPTNCOOK_API_KEY", "").strip()
            if current_key != expected_api_key:
                raise ConfigurationKeyChangedError()
        _atomic_write_env(target, content, assignments={key: value})
        _tighten_env_permissions(target)


def upsert_env_values(env_path: Path, assignments: Mapping[str, str]) -> dict[str, str]:
    """Publish all assignments together and return the resulting parsed values."""
    if not assignments:
        return read_env_values(env_path)
    with _locked_env_path(env_path) as target:
        content = _read_env_content(target)
        committed = _atomic_write_env(target, content, assignments=assignments)
        _tighten_env_permissions(target)
    return _parse_env_values(committed)
