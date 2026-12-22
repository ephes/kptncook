from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import stat
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from time import monotonic
from typing import Any, Literal

import httpx
from pydantic import ValidationError

from kptncook import filelock
from kptncook.api import (
    UNREADABLE_RESPONSE_MESSAGE,
    ResponseShapeError,
    KptnCookClient,
    MalformedRecipeShareError,
    RecipeIdentifier,
    RecipeIdentifierError,
    _collect_recipe_identifiers,
    parse_id,
)
from kptncook import mealie
from kptncook.auth import InvalidTokenError
from kptncook.config import get_settings
from kptncook.env import ENV_PATH
from kptncook.http_errors import (
    UserFacingError,
    format_http_status_error,
    format_request_error,
)
from kptncook.markdown_exporter import DEFAULT_SERVINGS as DEFAULT_MARKDOWN_SERVINGS
from kptncook.markdown_exporter import MarkdownExporter
from kptncook.mealie import (
    MealieApiClient,
    MealieInventoryDeadlineError,
    MealieInventoryError,
    MealieOrganizerCreateError,
    kptncook_to_mealie,
)
from kptncook.models import QuantityScaleError, Recipe, localized_fallback
from kptncook.paprika import PaprikaExporter
from kptncook.paprika_history import (
    PaprikaExportHistory,
    PaprikaHistoryError,
    PaprikaHistoryPublishedError,
    open_export_history,
)
from kptncook.password_manager import get_credentials
from kptncook.repositories import RecipeInDb
from kptncook.services.discovery import (
    DiscoveryScreenData,
    DiscoveryScreenError,
    parse_discovery_screen,
)
from kptncook.services.repository import (
    InvalidStoredRecipe,
    RepositoryRecipesResult,
    RepositoryServiceError,
    delete_recipe_ids,
    load_repository_recipes,
    list_repository_ids,
    save_recipe_entries,
)
from kptncook.tandoor import TandoorExporter

logger = logging.getLogger(__name__)
SYNC_LOCK_DIR = Path.home() / ".cache" / "kptncook" / "sync-locks"
SHARE_URL_TIMEOUT = httpx.Timeout(15.0, connect=5.0)
SHARE_RESOLUTION_SECONDS = 15.0
SYNC_LOCK_TIMEOUT_SECONDS = 30.0


@dataclass(frozen=True)
class FavoritesBackupResult:
    favorite_count: int
    saved_count: int
    cleanup_warning: str | None = None


@dataclass(frozen=True)
class SearchResult:
    id_type: str
    id_value: str
    recipe: RecipeInDb
    cleanup_warning: str | None = None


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


@dataclass(frozen=True)
class DeleteSelectionResult:
    recipes: list[Recipe]
    invalid_indices: list[int]
    missing_ids: list[str]
    to_delete_ids: list[str]
    invalid_repository_entries: list[InvalidStoredRecipe]
    expected: dict[str, RecipeInDb]


@dataclass(frozen=True)
class PaprikaExportResult:
    """``filename`` is the first written file ("" when nothing was written);
    ``filenames`` lists every file, one per recipe with ``per_recipe``.
    ``retry_count`` counts recipes an ``only_new`` run exported without their
    cover and left out of the history, so the next such run exports them again."""

    filename: str
    invalid_repository_entries: list[InvalidStoredRecipe]
    filenames: list[str] = field(default_factory=list)
    skipped_count: int = 0
    retry_count: int = 0


@dataclass(frozen=True)
class TandoorExportResult:
    filenames: list[str]
    invalid_repository_entries: list[InvalidStoredRecipe]


@dataclass(frozen=True)
class MarkdownExportResult:
    filenames: list[str]
    invalid_repository_entries: list[InvalidStoredRecipe]


def _wrap_repository_error(exc: RepositoryServiceError) -> UserFacingError:
    return UserFacingError(str(exc))


def load_kptncook_recipes_from_repository() -> RepositoryRecipesResult:
    try:
        return load_repository_recipes()
    except RepositoryServiceError as exc:
        raise _wrap_repository_error(exc) from exc


def load_recipe_from_repository_by_oid(oid: str) -> RepositoryRecipesResult:
    try:
        return load_repository_recipes(oid=oid)
    except RepositoryServiceError as exc:
        raise _wrap_repository_error(exc) from exc


