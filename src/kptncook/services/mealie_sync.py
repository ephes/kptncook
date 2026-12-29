"""Import locally saved recipes into Mealie, each at most once."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import httpx

from kptncook import filelock, mealie
from kptncook.config import get_settings
from kptncook.http_errors import (
    UserFacingError,
    format_http_status_error,
    format_request_error,
)
from kptncook.mealie import (
    MealieApiClient,
    MealieInventoryDeadlineError,
    MealieInventoryError,
)
from kptncook.mealie_conversion import kptncook_to_mealie
from kptncook.mealie_organizers import MealieOrganizerCreateError
from kptncook.models import localized_fallback
from kptncook.services.repository import InvalidStoredRecipe, load_repository_recipes

logger = logging.getLogger(__name__)
SYNC_LOCK_DIR = Path.home() / ".cache" / "kptncook" / "sync-locks"
SYNC_LOCK_TIMEOUT_SECONDS = 30.0


@dataclass(frozen=True)
class MealieSyncFailure:
    recipe_id: str
    recipe_name: str
    reason: str


@dataclass(frozen=True)
class MealieSyncProgress:
    """Bounded receipt attached to an interrupted Mealie sync."""

    created_count: int = 0
    failed_count: int = 0
    unverified_recipe_id: str | None = None


@dataclass(frozen=True)
class SyncWithMealieResult:
    created_count: int
    invalid_repository_entries: list[InvalidStoredRecipe]
    failed_recipes: list[MealieSyncFailure] = field(default_factory=list)
    cleanup_warning: str | None = None


def _mealie_request_error(
    exc: httpx.HTTPError, *, action: str, credentials: str
) -> str:
    """Describe a failed request and name the setting that usually causes it."""
    if not isinstance(exc, httpx.HTTPStatusError):
        message = f"{format_request_error(exc)} while {action}"
        if isinstance(exc, httpx.ConnectError):
            message += ". Check MEALIE_URL and that Mealie is running."
        return message
    message = format_http_status_error(exc.response, action=action)
    status = exc.response.status_code
    if status == 401:
        message += f". Check {credentials}."
    elif 300 <= status < 400:
        message += (
            ". MEALIE_URL redirects; set the final address, "
            "for example https instead of http."
        )
    elif status in (404, 405):
        message += ". Check that MEALIE_URL ends in /api."
    return message


def describe_inventory_request_error(exc: httpx.HTTPError) -> str:
    """Text for a request that failed while the sync read Mealie's recipes."""
    return _mealie_request_error(
        exc,
        action="reading the recipes from Mealie",
        credentials="MEALIE_API_TOKEN",
    )


def get_mealie_client() -> MealieApiClient:
    settings = get_settings()
    client = MealieApiClient(
        str(settings.mealie_url),
        inventory_timeout=settings.mealie_inventory_timeout_seconds,
    )
    try:
        if settings.mealie_api_token:
            client.login_with_token(settings.mealie_api_token)
            return client
        if settings.mealie_username and settings.mealie_password:
            client.login(settings.mealie_username, settings.mealie_password)
            return client
    except Exception as exc:
        client.close()
        if isinstance(exc, httpx.HTTPError):
            reason = _mealie_request_error(
                exc,
                action="logging in to Mealie",
                credentials="MEALIE_USERNAME and MEALIE_PASSWORD",
            )
        else:
            reason = str(exc)
        raise UserFacingError(f"Could not login to mealie: {reason}") from exc
    client.close()
    raise UserFacingError(
        "Mealie authentication required. "
        "Set MEALIE_API_TOKEN or MEALIE_USERNAME/MEALIE_PASSWORD."
    )


def _require_detail_matches_row(row: Any, detail: Any, position: int) -> None:
    """A detail must describe the inventory row it was requested for.

    The server ID is authoritative when the row carries one, and the slug must
    be the one requested. A recipe renamed or replaced while the inventory is
    read therefore stops the sync before any write; running it again reads a
    consistent inventory.
    """
    row_id = getattr(row, "id", None)
    if (row_id is not None and getattr(detail, "id", None) != row_id) or getattr(
        detail, "slug", None
    ) != getattr(row, "slug", None):
        raise MealieInventoryError(
            "Incomplete Mealie inventory: recipe detail does not match the "
            f"requested recipe at inventory position {position}; run the sync again"
        )


