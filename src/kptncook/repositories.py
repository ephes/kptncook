"""
Repositories to store recipes.

Atm only uses json. But this could also be a sqlite or a
remote api, maybe mealie... hmm.
"""

import errno
import json
import math
import os
import stat
import tempfile
from time import monotonic, sleep
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import date
from itertools import chain
from pathlib import Path
from typing import List  # noqa F401
from typing import TextIO
from collections.abc import Iterable, Iterator

import portalocker

from pydantic import BaseModel, RootModel, ValidationError

from kptncook.durability import fsync_directory
from kptncook.recipe_admission import MAX_STORE_BYTES as MAX_STORE_BYTES
from kptncook.recipe_admission import has_surrogate_code_points


STORE_LOCK_TIMEOUT_SECONDS = 30.0


def _unique_members(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise RepositoryError("Repository JSON contains duplicate object members.")
        result[key] = value
    return result


class RepositoryError(Exception):
    """Raised when the repository file cannot be read or written safely."""


def format_validation_error(exc: ValidationError) -> str:
    error = exc.errors(include_url=False)[0]
    location = ".".join(str(part) for part in error.get("loc", ()))
    message = error.get("msg", "Validation failed")
    if location:
        return f"{location}: {message}"
    return message


class RecipeInDb(BaseModel):
    date: date
    data: dict

    @property
    def id(self):
        return self.data["_id"]["$oid"]


class RecipeListInDb(RootModel):
    root: list[RecipeInDb]

    def __iter__(self):
        return iter(self.root)

    def __getitem__(self, item):
        return self.root[item]


def _validate_recipe_json(recipes: Iterable[RecipeInDb]) -> None:
    # Walk one record at a time to keep diagnostics independent of its contents.
    for position, recipe in enumerate(recipes, start=1):
        error_prefix = f"Repository record {position} contains invalid data"
        stack: list[tuple[Iterator[object], int]] = [
            (chain.from_iterable(recipe.data.items()), id(recipe.data))
        ]
        active = {id(recipe.data)}
        while stack:
            children, owner = stack[-1]
            try:
                node = next(children)
            except StopIteration:
                stack.pop()
                active.remove(owner)
                continue
            if isinstance(node, float) and not math.isfinite(node):
                raise RepositoryError(f"{error_prefix}: nonfinite number.")
            if isinstance(node, str) and has_surrogate_code_points(node):
                raise RepositoryError(f"{error_prefix}: invalid Unicode scalar text.")
            if isinstance(node, (dict, list, tuple, set, frozenset)):
                owner = id(node)
                if owner in active:
                    raise RepositoryError(f"{error_prefix}: cyclic recipe data.")
                active.add(owner)
                values: Iterator[object]
                if isinstance(node, dict):
                    values = chain.from_iterable(node.items())
                else:
                    values = iter(node)
                stack.append((values, owner))


@dataclass(frozen=True)
class _StoreSnapshot:
    raw: bytes
    info: os.stat_result


def _generation(info: os.stat_result) -> tuple[int, ...]:
    return (*_content_generation(info), info.st_ctime_ns)


def _content_generation(info: os.stat_result) -> tuple[int, ...]:
    # An atomic replacement of the name only changes the opened inode's link
    # count and ctime; its bytes stay the generation the reader opened.
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_size,
        info.st_mtime_ns,
    )


def _stage_is_owned(path: Path, opened: os.stat_result) -> bool:
    try:
        return os.path.samestat(opened, path.lstat())
    except FileNotFoundError:
        return False


def _check_stage(path: Path, opened: os.stat_result) -> None:
    if not _stage_is_owned(path, opened):
        raise OSError("Repository staging file changed; reload and retry")


def _retire_stage(path: Path, opened: os.stat_result) -> None:
    with suppress(OSError):
        if _stage_is_owned(path, opened):
            path.unlink()