def _parse_cli_recipe_id(text: str) -> RecipeIdentifier | None:
    try:
        return parse_id(text, strict_share=True)
    except MalformedRecipeShareError as exc:
        raise UserFacingError(str(exc)) from exc


def load_recipe_from_repository_by_id(id_: str) -> RepositoryRecipesResult:
    parsed = _parse_cli_recipe_id(id_)
    if parsed is None:
        raise UserFacingError("Could not parse id")
    id_type, id_value = parsed
    if id_type == "oid":
        return load_recipe_from_repository_by_oid(id_value)
    try:
        return load_repository_recipes(uid=id_value)
    except RepositoryServiceError as exc:
        raise _wrap_repository_error(exc) from exc


def _repository_id_map() -> dict[str, RecipeInDb]:
    try:
        return list_repository_ids()
    except RepositoryServiceError as exc:
        raise _wrap_repository_error(exc) from exc


def _save_repository_entries(
    recipes: list[RecipeInDb], *, expected: dict[str, RecipeInDb] | None = None
) -> int:
    try:
        return save_recipe_entries(recipes, expected=expected)
    except RepositoryServiceError as exc:
        raise _wrap_repository_error(exc) from exc


def _delete_repository_ids(
    ids: list[str], *, expected: dict[str, RecipeInDb] | None = None
) -> tuple[list[str], list[str]]:
    try:
        return delete_recipe_ids(ids, expected=expected)
    except RepositoryServiceError as exc:
        raise _wrap_repository_error(exc) from exc


INVALID_CONFIGURED_TOKEN_MESSAGE = (
    "The configured KPTNCOOK_ACCESS_TOKEN is invalid; "
    "run kptncook-access-token to replace it."
)
INVALID_LOGIN_RESPONSE_MESSAGE = "Login response did not contain a valid access token."
KPTNCOOK_CLEANUP_MESSAGE = "KptnCook client cleanup failed."


def _kptncook_client() -> KptnCookClient:
    """Build the configured client; a refused stored token is a short CLI error."""
    try:
        return KptnCookClient()
    except InvalidTokenError:
        raise UserFacingError(INVALID_CONFIGURED_TOKEN_MESSAGE) from None


@contextmanager
def _read_kptncook_client() -> Iterator[KptnCookClient]:
    client = _kptncook_client()
    try:
        yield client
    except BaseException:
        try:
            client.close()
        except Exception:
            _warn_best_effort(KPTNCOOK_CLEANUP_MESSAGE)
        raise
    else:
        try:
            client.close()
        except Exception:
            raise UserFacingError(KPTNCOOK_CLEANUP_MESSAGE) from None


def _recipe_list_shape_error(exc: ValueError) -> UserFacingError:
    # Only fixed envelope texts are shown; decoder/validation details stay hidden.
    if isinstance(exc, ResponseShapeError):
        return UserFacingError(str(exc))
    return UserFacingError("KptnCook returned an unreadable recipe list response.")


def get_today_recipes() -> list[RecipeInDb]:
    with _read_kptncook_client() as client:
        try:
            return client.list_today()
        except httpx.HTTPStatusError as exc:
            # The exception text names the request URL, which carries the kptnkey.
            raise UserFacingError(
                format_http_status_error(
                    exc.response, action="fetching today's recipes"
                )
            ) from None
        except httpx.HTTPError as exc:
            raise UserFacingError(format_request_error(exc)) from None
        except (ResponseShapeError, ValidationError) as exc:
            raise _recipe_list_shape_error(exc) from None


def save_todays_recipes() -> int:
    try:
        expected = _repository_id_map()
        recipes = get_today_recipes()
        return save_recipe_entries(recipes, expected=expected)
    except RepositoryServiceError as exc:
        raise _wrap_repository_error(exc) from exc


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
        if isinstance(exc, httpx.HTTPStatusError):
            reason = format_http_status_error(
                exc.response, action="logging in to Mealie"
            )
        elif isinstance(exc, httpx.HTTPError):
            reason = format_request_error(exc)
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
            raise MealieInventoryError(
                "Incomplete Mealie inventory: acquisition deadline exceeded"
            )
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
                raise MealieInventoryError(
                    "Incomplete Mealie inventory: acquisition deadline exceeded"
                )
            _require_detail_matches_row(recipe, detail, position)
            recipes_with_details.append(detail)
        return [r for r in recipes_with_details if r.extras.get("source") == "kptncook"]
    except MealieInventoryError as exc:
        raise UserFacingError(str(exc)) from exc