def get_kptncook_recipes_from_mealie(client: MealieApiClient) -> list[Any]:
    try:
        deadline = mealie.monotonic() + client.inventory_timeout
        recipes = client.get_all_recipes(deadline=deadline)
        if mealie.monotonic() >= deadline:
            raise MealieInventoryDeadlineError()
        recipes_with_details = []
        for position, recipe in enumerate(recipes, start=1):
            try:
                detail = client.get_inventory_detail(recipe.slug, deadline=deadline)
            except MealieInventoryDeadlineError:
                raise
            except MealieInventoryError:
                raise MealieInventoryError(
                    f"Incomplete Mealie inventory: invalid detail at inventory position {position}"
                ) from None
            if mealie.monotonic() >= deadline:
                raise MealieInventoryDeadlineError()
            _require_detail_matches_row(recipe, detail, position)
            recipes_with_details.append(detail)
        return [r for r in recipes_with_details if r.extras.get("source") == "kptncook"]
    except MealieInventoryError as exc:
        raise UserFacingError(str(exc)) from exc


@contextmanager
def _mealie_sync_lock() -> Iterator[list[str]]:
    # Serialize all accounts at one target, including rotated-token logins.
    url = httpx.URL(str(get_settings().mealie_url))
    target = f"{url.scheme}://{url.host}:{url.port or (443 if url.scheme == 'https' else 80)}{url.path.rstrip('/')}"
    lock_path = SYNC_LOCK_DIR / (hashlib.sha256(target.encode()).hexdigest() + ".lock")
    # Windows has no POSIX permission bits: Python reports 0666 for every
    # writable file there, whatever its real access rights are.
    forbidden_mode = 0 if os.name == "nt" else 0o077
    try:
        lock_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as exc:
        raise UserFacingError("Could not open the local Mealie sync lock") from exc

    def private_opener(path: str, flags: int) -> int:
        if lock_path.is_symlink():
            raise OSError("Unsafe Mealie sync lock")
        fd = os.open(
            path,
            flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0),
            0o600,
        )
        try:
            opened = os.fstat(fd)
            if (
                not stat.S_ISREG(opened.st_mode)
                or opened.st_nlink != 1
                or opened.st_mode & forbidden_mode
                or (hasattr(os, "geteuid") and opened.st_uid != os.geteuid())
            ):
                raise OSError("Unsafe Mealie sync lock")
            return fd
        except BaseException:
            os.close(fd)
            raise

    lock = filelock.Lock(
        lock_path,
        timeout=SYNC_LOCK_TIMEOUT_SECONDS,
        check_interval=0.1,
        opener=private_opener,
    )
    try:
        handle = lock.acquire()
    except filelock.AlreadyLocked as exc:
        raise UserFacingError(
            "Mealie sync is busy: could not acquire the local Mealie sync lock "
            "within the wait budget. Try again after the current sync finishes."
        ) from exc
    except filelock.LockException as exc:
        # Not contention (e.g. no locking support): fail with the lock error.
        raise UserFacingError("Could not acquire the local Mealie sync lock") from exc
    except OSError as exc:
        raise UserFacingError("Could not open the local Mealie sync lock") from exc
    cleanup_warnings: list[str] = []
    try:
        try:
            named = lock_path.lstat()
            current = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(named.st_mode)
                or named.st_nlink != 1
                or current.st_nlink != 1
                or current.st_mode & forbidden_mode
                or (current.st_dev, current.st_ino) != (named.st_dev, named.st_ino)
            ):
                raise OSError("Mealie sync lock changed")
        except OSError as exc:
            raise UserFacingError("Could not use the local Mealie sync lock") from exc
        yield cleanup_warnings
    finally:
        try:
            lock.release()
        except Exception:
            # Release closes the handle before it raises; close again only in
            # case an unexpected error skipped that.
            with suppress(Exception):
                handle.close()
            warning = (
                "Mealie sync lock release failed. Completed imports remain committed; "
                "unresolved outcomes remain unknown. No automatic replay was attempted; "
                "the next sync checks stored identity."
            )
            cleanup_warnings.append(warning)
            with suppress(Exception):
                logger.warning("%s", warning)