class RecipeRepository:
    name: str = "kptncook.json"

    def __init__(self, base_dir: Path):
        self.base_dir = Path(base_dir)

    @property
    def path(self) -> Path:
        return self.base_dir / self.name

    @property
    def backup_path(self) -> Path:
        return self.base_dir / f"{self.name}.backup"

    @property
    def lock_path(self) -> Path:
        return self.base_dir / f"{self.name}.lock"

    def _ensure_parent_dir(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def create_backup(self, *, snapshot: _StoreSnapshot | None = None) -> None:
        """Back up the primary while holding the repository writer lock."""
        with self._write_lock() as lock_info:
            self._create_backup_locked(snapshot=snapshot, lock_info=lock_info)

    def _create_backup_locked(
        self, *, snapshot: _StoreSnapshot | None, lock_info: os.stat_result
    ) -> None:
        if snapshot is None:
            snapshot = self._read_store()
        self._check_snapshot(snapshot)
        if snapshot is None:
            return
        temp_path: Path | None = None
        stage_info: os.stat_result | None = None
        published = False
        try:
            with tempfile.NamedTemporaryFile(
                "wb",
                dir=self.path.parent,
                prefix=f".{self.backup_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as target:
                temp_path = Path(target.name)
                stage_info = os.fstat(target.fileno())
                if target.write(snapshot.raw) != len(snapshot.raw):
                    raise OSError("Incomplete repository backup staging write")
                target.flush()
                os.fsync(target.fileno())
            self._check_snapshot(snapshot)
            self._check_lock_identity(lock_info)
            _check_stage(temp_path, stage_info)
            os.replace(temp_path, self.backup_path)
            published = True
            self._fsync_directory()
        except OSError as exc:
            if published:
                raise RepositoryError(
                    "Repository backup was published; durability is uncertain. "
                    "The primary is unchanged; inspect both files before retrying."
                ) from exc
            raise RepositoryError(
                f"Could not write repository backup {self.backup_path}: {exc}"
            ) from exc
        finally:
            if not published and temp_path is not None and stage_info is not None:
                _retire_stage(temp_path, stage_info)

    def _build_by_id(
        self, recipes: list[RecipeInDb] | RecipeListInDb, *, source: str = "Repository"
    ) -> dict[str, RecipeInDb]:
        by_id: dict[str, RecipeInDb] = {}
        positions: dict[str, int] = {}
        for position, recipe in enumerate(recipes, start=1):
            identifier = recipe.data.get("_id")
            oid = identifier.get("$oid") if isinstance(identifier, dict) else None
            if not isinstance(oid, str) or not oid.strip():
                raise RepositoryError(
                    f"{source} record {position} has an invalid identifier; "
                    "expected _id.$oid to be a nonempty string."
                )
            if oid in positions:
                action = (
                    "check the incoming batch before retrying."
                    if source == "Incoming"
                    else "repair duplicates before retrying."
                )
                raise RepositoryError(
                    f"{source} record {position} has a duplicate identifier "
                    f"already used by record {positions[oid]}; {action}"
                )
            positions[oid] = position
            by_id[oid] = recipe
        return by_id

    def _fsync_directory(self) -> None:
        fsync_directory(self.path.parent)

    @contextmanager
    def _write_lock(self) -> Iterator[os.stat_result]:
        self._ensure_parent_dir()

        @contextmanager
        def open_lock() -> Iterator[tuple[TextIO, os.stat_result]]:
            fd = None
            try:
                if self.lock_path.is_symlink():
                    raise RepositoryError("Repository lock must be a regular file.")
                fd = os.open(
                    self.lock_path,
                    os.O_RDWR
                    | os.O_CREAT
                    | getattr(os, "O_NONBLOCK", 0)
                    | getattr(os, "O_NOFOLLOW", 0),
                    0o600,
                )
                opened = os.fstat(fd)
                self._check_lock_identity(opened)
                # The stream may fail after wrapping the descriptor. Keep a
                # single owner responsible for closing it in either case.
                lock_file = os.fdopen(fd, "a+", encoding="utf-8", closefd=False)
            except BaseException as exc:
                if fd is not None:
                    with suppress(OSError):
                        os.close(fd)
                if isinstance(exc, Exception) and not isinstance(exc, RepositoryError):
                    raise RepositoryError(
                        "Could not open repository lock safely."
                    ) from exc
                raise

            try:
                with lock_file:
                    yield lock_file, opened
            finally:
                os.close(fd)

        with open_lock() as (lock_file, opened):
            deadline = monotonic() + STORE_LOCK_TIMEOUT_SECONDS
            while True:
                try:
                    portalocker.lock(
                        lock_file, portalocker.LOCK_EX | portalocker.LOCK_NB
                    )
                    break
                except portalocker.exceptions.AlreadyLocked:
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise RepositoryError(
                            "Repository is busy; writer lock wait budget exceeded. "
                            "Retry after the current writer finishes."
                        ) from None
                    sleep(min(0.05, remaining))
                except portalocker.exceptions.LockException as exc:
                    raise RepositoryError(
                        "Could not lock the recipe repository; mutations require supported "
                        "OS advisory locking. Use a local filesystem with locking support."
                    ) from exc
            try:
                if monotonic() >= deadline:
                    raise RepositoryError(
                        "Repository is busy; writer lock wait budget exceeded. "
                        "Retry after the current writer finishes."
                    )
                self._check_lock_identity(opened)
                yield opened
            finally:
                portalocker.unlock(lock_file)

    def _check_lock_identity(self, info: os.stat_result) -> None:
        try:
            current = self.lock_path.lstat()
        except OSError as exc:
            raise RepositoryError(
                "Repository lock changed; retry the mutation."
            ) from exc
        if (
            not stat.S_ISREG(info.st_mode)
            or not stat.S_ISREG(current.st_mode)
            or (info.st_dev, info.st_ino) != (current.st_dev, current.st_ino)
        ):
            raise RepositoryError("Repository lock must be a stable regular file.")

    def _write_models(
        self, locked, *, snapshot: _StoreSnapshot | None, lock_info: os.stat_result
    ):
        self._ensure_parent_dir()
        models = RecipeListInDb.model_validate(locked.values())
        _validate_recipe_json(models)
        payload = models.model_dump_json().encode("utf-8")
        if len(payload) > MAX_STORE_BYTES:
            raise RepositoryError(
                "Repository capacity exceeded (64 MiB UTF-8 size limit). "
                "Export and remove unneeded recipes before retrying; "
                "the repository and recovery backup are unchanged."
            )
        temp_path: Path | None = None
        stage_info: os.stat_result | None = None
        published = False
        try:
            with tempfile.NamedTemporaryFile(
                "wb",
                dir=self.path.parent,
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                delete=False,
            ) as f:
                temp_path = Path(f.name)
                stage_info = os.fstat(f.fileno())
                if f.write(payload) != len(payload):
                    raise OSError("Incomplete repository staging write")
                f.flush()
                os.fsync(f.fileno())
            self._check_snapshot(snapshot)
            if snapshot is None:
                # Settings or a failed attempt may already have created the
                # directories without making their links durable. Directories
                # created here are readable by their owner, so an unreadable
                # ancestor pre-existed and is skipped.
                for ancestor in self.path.parent.resolve(strict=True).parents:
                    fsync_directory(ancestor, skip_unreadable=True)
            else:
                # Refuse a lost primary stage before changing the backup.
                _check_stage(temp_path, stage_info)
                self._create_backup_locked(snapshot=snapshot, lock_info=lock_info)
            self._check_snapshot(snapshot)
            self._check_lock_identity(lock_info)
            _check_stage(temp_path, stage_info)
            os.replace(temp_path, self.path)
            published = True
            self._fsync_directory()
        except OSError as exc:
            if published:
                raise RepositoryError(
                    "Repository file was published; durability is uncertain. "
                    "Reload and inspect the current data before retrying; "
                    "do not restore the backup blindly."
                ) from exc
            raise RepositoryError(
                f"Could not write repository file {self.path}: {exc}"
            ) from exc
        finally:
            if not published and temp_path is not None and stage_info is not None:
                _retire_stage(temp_path, stage_info)

    def _check_snapshot(self, snapshot: _StoreSnapshot | None) -> None:
        try:
            current = self.path.lstat()
        except FileNotFoundError:
            if snapshot is None:
                return
        except OSError as exc:
            raise RepositoryError("Could not verify repository generation.") from exc
        else:
            if snapshot is not None and _generation(current) == _generation(
                snapshot.info
            ):
                return
        raise RepositoryError("Repository changed during mutation; reload and retry.")

    def _read_store(self) -> _StoreSnapshot | None:
        """Admit one bounded, regular-file snapshot without following symlinks."""
        try:
            if self.path.is_symlink():
                raise RepositoryError(
                    "Repository must be a regular file, not a symlink."
                )
            flags = (
                os.O_RDONLY
                | getattr(os, "O_NONBLOCK", 0)
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_BINARY", 0)
            )
            fd = os.open(self.path, flags)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode):
                    raise RepositoryError("Repository must be a regular file.")
                if info.st_size > MAX_STORE_BYTES:
                    raise RepositoryError("Repository exceeds the 64 MiB size limit.")
                with os.fdopen(fd, "rb", closefd=False) as source:
                    raw_bytes = source.read(MAX_STORE_BYTES + 1)
                if len(raw_bytes) > MAX_STORE_BYTES:
                    raise RepositoryError("Repository exceeds the 64 MiB size limit.")
                if len(raw_bytes) != info.st_size or _content_generation(
                    os.fstat(fd)
                ) != _content_generation(info):
                    raise RepositoryError("Repository changed while being read; retry.")
                # Readers keep the complete generation they opened even if a
                # writer atomically replaces the name meanwhile; mutations bind
                # the snapshot to the pathname before publishing.
                return _StoreSnapshot(raw_bytes, info)
            finally:
                os.close(fd)
        except FileNotFoundError:
            return None
        except OSError as exc:
            category = errno.errorcode.get(exc.errno or 0, "IO_ERROR")
            raise RepositoryError(
                f"Could not read repository file ({category})."
            ) from exc

    def _read_models(self):
        snapshot = self._read_store()
        if snapshot is None:
            return [], None
        try:
            raw_data = snapshot.raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RepositoryError("Repository contains invalid UTF-8 data.") from exc
        try:
            decoded = json.loads(raw_data, object_pairs_hook=_unique_members)
        except (ValueError, RecursionError):
            raise RepositoryError("Repository contains invalid JSON data.") from None
        try:
            models = RecipeListInDb.model_validate(decoded)
        except ValidationError as exc:
            raise RepositoryError(
                f"Repository file {self.path} contains invalid data: "
                f"{format_validation_error(exc)}"
            ) from exc

        _validate_recipe_json(models)
        return models, snapshot

    def _fetch_all(self):
        models, _snapshot = self._read_models()
        return models

    def list_by_id(self):
        return self._build_by_id(self.list())

    def needs_to_be_synced(self, _date: date):
        """
        Return True if there are no recipes for date.
        """
        return not any(recipe.date == _date for recipe in self.list())

    def add(self, recipe: RecipeInDb):
        incoming = self._build_by_id([recipe], source="Incoming")
        with self._write_lock() as lock_info:
            models, snapshot = self._read_models()
            locked = self._build_by_id(models)
            locked.update(incoming)
            self._write_models(locked, snapshot=snapshot, lock_info=lock_info)

    def add_list(
        self,
        recipes: list[RecipeInDb],
        *,
        expected: dict[str, RecipeInDb] | None = None,
    ):
        incoming = self._build_by_id(recipes, source="Incoming")
        with self._write_lock() as lock_info:
            models, snapshot = self._read_models()
            locked = self._build_by_id(models)
            if expected is not None and any(
                locked.get(oid) != expected.get(oid) for oid in incoming
            ):
                raise RepositoryError(
                    "Repository refresh conflict: a fetched recipe changed locally. "
                    "Fetch again before retrying; no recipes were saved."
                )
            if all(
                oid in locked
                and locked[oid].model_dump_json() == recipe.model_dump_json()
                for oid, recipe in incoming.items()
            ):
                return
            locked.update(incoming)
            self._write_models(locked, snapshot=snapshot, lock_info=lock_info)

    def delete_by_ids(
        self, ids: list[str], *, expected: dict[str, RecipeInDb] | None = None
    ) -> tuple[list[str], list[str]]:
        with self._write_lock() as lock_info:
            models, snapshot = self._read_models()
            locked = self._build_by_id(models)
            requested_ids = list(dict.fromkeys(str(value) for value in ids))
            if expected is not None and any(
                oid in locked and locked[oid] != expected.get(oid)
                for oid in requested_ids
            ):
                raise RepositoryError(
                    "Repository deletion conflict: a selected recipe changed. "
                    "Reload the selection before retrying; no recipes were deleted."
                )
            key_map = {str(key): key for key in locked.keys()}
            deleted: list[str] = []
            missing: list[str] = []
            for oid in requested_ids:
                key = key_map.get(str(oid))
                if key is None:
                    missing.append(str(oid))
                    continue
                locked.pop(key)
                deleted.append(str(oid))
            if deleted:
                self._write_models(locked, snapshot=snapshot, lock_info=lock_info)
            return deleted, missing

    def list(self):
        return list(self._fetch_all())