def get_kptncook_recipes_from_repository():
    return load_kptncook_recipes_from_repository().recipes


def get_recipe_from_repository_by_oid(oid: str):
    return load_recipe_from_repository_by_oid(oid=oid).recipes


def _resolve_recipe_summaries(
    client: KptnCookClient, items: Sequence[object], *, action: str
) -> list[RecipeInDb]:
    if not items:
        return []
    try:
        return client.resolve_recipe_summaries(items)
    except RecipeIdentifierError as exc:
        raise UserFacingError(str(exc)) from exc
    except httpx.HTTPStatusError as exc:
        raise UserFacingError(
            format_http_status_error(exc.response, action=action)
        ) from None
    except httpx.HTTPError as exc:
        raise UserFacingError(format_request_error(exc)) from None


def list_dailies(
    *,
    recipe_filter: str | None = None,
    zone: str | None = None,
    is_subscribed: Literal[False] | None = None,
) -> list[RecipeInDb]:
    with _read_kptncook_client() as client:
        try:
            return client.list_dailies(
                recipe_filter=recipe_filter,
                zone=zone,
                is_subscribed=is_subscribed,
            )
        except httpx.HTTPStatusError as exc:
            raise UserFacingError(
                format_http_status_error(exc.response, action="fetching dailies")
            ) from None
        except httpx.HTTPError as exc:
            raise UserFacingError(format_request_error(exc)) from None


def _require_access_token() -> None:
    settings = get_settings()
    if settings.kptncook_access_token is None:
        raise UserFacingError(
            f"Please set KPTNCOOK_ACCESS_TOKEN in your environment or {ENV_PATH}"
        )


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
            _warn_best_effort("%s", warning)


def _warn_best_effort(message: str, *args: str) -> None:
    with suppress(Exception):
        logger.warning(message, *args)