def sync_with_mealie_result() -> SyncWithMealieResult:
    """Attach ``mealie_sync_progress`` to a KeyboardInterrupt during sync."""
    client = get_mealie_client()
    result: SyncWithMealieResult | None = None
    progress = MealieSyncProgress()
    try:
        with _mealie_sync_lock() as cleanup_warnings:
            kptncook_recipes_from_mealie = get_kptncook_recipes_from_mealie(client)
            repository_result = load_repository_recipes()
            ids_in_mealie = {
                r.extras.get("kptncook_id") for r in kptncook_recipes_from_mealie
            }
            failed_ids: set[str] = set()
            failed_recipes: list[MealieSyncFailure] = []
            for recipe in repository_result.recipes:
                oid = recipe.id.oid
                if oid in ids_in_mealie or oid in failed_ids:
                    continue
                recipe_name = (
                    localized_fallback(
                        recipe.localized_title, language=get_settings().kptncook_lang
                    )
                    or "Unknown title"
                )
                try:
                    converted = kptncook_to_mealie(recipe)
                    progress = replace(progress, unverified_recipe_id=oid)
                    client.create_recipe(converted)
                except Exception as exc:
                    # Conversion, validation and serialization failures are local to this
                    # recipe; keep processing the rest of the batch. Name collisions are
                    # failures too, not evidence that this recipe's identity was imported.
                    failed_ids.add(oid)
                    reason = _describe_mealie_failure(exc)
                else:
                    progress = replace(
                        progress,
                        created_count=progress.created_count + 1,
                        unverified_recipe_id=None,
                    )
                    ids_in_mealie.add(oid)
                    continue
                failure = MealieSyncFailure(oid, recipe_name, reason)
                failed_recipes.append(failure)
                progress = replace(
                    progress,
                    failed_count=len(failed_recipes),
                    unverified_recipe_id=None,
                )
                with suppress(Exception):
                    logger.warning(
                        "Failed to sync recipe %s (%s) with Mealie: %s",
                        failure.recipe_name,
                        failure.recipe_id,
                        failure.reason,
                    )
            result = SyncWithMealieResult(
                created_count=progress.created_count,
                invalid_repository_entries=repository_result.invalid_entries,
                failed_recipes=failed_recipes,
            )
    except KeyboardInterrupt as exc:
        unverified_id = progress.unverified_recipe_id
        if unverified_id is not None and not re.fullmatch(
            r"[A-Za-z0-9_-]{1,64}", unverified_id
        ):
            progress = replace(progress, unverified_recipe_id="<ID omitted>")
        setattr(exc, "mealie_sync_progress", progress)
        raise
    finally:
        try:
            client.close()
        except Exception as exc:
            warning = (
                f"Mealie client cleanup failed ({type(exc).__name__}). "
                "Completed imports remain committed; unresolved outcomes remain unknown. "
                "No automatic replay was attempted; the next sync checks stored identity."
            )
            if result is not None:
                cleanup_warnings.append(warning)
            with suppress(Exception):
                logger.warning("%s", warning)
    if cleanup_warnings:
        result = replace(result, cleanup_warning=" ".join(cleanup_warnings))
    return result


def _describe_mealie_failure(exc: Exception) -> str:
    if isinstance(exc, MealieOrganizerCreateError):
        return format_http_status_error(
            exc.response, action=f"creating {exc.organizer} in Mealie"
        )
    if isinstance(exc, httpx.HTTPStatusError):
        return format_http_status_error(
            exc.response, action="syncing recipe with Mealie"
        )
    if isinstance(exc, httpx.HTTPError):
        # A write may have succeeded even if its response never arrived.
        return (
            f"{type(exc).__name__}: {format_request_error(exc)}. "
            "The sync outcome is unknown; the next sync checks stored identity "
            "before creating recipes. No automatic retry or deletion was attempted."
        )
    return f"Local processing error ({type(exc).__name__})"


def sync_with_mealie() -> int:
    result = sync_with_mealie_result()
    details = [
        f"{failure.recipe_name} ({failure.recipe_id}): {failure.reason}"
        for failure in result.failed_recipes
    ]
    problems = []
    if details:
        problems.append(f"Failed to sync {len(details)} recipes: {'; '.join(details)}")
    if result.cleanup_warning:
        problems.append(result.cleanup_warning)
    if problems:
        raise UserFacingError(
            f"Created {result.created_count} recipes. {'; '.join(problems)}"
        )
    return result.created_count
