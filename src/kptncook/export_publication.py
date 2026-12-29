"""Publish export files: safe names, byte limits, and no lost or replaced files."""

import errno
import io
import itertools
import logging
import os
import secrets
import stat
import tempfile
import zipfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from pathvalidate import ValidationError as FilenameValidationError
from pathvalidate import validate_filename

from kptncook.durability import close_directory_descriptor, fsync_directory
from kptncook.http_errors import UserFacingError, format_os_error
from kptncook.recipe_admission import MAX_RECIPES

logger = logging.getLogger(__name__)

ZipContent = bytes | str | Path


def validate_export_id(identifier: str) -> None:
    """Admit opaque IDs as portable single components before export writes."""
    error = "Recipe identifier is not a safe export filename component"
    if identifier in {".", ".."}:
        raise UserFacingError(error)
    try:
        validate_filename(identifier, platform="universal", max_len=128)
    except FilenameValidationError:
        raise UserFacingError(error) from None


# errno values ``link()`` reports when the filesystem cannot hard-link at all
# (FAT/exFAT, some SMB/FUSE mounts), as opposed to ordinary failures such as a
# too-long name or a full disk.
_LINK_UNSUPPORTED_ERRNOS = frozenset(
    code
    for code in (
        errno.EPERM,
        errno.EXDEV,
        errno.ENOSYS,
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "EOPNOTSUPP", None),
    )
    if code is not None
)


# The directory-relative publication path calls these functions with ``dir_fd``.
# Platforms lacking any of them (Windows supports none) use the path-based
# fallback, which keeps the same exclusive staging and no-clobber linking.
_DIR_FD_FUNCTIONS = frozenset(
    function
    for function in (os.open, os.stat, os.unlink, getattr(os, "link", None))
    if function is not None
)


def _dir_fd_operations_supported() -> bool:
    return _DIR_FD_FUNCTIONS <= os.supports_dir_fd


class ExportDirectoryError(UserFacingError, OSError):
    """The export directory refused a new file; stays catchable as ``OSError``."""

    def __init__(self, directory: Path, cause: OSError) -> None:
        super().__init__(f"Could not write to {directory}: {format_os_error(cause)}")
        self.errno = cause.errno


def _hard_links_unsupported(directory: Path, reason: str) -> UserFacingError:
    return UserFacingError(
        f"Could not publish the export in {directory}: the destination must "
        f"support hard links ({reason}). Choose a different export location."
    )


class ExportPublicationUncertain(UserFacingError):
    """Publication could not be confirmed or a visible file could not be synced."""

    def __init__(
        self,
        target: Path,
        *,
        publication_confirmed: bool = True,
        destination_moved: bool = False,
    ):
        self.target = target
        self.destination_moved = destination_moved
        self.publication_confirmed = publication_confirmed and not destination_moved
        if destination_moved:
            outcome = (
                f"Export destination moved: {target.parent}. "
                f"The export was linked as {target.name} in the original directory."
            )
        elif publication_confirmed:
            outcome = f"Export published as {target}; durability is uncertain."
        else:
            outcome = f"Publication could not be confirmed for {target}."
        super().__init__(
            f"{outcome} Inspect the visible files before retrying; "
            "no published files were removed."
        )


# Exports with one file per recipe count each recipe on its own.
MAX_RECIPE_ASSET_BYTES = 100 * 1024 * 1024
MAX_RECIPE_OUTPUT_BYTES = 256 * 1024 * 1024
# Paprika's combined archive counts all its recipes together. For as many recipes
# as the 64 MiB store holds (about 860), this allows covers of roughly 900 KB, or
# 450 KB with full-size photos, which embed each cover twice.
MAX_ARCHIVE_ASSET_BYTES = 1024 * 1024 * 1024
MAX_ARCHIVE_OUTPUT_BYTES = 4 * 1024 * 1024 * 1024


