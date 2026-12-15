"""History of recipes exported with ``export-recipes-to-paprika --only-new``.

The history is a small JSON file in the kptncook directory,
``{"version": 1, "recipes": {"<recipe id>": "<UTC export time>"}}``. Only
``--only-new`` runs read and write it; deleting the file starts over.

One run holds a writer lock on a stable sibling for its whole duration, so
concurrent ``--only-new`` runs cannot export the same new recipe twice.
Updates are staged, synced and atomically replace the file; a failed
directory sync after the replacement is reported as uncertain durability and
the visible history is kept.
"""

from __future__ import annotations

import json
import os
import re
import stat
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path

from kptncook import filelock
from kptncook.durability import fsync_directory
from kptncook.http_errors import UserFacingError
from kptncook.recipe_admission import has_surrogate_code_points

HISTORY_FILENAME = "paprika_exported.json"
HISTORY_VERSION = 1
MAX_HISTORY_BYTES = 4 * 1024 * 1024
MAX_HISTORY_ID_LENGTH = 128
HISTORY_LOCK_TIMEOUT_SECONDS = 30.0
_UTC_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\+00:00")


class PaprikaHistoryError(UserFacingError):
    """The export history could not be read, locked or updated."""


class PaprikaHistoryPublishedError(PaprikaHistoryError):
    """The updated history is visible, but its durability is uncertain."""


def _unique_members(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate object member")
        result[key] = value
    return result


def _valid_text(value: object, limit: int) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= limit
        and not has_surrogate_code_points(value)
    )


class PaprikaExportHistory:
    """One locked ``--only-new`` session over the history file."""

    def __init__(self, path: Path, recipes: dict[str, str]) -> None:
        self.path = path
        self._recipes = recipes

    def __contains__(self, recipe_id: object) -> bool:
        return recipe_id in self._recipes

    def __len__(self) -> int:
        return len(self._recipes)

    def record(self, recipe_ids: Iterable[str]) -> None:
        """Add ``recipe_ids`` with the current time and publish the history."""
        exported_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        updated = dict(self._recipes)
        for recipe_id in recipe_ids:
            updated[recipe_id] = exported_at
        if updated == self._recipes:
            return
        _write_history(self.path, updated)
        self._recipes = updated


def history_path(directory: Path) -> Path:
    return directory / HISTORY_FILENAME


@contextmanager
def open_export_history(directory: Path) -> Iterator[PaprikaExportHistory]:
    """Lock the history in ``directory`` and yield its validated contents."""
    path = history_path(directory)
    with _history_lock(path):
        yield PaprikaExportHistory(path, _read_history(path))


@contextmanager
def _history_lock(path: Path) -> Iterator[None]:
    """Serialize ``--only-new`` runs on a never-removed sibling lock file."""
    lock_path = path.with_name(f".{path.name}.lock")
    opened: os.stat_result | None = None

    def open_lock(name: str, flags: int) -> int:
        nonlocal opened
        fd = os.open(
            name,
            flags | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode):
                raise OSError("Paprika export history lock is not a regular file")
            return fd
        except BaseException:
            os.close(fd)
            raise

    lock = filelock.Lock(
        lock_path,
        timeout=HISTORY_LOCK_TIMEOUT_SECONDS,
        check_interval=0.05,
        opener=open_lock,
    )
    try:
        lock.acquire()
    except filelock.AlreadyLocked:
        raise PaprikaHistoryError(
            "Another export-recipes-to-paprika --only-new run is using the "
            "export history; retry after it finishes."
        ) from None
    except (filelock.LockException, OSError) as exc:
        raise PaprikaHistoryError(
            f"Could not lock the Paprika export history {path}: "
            f"{type(exc).__name__}. --only-new requires a local filesystem "
            "with advisory locking."
        ) from None
    try:
        assert opened is not None
        try:
            named = lock_path.lstat()
        except OSError:
            named = None
        if named is None or (opened.st_dev, opened.st_ino) != (
            named.st_dev,
            named.st_ino,
        ):
            raise PaprikaHistoryError(
                "Paprika export history lock changed; retry the export."
            )
        yield
    finally:
        lock.release_and_log()


def _invalid(path: Path, reason: str) -> PaprikaHistoryError:
    return PaprikaHistoryError(
        f"Paprika export history {path} is invalid ({reason}). "
        "Delete it to start over; the next --only-new run then exports every "
        "recipe again."
    )


def _unreadable(path: Path, exc: OSError) -> PaprikaHistoryError:
    return PaprikaHistoryError(
        f"Could not read the Paprika export history {path}: {type(exc).__name__}."
    )


def _valid_time(value: object) -> bool:
    """Admit exactly the UTC format ``record`` writes."""
    if not isinstance(value, str) or not _UTC_TIME.fullmatch(value):
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _read_history(path: Path) -> dict[str, str]:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        # Check the name first: Windows has no O_NOFOLLOW.
        named = path.lstat()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise _unreadable(path, exc) from None
    if stat.S_ISLNK(named.st_mode):
        raise _invalid(path, "a symlink, not a regular file")
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if path.is_symlink():
            raise _invalid(path, "a symlink, not a regular file") from None
        raise _unreadable(path, exc) from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise _invalid(path, "not a regular file")
        if not os.path.samestat(named, info):
            raise PaprikaHistoryError(
                f"Paprika export history {path} changed while being read; retry."
            )
        with os.fdopen(fd, "rb", closefd=False) as source:
            raw = source.read(MAX_HISTORY_BYTES + 1)
    except OSError as exc:
        raise _unreadable(path, exc) from None
    finally:
        os.close(fd)
    if len(raw) > MAX_HISTORY_BYTES:
        raise _invalid(path, "larger than 4 MiB")
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_members)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _invalid(path, "not valid UTF-8 JSON with unique members") from None
    if (
        not isinstance(document, dict)
        or set(document) != {"version", "recipes"}
        or document["version"] != HISTORY_VERSION
        or isinstance(document["version"], bool)
        or not isinstance(document["recipes"], dict)
    ):
        raise _invalid(path, f"expected version {HISTORY_VERSION} with recipes")
    recipes: dict[str, str] = document["recipes"]
    for recipe_id, exported_at in recipes.items():
        if not _valid_text(recipe_id, MAX_HISTORY_ID_LENGTH) or not _valid_time(
            exported_at
        ):
            raise _invalid(path, "malformed recipe entry")
    return recipes


def _write_history(path: Path, recipes: dict[str, str]) -> None:
    payload = json.dumps(
        {"version": HISTORY_VERSION, "recipes": recipes},
        indent=2,
        sort_keys=True,
    ).encode("ascii")
    if len(payload) > MAX_HISTORY_BYTES:
        raise PaprikaHistoryError(
            f"Paprika export history {path} would exceed 4 MiB; it was not "
            "updated. Delete it to start over."
        )
    staged: Path | None = None
    published = False
    try:
        fd, staged_name = tempfile.mkstemp(
            dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
        )
        staged = Path(staged_name)
        with os.fdopen(fd, "wb") as handle:
            if handle.write(payload) != len(payload):
                raise OSError("Incomplete Paprika export history staging write")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staged, path)
        published = True
        fsync_directory(path.parent)
    except OSError as exc:
        if published:
            raise PaprikaHistoryPublishedError(
                f"Paprika export history {path} was updated; durability is "
                "uncertain. Keep the visible file and check storage health "
                "before retrying."
            ) from None
        raise PaprikaHistoryError(
            f"Could not update the Paprika export history {path}: {type(exc).__name__}."
        ) from None
    finally:
        if not published and staged is not None:
            with suppress(OSError):
                staged.unlink()
