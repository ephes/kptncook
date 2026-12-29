from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from time import monotonic
from typing import Literal

import httpx
from pydantic import ValidationError

from kptncook.api import (
    UNREADABLE_RESPONSE_MESSAGE,
    ResponseShapeError,
    KptnCookClient,
    MalformedRecipeShareError,
    RecipeIdentifier,
    RecipeIdentifierError,
    _collect_recipe_identifiers,
    looks_like_oid,
    parse_id,
)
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
from kptncook.models import QuantityScaleError, Recipe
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

# ``X as X`` marks names that library callers import from this module.
from kptncook.services.mealie_sync import (
    SYNC_LOCK_DIR as SYNC_LOCK_DIR,
    SYNC_LOCK_TIMEOUT_SECONDS as SYNC_LOCK_TIMEOUT_SECONDS,
    MealieSyncFailure as MealieSyncFailure,
    MealieSyncProgress as MealieSyncProgress,
    SyncWithMealieResult as SyncWithMealieResult,
    get_kptncook_recipes_from_mealie as get_kptncook_recipes_from_mealie,
    get_mealie_client as get_mealie_client,
    sync_with_mealie as sync_with_mealie,
    sync_with_mealie_result as sync_with_mealie_result,
)
from kptncook.services.repository import (
    InvalidStoredRecipe,
    RepositoryRecipesResult,
    delete_recipe_ids,
    load_repository_recipes,
    list_repository_ids,
    save_recipe_entries,
)
from kptncook.tandoor import TandoorExporter

logger = logging.getLogger(__name__)
SHARE_URL_TIMEOUT = httpx.Timeout(15.0, connect=5.0)
SHARE_RESOLUTION_SECONDS = 15.0


@dataclass(frozen=True)
class FavoritesBackupResult:
    """``missing_ids`` are favorites that KptnCook did not return and that no
    earlier run saved; ``unidentified_count`` counts favorites without a usable
    recipe ID. The backup is complete when both are empty."""

    favorite_count: int
    saved_count: int
    cleanup_warning: str | None = None
    missing_ids: list[str] = field(default_factory=list)
    unidentified_count: int = 0


@dataclass(frozen=True)
class SearchResult:
    id_type: str
    id_value: str
    recipe: RecipeInDb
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


def load_kptncook_recipes_from_repository() -> RepositoryRecipesResult:
    return load_repository_recipes()


def load_recipe_from_repository_by_oid(oid: str) -> RepositoryRecipesResult:
    return load_repository_recipes(oid=oid)


UNPARSABLE_ID_MESSAGE = (
    "Could not parse id: expected a recipe ID or a KptnCook recipe link."
)


def _parse_cli_recipe_id(text: str) -> RecipeIdentifier | None:
    try:
        return parse_id(text.strip(), strict_share=True)
    except MalformedRecipeShareError as exc:
        raise UserFacingError(str(exc)) from exc


def load_recipe_from_repository_by_id(id_: str) -> RepositoryRecipesResult:
    parsed = _parse_cli_recipe_id(id_)
    if parsed is None:
        raise UserFacingError(UNPARSABLE_ID_MESSAGE)
    id_type, id_value = parsed
    if id_type == "oid":
        return load_recipe_from_repository_by_oid(id_value)
    return load_repository_recipes(uid=id_value)


def _load_single_recipe(id_: str) -> RepositoryRecipesResult:
    result = load_recipe_from_repository_by_id(id_)
    if len(result.recipes) == 0:
        raise UserFacingError("Recipe not found.")
    if len(result.recipes) > 1:
        raise UserFacingError("More than one recipe found with that ID.")
    return result


def _load_export_recipes(recipe_id: str | None) -> RepositoryRecipesResult:
    """The selected recipe, or every stored recipe without a selection."""
    if recipe_id:
        return _load_single_recipe(recipe_id)
    return load_kptncook_recipes_from_repository()


INVALID_CONFIGURED_TOKEN_MESSAGE = (
    "The configured KPTNCOOK_ACCESS_TOKEN is invalid; "
    "run `kptncook kptncook-access-token` to replace it."
)
EXPIRED_TOKEN_HINT = (
    "The access token may have expired; "
    "run `kptncook kptncook-access-token` to get a new one."
)
INVALID_LOGIN_RESPONSE_MESSAGE = "Login response did not contain a valid access token."
KPTNCOOK_CLEANUP_MESSAGE = "KptnCook client cleanup failed."


def _kptncook_client() -> KptnCookClient:
    """Build the configured client; a refused stored token is a short CLI error."""
    try:
        return KptnCookClient()
    except InvalidTokenError:
        raise UserFacingError(INVALID_CONFIGURED_TOKEN_MESSAGE) from None