class ExportLimitError(UserFacingError):
    """An export exhausted its cumulative byte allowance."""


class ExportBudget:
    """Count downloaded assets and output work before retaining/writing bytes.

    One budget covers the files of one recipe, or all recipes of Paprika's
    combined archive.
    """

    def __init__(self, *, combined_archive: bool = False) -> None:
        self.asset_bytes = 0
        self.output_bytes = 0
        if combined_archive:
            self.max_asset_bytes = MAX_ARCHIVE_ASSET_BYTES
            self.max_output_bytes = MAX_ARCHIVE_OUTPUT_BYTES
            self._scope = "Archive"
            self._hint = " Use --per-recipe to write one file per recipe."
        else:
            self.max_asset_bytes = MAX_RECIPE_ASSET_BYTES
            self.max_output_bytes = MAX_RECIPE_OUTPUT_BYTES
            self._scope = "Recipe"
            self._hint = ""

    def _limit_error(self, kind: str) -> ExportLimitError:
        return ExportLimitError(
            f"{self._scope} {kind} byte allowance exceeded.{self._hint}"
        )

    def check_asset_capacity(self, amount: int = 1) -> None:
        if self.asset_bytes + amount > self.max_asset_bytes:
            raise self._limit_error("asset")

    def charge_asset(self, amount: int) -> None:
        self.check_asset_capacity(amount)
        self.asset_bytes += amount

    def charge_output(self, amount: int) -> None:
        if self.output_bytes + amount > self.max_output_bytes:
            raise self._limit_error("output")
        self.output_bytes += amount


class BudgetedWriter(io.BufferedIOBase):
    """Require complete writes and optionally charge them to an export budget."""

    def __init__(self, raw: Any, budget: ExportBudget | None):
        self.raw = raw
        self.budget = budget

    def write(self, data: Any) -> int:
        size = len(data)
        if self.budget is not None:
            self.budget.charge_output(size)
        written = self.raw.write(data)
        if written != size:
            raise UserFacingError("Incomplete compressed export write")
        return written

    def tell(self) -> int:
        return self.raw.tell()

    def seek(self, offset: int, whence: int = 0) -> int:
        return self.raw.seek(offset, whence)

    def seekable(self) -> bool:
        return self.raw.seekable()

    def writable(self) -> bool:
        return True

    def flush(self) -> None:
        if not self.raw.closed:
            self.raw.flush()


def validate_export_batch_size(count: int) -> None:
    if count > MAX_RECIPES:
        raise UserFacingError(f"Export batch exceeds {MAX_RECIPES} recipes")


class BatchExportError(UserFacingError):
    """An aborted batch, with receipts separated by publication state.

    Paths are bounded by the admitted batch (at most 4,096 recipes). Successful
    exporter return types remain unchanged. Never infer completion from a file
    merely being visible: post-link directory sync can still have failed.
    """

    def __init__(
        self,
        completed_paths: Iterable[Path],
        failed_recipe_id: str,
        remaining_count: int,
        cause: Exception,
        *,
        completed_assets: Iterable[Path] = (),
        retained_assets: Iterable[Path] = (),
        unpublished_count: int | None = None,
    ):
        self.completed_paths = tuple(completed_paths)
        self.completed_assets = tuple(completed_assets)
        self.failed_recipe_id = failed_recipe_id
        self.remaining_count = remaining_count
        self.unpublished_count = (
            remaining_count + 1 if unpublished_count is None else unpublished_count
        )
        self.retained_assets = tuple(retained_assets)
        self.uncertain_paths = (
            (cause.target,) if isinstance(cause, ExportPublicationUncertain) else ()
        )
        reason = (
            str(cause)
            if isinstance(cause, UserFacingError)
            and not isinstance(cause, ExportPublicationUncertain)
            else format_os_error(cause)
            if isinstance(cause, OSError)
            else type(cause).__name__
        )
        lines = [f"Export stopped at recipe {failed_recipe_id}: {reason}."]
        for label, paths in (
            ("Completed export", self.completed_paths),
            ("Completed asset", self.completed_assets),
            ("Retained current asset", self.retained_assets),
        ):
            lines.extend(f"{label}: {path}" for path in paths)
        if isinstance(cause, ExportPublicationUncertain):
            if cause.destination_moved:
                lines.append(str(cause))
            else:
                label = (
                    "Export published; durability is uncertain"
                    if cause.publication_confirmed
                    else "Publication could not be confirmed"
                )
                lines.append(f"{label}: {cause.target}")
        lines.append(f"Unpublished recipes: {self.unpublished_count}.")
        lines.append(
            f"Untouched recipes: {remaining_count}. Inspect receipts before retrying."
        )
        super().__init__("\n".join(lines))