def sync_with_mealie_result() -> SyncWithMealieResult:
    """Attach ``mealie_sync_progress`` to a KeyboardInterrupt during sync."""
    client = get_mealie_client()
    result: SyncWithMealieResult | None = None
    progress = MealieSyncProgress()
    try:
        with _mealie_sync_lock() as cleanup_warnings:
            kptncook_recipes_from_mealie = get_kptncook_recipes_from_mealie(client)
            repository_result = load_kptncook_recipes_from_repository()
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
                _warn_best_effort(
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
            _warn_best_effort("%s", warning)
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


def backup_kptncook_favorites() -> FavoritesBackupResult:
    _require_access_token()
    expected = _repository_id_map()
    client = _kptncook_client()
    result = None
    try:
        try:
            favorites = client.list_favorites()
        except httpx.HTTPStatusError as exc:
            raise UserFacingError(
                format_http_status_error(
                    exc.response,
                    action="fetching favorites",
                    unavailable_on_redirect=True,
                )
            ) from None
        except httpx.HTTPError as exc:
            raise UserFacingError(format_request_error(exc)) from None
        except ValueError as exc:
            raise UserFacingError(str(exc)) from exc

        try:
            identifiers = _collect_recipe_identifiers(favorites)
        except RecipeIdentifierError as exc:
            raise UserFacingError(str(exc)) from exc
        if not identifiers:
            raise UserFacingError("Could not find any favorites")

        recipes = _resolve_recipe_summaries(
            client, identifiers, action="resolving recipes"
        )
        if len(recipes) == 0:
            raise UserFacingError("Could not find any favorites")

        saved_count = _save_repository_entries(recipes, expected=expected)
        result = FavoritesBackupResult(
            favorite_count=len(favorites),
            saved_count=saved_count,
        )
    finally:
        try:
            client.close()
        except Exception:
            if result is not None:
                result = replace(result, cleanup_warning=KPTNCOOK_CLEANUP_MESSAGE)
            _warn_best_effort(KPTNCOOK_CLEANUP_MESSAGE)
    return result


def get_kptncook_access_token() -> str:
    settings = get_settings()
    username, password = get_credentials(
        username_command=settings.kptncook_username_command,
        password_command=settings.kptncook_password_command,
    )
    if not username or not password:
        raise UserFacingError("Failed to get credentials")

    # Logging in must not depend on the (possibly invalid) stored token.
    client = KptnCookClient(
        base_url=str(settings.kptncook_api_url),
        api_key=settings.kptncook_api_key,
    )
    try:
        return client.get_access_token(username, password)
    except InvalidTokenError:
        raise UserFacingError(INVALID_LOGIN_RESPONSE_MESSAGE) from None
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 401:
            message = (
                "Login failed (HTTP 401). Check your email/password and make sure "
                "KPTNCOOK_API_KEY is set to your real API key (not a placeholder)."
            )
        else:
            message = format_http_status_error(
                exc.response, action="getting access token"
            )
        raise UserFacingError(message) from None
    except httpx.HTTPError as exc:
        raise UserFacingError(format_request_error(exc)) from None
    finally:
        try:
            client.close()
        except Exception:
            _warn_best_effort("KptnCook client cleanup failed.")


def get_discovery_screen() -> DiscoveryScreenData:
    with _read_kptncook_client() as client:
        try:
            payload = client.get_discovery_screen()
        except ResponseShapeError:
            raise UserFacingError(UNREADABLE_RESPONSE_MESSAGE) from None
        except httpx.HTTPStatusError as exc:
            raise UserFacingError(
                format_http_status_error(
                    exc.response, action="fetching discovery screen"
                )
            ) from None
        except httpx.HTTPError as exc:
            raise UserFacingError(format_request_error(exc)) from None
        try:
            return parse_discovery_screen(payload)
        except DiscoveryScreenError as exc:
            raise UserFacingError(str(exc)) from None


def get_discovery_list_recipes(
    *, list_type: str, list_id: str | None
) -> list[RecipeInDb]:
    with _read_kptncook_client() as client:
        try:
            items = client.get_discovery_list(list_type=list_type, list_id=list_id)
        except httpx.HTTPStatusError as exc:
            raise UserFacingError(
                format_http_status_error(exc.response, action="fetching discovery list")
            ) from None
        except httpx.HTTPError as exc:
            raise UserFacingError(format_request_error(exc)) from None
        except (ResponseShapeError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise _recipe_list_shape_error(exc) from None
        return _resolve_recipe_summaries(client, items, action="resolving recipes")


def list_popular_ingredients() -> list[dict[str, object]]:
    _require_access_token()
    with _read_kptncook_client() as client:
        try:
            return client.list_popular_ingredients()
        except ResponseShapeError:
            raise UserFacingError(UNREADABLE_RESPONSE_MESSAGE) from None
        except httpx.HTTPStatusError as exc:
            raise UserFacingError(
                format_http_status_error(
                    exc.response, action="fetching popular ingredients"
                )
            ) from None
        except httpx.HTTPError as exc:
            raise UserFacingError(format_request_error(exc)) from None


def get_recipes_with_ingredients(ingredient_ids: list[str]) -> list[RecipeInDb]:
    _require_access_token()
    with _read_kptncook_client() as client:
        try:
            items = client.get_recipes_with_ingredients(ingredient_ids=ingredient_ids)
        except httpx.HTTPStatusError as exc:
            raise UserFacingError(
                format_http_status_error(
                    exc.response,
                    action="fetching recipes with ingredients",
                )
            ) from None
        except httpx.HTTPError as exc:
            raise UserFacingError(format_request_error(exc)) from None
        except (ResponseShapeError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise _recipe_list_shape_error(exc) from None
        return _resolve_recipe_summaries(client, items, action="resolving recipes")


def get_onboarding_recipes(tags: list[str]) -> list[RecipeInDb]:
    with _read_kptncook_client() as client:
        try:
            items = client.get_onboarding_recipes(tags=tags)
        except httpx.HTTPStatusError as exc:
            raise UserFacingError(
                format_http_status_error(
                    exc.response, action="fetching onboarding recipes"
                )
            ) from None
        except httpx.HTTPError as exc:
            raise UserFacingError(format_request_error(exc)) from None
        except (ResponseShapeError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise _recipe_list_shape_error(exc) from None
        return _resolve_recipe_summaries(client, items, action="resolving recipes")


def delete_recipes_by_selection(
    *,
    indices: list[int],
    oids: list[str],
) -> DeleteSelectionResult:
    # Render the preview and capture the comparison records from one read.
    expected = _repository_id_map()
    repository_result = load_repository_recipes(entries=list(expected.values()))
    recipes = repository_result.recipes
    index_ids: list[str] = []
    invalid_indices: list[int] = []
    for index in indices:
        if index < 0 or index >= len(recipes):
            invalid_indices.append(index)
            continue
        index_ids.append(recipes[index].id.oid)

    requested_ids: list[str] = []
    seen_ids: set[str] = set()
    for oid in index_ids + oids:
        if oid not in seen_ids:
            seen_ids.add(oid)
            requested_ids.append(oid)

    existing_ids = set(expected)
    missing_ids = [oid for oid in requested_ids if str(oid) not in existing_ids]
    to_delete_ids = [oid for oid in requested_ids if str(oid) in existing_ids]
    return DeleteSelectionResult(
        recipes=recipes,
        invalid_indices=invalid_indices,
        missing_ids=missing_ids,
        to_delete_ids=to_delete_ids,
        invalid_repository_entries=repository_result.invalid_entries,
        expected={oid: expected[oid] for oid in to_delete_ids},
    )


def delete_repository_recipes(
    ids: list[str], *, expected: dict[str, RecipeInDb] | None = None
) -> tuple[list[str], list[str]]:
    return _delete_repository_ids(ids, expected=expected)


def search_recipe_by_id(id_: str) -> SearchResult:
    parsed = _parse_cli_recipe_id(id_)
    expected = _repository_id_map()
    if id_.startswith("https://share.kptncook.com/"):
        deadline = monotonic() + SHARE_RESOLUTION_SECONDS
        try:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise UserFacingError(
                    "Request failed: timeout while resolving share URL"
                )
            timeout = httpx.Timeout(
                min(SHARE_URL_TIMEOUT.read or remaining, remaining),
                connect=min(SHARE_URL_TIMEOUT.connect or remaining, remaining),
            )
            # Only Location is needed. Never buffer a redirect or error body,
            # and never follow a redirect to an arbitrary target.
            with httpx.stream(
                "GET", id_, timeout=timeout, follow_redirects=False
            ) as response:
                if monotonic() >= deadline:
                    raise UserFacingError(
                        "Request failed: timeout while resolving share URL"
                    )
                if response.status_code not in (301, 302):
                    raise UserFacingError(
                        f"Could not get redirect location (HTTP {response.status_code})."
                    )
                location = response.headers.get("location")
                if not location:
                    raise UserFacingError(
                        "Share URL did not include a redirect location."
                    )
                parsed = _parse_cli_recipe_id(location)
        except httpx.HTTPError as exc:
            raise UserFacingError(
                f"{format_request_error(exc)} while resolving share URL"
            ) from exc

    if parsed is None:
        raise UserFacingError("Could not parse id")

    id_type, id_value = parsed
    client = _kptncook_client()
    result: SearchResult | None = None
    try:
        try:
            recipes = client.get_by_ids([(id_type, id_value)])
        except httpx.HTTPStatusError as exc:
            raise UserFacingError(
                format_http_status_error(exc.response, action="fetching recipe")
            ) from None
        except httpx.HTTPError as exc:
            raise UserFacingError(format_request_error(exc)) from None

        if len(recipes) == 0:
            raise UserFacingError("Could not find recipe")

        recipe = recipes[0]
        _save_repository_entries([recipe], expected=expected)
        result = SearchResult(id_type=id_type, id_value=id_value, recipe=recipe)
    finally:
        try:
            client.close()
        except Exception:
            if result is not None:
                result = replace(result, cleanup_warning=KPTNCOOK_CLEANUP_MESSAGE)
            _warn_best_effort(KPTNCOOK_CLEANUP_MESSAGE)
    return result


def get_recipe_by_id(id_: str):
    found_recipes = load_recipe_from_repository_by_id(id_).recipes
    if len(found_recipes) == 0:
        raise UserFacingError("Recipe not found.")
    if len(found_recipes) > 1:
        raise UserFacingError("More than one recipe found with that ID.")
    return found_recipes


def export_recipes_to_paprika_result(
    recipe_id: str | None,
    full_size_photos: bool = False,
    *,
    per_recipe: bool = False,
    only_new: bool = False,
) -> PaprikaExportResult:
    if recipe_id and only_new:
        raise UserFacingError(
            "--only-new applies to exporting all recipes; omit it to export a "
            "selected recipe."
        )
    if only_new:
        # Hold the history for the whole run: concurrent --only-new runs never
        # export the same new recipe twice.
        with open_export_history(get_settings().root) as history:
            return _export_recipes_to_paprika(
                recipe_id, full_size_photos, per_recipe, history
            )
    return _export_recipes_to_paprika(recipe_id, full_size_photos, per_recipe, None)


def _export_recipes_to_paprika(
    recipe_id: str | None,
    full_size_photos: bool,
    per_recipe: bool,
    history: PaprikaExportHistory | None,
) -> PaprikaExportResult:
    repository_result = (
        load_recipe_from_repository_by_id(recipe_id)
        if recipe_id
        else load_kptncook_recipes_from_repository()
    )
    recipes = repository_result.recipes
    if recipe_id:
        if len(recipes) == 0:
            raise UserFacingError("Recipe not found.")
        if len(recipes) > 1:
            raise UserFacingError("More than one recipe found with that ID.")
    skipped_count = 0
    if history is not None:
        new_recipes = [recipe for recipe in recipes if recipe.id.oid not in history]
        skipped_count = len({recipe.id.oid for recipe in recipes}) - len(
            {recipe.id.oid for recipe in new_recipes}
        )
        recipes = new_recipes
        if not recipes:
            return PaprikaExportResult(
                filename="",
                invalid_repository_entries=repository_result.invalid_entries,
                skipped_count=skipped_count,
            )
    exporter = PaprikaExporter(full_size_photos=full_size_photos)

    def record_exported(identifiers: Iterable[str]) -> None:
        if history is not None:
            history.record(
                identifier
                for identifier in identifiers
                if identifier not in exporter.retryable_cover_ids
            )

    if per_recipe:
        filenames = exporter.export_per_recipe(
            recipes=recipes,
            on_published=lambda identifier: record_exported([identifier]),
        )
    else:
        filenames = [exporter.export(recipes=recipes)]
        try:
            record_exported(recipe.id.oid for recipe in recipes)
        except PaprikaHistoryError as exc:
            retry = (
                ""
                if isinstance(exc, PaprikaHistoryPublishedError)
                else " The next --only-new run exports these recipes again."
            )
            raise UserFacingError(
                f"Exported to '{filenames[0]}'. {exc}{retry}"
            ) from exc
    return PaprikaExportResult(
        filename=filenames[0] if filenames else "",
        invalid_repository_entries=repository_result.invalid_entries,
        filenames=filenames,
        skipped_count=skipped_count,
        retry_count=0 if history is None else len(exporter.retryable_cover_ids),
    )


def export_recipes_to_paprika(recipe_id: str | None) -> str:
    return export_recipes_to_paprika_result(recipe_id).filename


def export_recipes_to_tandoor_result(
    recipe_id: str | None, *, include_images: bool = True
) -> TandoorExportResult:
    repository_result = (
        load_recipe_from_repository_by_id(recipe_id)
        if recipe_id
        else load_kptncook_recipes_from_repository()
    )
    recipes = repository_result.recipes
    if recipe_id:
        if len(recipes) == 0:
            raise UserFacingError("Recipe not found.")
        if len(recipes) > 1:
            raise UserFacingError("More than one recipe found with that ID.")
    return TandoorExportResult(
        filenames=TandoorExporter(include_images=include_images).export(
            recipes=recipes
        ),
        invalid_repository_entries=repository_result.invalid_entries,
    )


def export_recipes_to_tandoor(
    recipe_id: str | None, *, include_images: bool = True
) -> list[str]:
    return export_recipes_to_tandoor_result(
        recipe_id, include_images=include_images
    ).filenames


def export_recipes_to_markdown_result(
    recipe_id: str | None, servings: int = DEFAULT_MARKDOWN_SERVINGS
) -> MarkdownExportResult:
    repository_result = (
        load_recipe_from_repository_by_id(recipe_id)
        if recipe_id
        else load_kptncook_recipes_from_repository()
    )
    recipes = repository_result.recipes
    if recipe_id:
        if len(recipes) == 0:
            raise UserFacingError("Recipe not found.")
        if len(recipes) > 1:
            raise UserFacingError("More than one recipe found with that ID.")
    try:
        paths = MarkdownExporter(servings=servings).export(recipes=recipes)
    except QuantityScaleError as exc:
        raise UserFacingError(str(exc)) from exc
    return MarkdownExportResult(
        filenames=[str(path) for path in paths],
        invalid_repository_entries=repository_result.invalid_entries,
    )


def export_recipes_to_markdown(
    recipe_id: str | None, servings: int = DEFAULT_MARKDOWN_SERVINGS
) -> list[str]:
    return export_recipes_to_markdown_result(recipe_id, servings).filenames