def _close_or_warn(client: KptnCookClient) -> str | None:
    """Close the client; return (and log) a warning instead of raising."""
    try:
        client.close()
    except Exception:
        with suppress(Exception):
            logger.warning(KPTNCOOK_CLEANUP_MESSAGE)
        return KPTNCOOK_CLEANUP_MESSAGE
    return None


@contextmanager
def _read_kptncook_client() -> Iterator[KptnCookClient]:
    client = _kptncook_client()
    try:
        yield client
    except BaseException:
        _close_or_warn(client)
        raise
    else:
        try:
            client.close()
        except Exception:
            raise UserFacingError(KPTNCOOK_CLEANUP_MESSAGE) from None


@contextmanager
def _kptncook_api_errors(
    action: str, *, unavailable_on_redirect: bool = False, uses_token: bool = False
) -> Iterator[None]:
    """Report failed KptnCook requests as short errors without the request URL.

    The original exception names the URL, which carries the kptnkey, so it is not
    chained: a printed traceback would show it.
    """
    try:
        yield
    except httpx.HTTPStatusError as exc:
        message = format_http_status_error(
            exc.response,
            action=action,
            unavailable_on_redirect=unavailable_on_redirect,
        )
        if uses_token and exc.response.status_code == 401:
            message = f"{message}. {EXPIRED_TOKEN_HINT}"
        raise UserFacingError(message) from None
    except httpx.HTTPError as exc:
        raise UserFacingError(format_request_error(exc)) from None


def _recipe_list_shape_error(exc: ValueError) -> UserFacingError:
    # Only fixed envelope texts are shown; decoder/validation details stay hidden.
    if isinstance(exc, ResponseShapeError):
        return UserFacingError(str(exc))
    return UserFacingError("KptnCook returned an unreadable recipe list response.")


def get_today_recipes() -> list[RecipeInDb]:
    with (
        _read_kptncook_client() as client,
        _kptncook_api_errors("fetching today's recipes"),
    ):
        try:
            return client.list_today()
        except (ResponseShapeError, ValidationError) as exc:
            raise _recipe_list_shape_error(exc) from None


def save_todays_recipes() -> int:
    expected = list_repository_ids()
    recipes = get_today_recipes()
    return save_recipe_entries(recipes, expected=expected)


def get_kptncook_recipes_from_repository():
    return load_kptncook_recipes_from_repository().recipes


def get_recipe_from_repository_by_oid(oid: str):
    return load_recipe_from_repository_by_oid(oid=oid).recipes


def _resolve_recipe_summaries(
    client: KptnCookClient, items: Sequence[object], *, action: str
) -> list[RecipeInDb]:
    if not items:
        return []
    with _kptncook_api_errors(action):
        try:
            return client.resolve_recipe_summaries(items)
        except RecipeIdentifierError as exc:
            raise UserFacingError(str(exc)) from exc


def _fetch_and_resolve_summaries(
    fetch: Callable[[KptnCookClient], Sequence[object]],
    *,
    action: str,
    uses_token: bool = False,
) -> list[RecipeInDb]:
    """Fetch a list of recipe summaries and resolve it into full recipes."""
    with _read_kptncook_client() as client:
        with _kptncook_api_errors(action, uses_token=uses_token):
            try:
                items = fetch(client)
            except (
                ResponseShapeError,
                json.JSONDecodeError,
                UnicodeDecodeError,
            ) as exc:
                raise _recipe_list_shape_error(exc) from None
        return _resolve_recipe_summaries(client, items, action="resolving recipes")


def list_dailies(
    *,
    recipe_filter: str | None = None,
    zone: str | None = None,
    is_subscribed: Literal[False] | None = None,
) -> list[RecipeInDb]:
    with _read_kptncook_client() as client, _kptncook_api_errors("fetching dailies"):
        return client.list_dailies(
            recipe_filter=recipe_filter,
            zone=zone,
            is_subscribed=is_subscribed,
        )


def _require_access_token() -> None:
    settings = get_settings()
    if settings.kptncook_access_token is None:
        raise UserFacingError(
            f"Please set KPTNCOOK_ACCESS_TOKEN in your environment or {ENV_PATH}. "
            "Run `kptncook kptncook-access-token` to fetch and save it."
        )


def _missing_favorite_ids(
    identifiers: Sequence[RecipeIdentifier], recipes: Iterable[RecipeInDb]
) -> list[str]:
    """IDs that match neither the OID nor the UID of any of the recipes."""

    def comparable(value: str) -> str:
        # OIDs are hexadecimal, so only their case carries no meaning.
        return value.lower() if looks_like_oid(value) else value

    present: set[str] = set()
    for recipe in recipes:
        present.add(comparable(recipe.id))
        uid = recipe.data.get("uid")
        if isinstance(uid, str):
            present.add(uid)
    return [value for _, value in identifiers if comparable(value) not in present]