MAX_EXPORT_FILENAME_BYTES = 240
MAX_SEQUENTIAL_EXPORT_ATTEMPTS = 16
MAX_RANDOM_EXPORT_ATTEMPTS = 4


def bounded_export_filename(stem: str, extension: str, *, suffix: str = "") -> str:
    """Fit a display stem in UTF-8 bytes, preserving the full identity suffix."""
    budget = MAX_EXPORT_FILENAME_BYTES - len((suffix + extension).encode("utf-8"))
    if budget < 1:
        raise UserFacingError("Export filename suffix exceeds the filename byte budget")
    display = (
        (stem or "recipe").encode("utf-8")[:budget].decode("utf-8", errors="ignore")
    )
    # A very small budget can end in the middle of the first Unicode character.
    return f"{display or 'r'}{suffix}{extension}"


def _export_source_generation(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _open_export_source(path: str, flags: int) -> int:
    return os.open(path, flags | getattr(os, "O_NONBLOCK", 0))


def _open_export_stage(
    name: str, directory: Path, directory_fd: int | None
) -> io.BufferedWriter:
    """Create the staging file exclusively (``O_EXCL``), never reusing a name."""
    if directory_fd is None:
        return open(
            directory / name,
            "xb",
            opener=lambda path, flags: os.open(path, flags, 0o600),
        )
    return open(
        name,
        "xb",
        opener=lambda path, flags: os.open(path, flags, 0o600, dir_fd=directory_fd),
    )


def _link_export(
    name: str, filename: str, directory: Path, directory_fd: int | None
) -> None:
    link = getattr(os, "link", None)
    if link is None:
        raise NotImplementedError("os.link is unavailable")
    if directory_fd is None:
        # ``link()`` never replaces an existing final name.
        link(directory / name, directory / filename)
        return
    link(
        name,
        filename,
        src_dir_fd=directory_fd,
        dst_dir_fd=directory_fd,
        follow_symlinks=False,
    )


def _export_entry_info(
    filename: str, directory: Path, directory_fd: int | None
) -> os.stat_result:
    if directory_fd is None:
        return (directory / filename).lstat()
    return os.stat(filename, dir_fd=directory_fd, follow_symlinks=False)


def _sync_export_directory(target: Path, directory_fd: int | None) -> None:
    if directory_fd is None:
        # Path-based fallback: sync the named directory where supported.
        try:
            fsync_directory(target.parent)
        except BaseException as exc:
            raise ExportPublicationUncertain(target) from exc
        return
    sync_error = None
    try:
        fsync_directory(directory_fd)
    except BaseException as exc:
        sync_error = exc
    try:
        same_directory = os.path.samestat(os.fstat(directory_fd), target.parent.stat())
    except (FileNotFoundError, NotADirectoryError):
        same_directory = False
    except OSError as exc:
        raise ExportPublicationUncertain(target, publication_confirmed=False) from (
            sync_error or exc
        )
    if not same_directory:
        raise ExportPublicationUncertain(target, destination_moved=True) from sync_error
    if sync_error is not None:
        raise ExportPublicationUncertain(target) from sync_error


def move_to_free_target(
    source: str | Path,
    directory: str | Path,
    stem: str,
    extension: str,
    disambiguator: str | None = None,
    *,
    budget: ExportBudget | None = None,
) -> Path:
    """Move ``source`` into ``directory`` without overwriting an existing file.

    The first candidate is ``<stem><extension>``. If that name is taken, the
    ``disambiguator`` (for example a recipe id) is appended, then a counter:
    ``<stem>-<disambiguator><extension>``, ``<stem>-<disambiguator>-2<extension>``
    for at most 16 sequential attempts, then four random 16-hex suffixes.
    Exhaustion refuses publication with an actionable error. The target
    name is published by linking a flushed sibling staging file. Hard-link
    support is required: publication fails safely when unavailable. Existing
    files are never replaced and final names always contain complete data.
    Display stems are shortened to fit 240 UTF-8 bytes including each suffix
    and extension; identity/counter suffixes remain intact. After a link error,
    the final name is compared with the staged inode before reporting failure.
    Staging, publication and sync use the same open destination directory
    where the platform supports directory-relative operations. Elsewhere
    (Windows) the same steps use paths in ``directory``; staging remains
    exclusive and linking remains no-clobber, and ``source`` is left for the
    caller to remove (callers create it in their own temporary directory).
    """
    directory = Path(directory)
    base_suffix = f"-{disambiguator}" if disambiguator else ""
    sequential = itertools.islice(
        itertools.chain(
            [""],
            [base_suffix] if disambiguator else [],
            (f"{base_suffix}-{counter}" for counter in itertools.count(2)),
        ),
        MAX_SEQUENTIAL_EXPORT_ATTEMPTS,
    )
    suffixes = itertools.chain(
        sequential,
        (
            f"{base_suffix}-{secrets.token_hex(8)}"
            for _ in range(MAX_RANDOM_EXPORT_ATTEMPTS)
        ),
    )
    # Copy first: the source may be on a different filesystem. Only the sibling
    # staging inode is linked, so publication itself is atomic and no-clobber.
    source = Path(source)
    with open(source, "rb", opener=_open_export_source) as src:
        source_info = os.fstat(src.fileno())
        if not stat.S_ISREG(source_info.st_mode) or not os.path.samestat(
            source_info, source.lstat()
        ):
            raise UserFacingError("Export source must be a regular file.")
        source_generation = _export_source_generation(source_info)
        directory_fd = (
            os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            if _dir_fd_operations_supported()
            else None
        )
        staging_name = None
        try:
            name = f".kptncook-{secrets.token_hex(16)}.tmp"
            try:
                stage = _open_export_stage(name, directory, directory_fd)
            except OSError as exc:
                raise ExportDirectoryError(directory, exc) from exc
            with stage as staged:
                staging_name = name
                remaining = source_info.st_size
                while chunk := src.read(min(64 * 1024, remaining + 1)):
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise UserFacingError("Export source changed during copy.")
                    if budget is not None:
                        budget.charge_output(len(chunk))
                    if staged.write(chunk) != len(chunk):
                        raise UserFacingError("Incomplete export staging copy")
                staged.flush()
                os.fsync(staged.fileno())
                staged_identity = os.fstat(staged.fileno())
                if (
                    remaining
                    or _export_source_generation(os.fstat(src.fileno()))
                    != source_generation
                ):
                    raise UserFacingError("Export source changed during copy.")
            for suffix in suffixes:
                filename = bounded_export_filename(stem, extension, suffix=suffix)
                if Path(filename).name != filename or filename == "..":
                    raise UserFacingError("Export filename must be a single name.")
                target = directory / filename
                try:
                    _link_export(name, filename, directory, directory_fd)
                except NotImplementedError as exc:
                    raise _hard_links_unsupported(directory, str(exc)) from exc
                except OSError as exc:
                    # A filesystem can install the link and still report an error.
                    # Check the directory entry itself, without following symlinks.
                    try:
                        linked = os.path.samestat(
                            staged_identity,
                            _export_entry_info(filename, directory, directory_fd),
                        )
                    except FileNotFoundError:
                        linked = False
                    except OSError:
                        raise ExportPublicationUncertain(
                            target, publication_confirmed=False
                        ) from exc
                    if not linked:
                        if isinstance(exc, FileExistsError):
                            continue
                        if exc.errno in _LINK_UNSUPPORTED_ERRNOS:
                            raise _hard_links_unsupported(
                                directory, exc.strerror or str(exc)
                            ) from exc
                        raise UserFacingError(
                            f"Could not publish the export as {target}: {exc.strerror or exc}."
                        ) from exc
                _sync_export_directory(target, directory_fd)
                # Without directory-relative operations (Windows) the source is
                # left in place: callers create it in their own temporary
                # directory, which removes it. Path checks there cannot rule out
                # a concurrent rewrite before deletion.
                if directory_fd is not None:
                    # Publication succeeded. Cleanup errors must not make callers
                    # undo assets referenced by an already published Markdown note.
                    try:
                        if (
                            _export_source_generation(source.lstat())
                            == source_generation
                        ):
                            source.unlink()
                    except OSError:
                        with suppress(Exception):
                            logger.warning(
                                "Export published; could not remove staging source"
                            )
                return target
        finally:
            try:
                if staging_name is not None:
                    if directory_fd is None:
                        os.unlink(directory / staging_name)
                    else:
                        os.unlink(staging_name, dir_fd=directory_fd)
            except FileNotFoundError:
                pass
            except OSError:
                # Preserve the publication result or original exception.
                with suppress(Exception):
                    logger.warning("Could not remove export staging file")
            finally:
                if directory_fd is not None:
                    close_directory_descriptor(directory_fd)
    raise UserFacingError(
        f"Export filename collision limit reached in {directory}. "
        "Move existing exports or choose a different export location before retrying."
    )


@contextmanager
def staging_directory(export_format: str, parent: Path | None = None) -> Iterator[Path]:
    """A temporary directory whose failed cleanup only warns.

    The files are published by then, so an error would misreport the export.
    """
    try:
        scratch = tempfile.TemporaryDirectory(dir=parent, prefix=".kptncook-")
    except OSError as exc:
        if parent is None:
            raise
        raise ExportDirectoryError(parent, exc) from exc
    try:
        yield Path(scratch.name)
    finally:
        try:
            scratch.cleanup()
        except OSError:
            with suppress(Exception):
                logger.warning(
                    "Could not clean up %s staging directory %s",
                    export_format,
                    scratch.name,
                )


def write_zip(
    zip_path: Path,
    entries: Iterable[tuple[str, ZipContent]],
    *,
    budget: ExportBudget | None = None,
) -> None:
    with zip_path.open("wb") as output:
        with zipfile.ZipFile(
            BudgetedWriter(output, budget),
            "w",
            compression=zipfile.ZIP_DEFLATED,
            allowZip64=True,
        ) as zip_file:
            for arcname, content in entries:
                if isinstance(content, Path):
                    if budget is None:
                        zip_file.write(content, arcname=arcname)
                        continue
                    member = zipfile.ZipInfo.from_file(content, arcname)
                    if member.is_dir():
                        zip_file.writestr(member, b"")
                        continue
                    member.compress_type = zip_file.compression
                    with (
                        content.open("rb") as source,
                        zip_file.open(member, "w") as dest,
                    ):
                        while chunk := source.read(64 * 1024):
                            budget.charge_output(len(chunk))
                            dest.write(chunk)
                else:
                    if budget is not None:
                        size = len(
                            content.encode("utf-8")
                            if isinstance(content, str)
                            else content
                        )
                        budget.charge_output(size)
                    zip_file.writestr(arcname, content)