def backup_kptncook_favorites() -> FavoritesBackupResult:
    _require_access_token()
    expected = list_repository_ids()
    client = _kptncook_client()
    try:
        with _kptncook_api_errors(
            "fetching favorites", unavailable_on_redirect=True, uses_token=True
        ):
            try:
                favorites = client.list_favorites()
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

        saved_count = save_recipe_entries(recipes, expected=expected)
    finally:
        cleanup_warning = _close_or_warn(client)
    return FavoritesBackupResult(
        favorite_count=len(favorites),
        saved_count=saved_count,
        cleanup_warning=cleanup_warning,
        missing_ids=_missing_favorite_ids(identifiers, [*expected.values(), *recipes]),
        unidentified_count=sum(
            not _collect_recipe_identifiers([favorite]) for favorite in favorites
        ),
    )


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
        with _kptncook_api_errors("getting access token"):
            try:
                return client.get_access_token(username, password)
            except InvalidTokenError:
                raise UserFacingError(INVALID_LOGIN_RESPONSE_MESSAGE) from None
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 401:
                    raise
                raise UserFacingError(
                    "Login failed (HTTP 401). Check your email/password and make sure "
                    "KPTNCOOK_API_KEY is set to your real API key (not a placeholder)."
                ) from None
    finally:
        _close_or_warn(client)


def get_discovery_screen() -> DiscoveryScreenData:
    with _read_kptncook_client() as client:
        with _kptncook_api_errors("fetching discovery screen"):
            try:
                payload = client.get_discovery_screen()
            except ResponseShapeError:
                raise UserFacingError(UNREADABLE_RESPONSE_MESSAGE) from None
        try:
            return parse_discovery_screen(payload)
        except DiscoveryScreenError as exc:
            raise UserFacingError(str(exc)) from None


def get_discovery_list_recipes(
    *, list_type: str, list_id: str | None
) -> list[RecipeInDb]:
    return _fetch_and_resolve_summaries(
        lambda client: client.get_discovery_list(list_type=list_type, list_id=list_id),
        action="fetching discovery list",
    )


def list_popular_ingredients() -> list[dict[str, object]]:
    _require_access_token()
    with (
        _read_kptncook_client() as client,
        _kptncook_api_errors("fetching popular ingredients", uses_token=True),
    ):
        try:
            return client.list_popular_ingredients()
        except ResponseShapeError:
            raise UserFacingError(UNREADABLE_RESPONSE_MESSAGE) from None


def get_recipes_with_ingredients(ingredient_ids: list[str]) -> list[RecipeInDb]:
    _require_access_token()
    return _fetch_and_resolve_summaries(
        lambda client: client.get_recipes_with_ingredients(
            ingredient_ids=ingredient_ids
        ),
        action="fetching recipes with ingredients",
        uses_token=True,
    )


def get_onboarding_recipes(tags: list[str]) -> list[RecipeInDb]:
    return _fetch_and_resolve_summaries(
        lambda client: client.get_onboarding_recipes(tags=tags),
        action="fetching onboarding recipes",
    )


def delete_recipes_by_selection(
    *,
    indices: list[int],
    oids: list[str],
) -> DeleteSelectionResult:
    # Render the preview and capture the comparison records from one read.
    expected = list_repository_ids()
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
    return delete_recipe_ids(ids, expected=expected)


def search_recipe_by_id(id_: str) -> SearchResult:
    id_ = id_.strip()
    parsed = _parse_cli_recipe_id(id_)
    expected = list_repository_ids()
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
        raise UserFacingError(UNPARSABLE_ID_MESSAGE)

    id_type, id_value = parsed
    client = _kptncook_client()
    try:
        with _kptncook_api_errors("fetching recipe"):
            recipes = client.get_by_ids([(id_type, id_value)])

        if len(recipes) == 0:
            raise UserFacingError("Could not find recipe")

        recipe = recipes[0]
        save_recipe_entries([recipe], expected=expected)
    finally:
        cleanup_warning = _close_or_warn(client)
    return SearchResult(
        id_type=id_type,
        id_value=id_value,
        recipe=recipe,
        cleanup_warning=cleanup_warning,
    )


def get_recipe_by_id(id_: str):
    return _load_single_recipe(id_).recipes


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
    repository_result = _load_export_recipes(recipe_id)
    recipes = repository_result.recipes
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
    repository_result = _load_export_recipes(recipe_id)
    recipes = repository_result.recipes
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
    repository_result = _load_export_recipes(recipe_id)
    recipes = repository_result.recipes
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
