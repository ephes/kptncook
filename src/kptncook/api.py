import re
from collections.abc import Iterator, Sequence
from datetime import date
from time import time
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpx

from .auth import InvalidTokenError, validate_token
from .config import get_settings
from .control_json import _unique_object
from .http_client import BaseHttpClient
from .models import normalize_language
from .repositories import RecipeInDb
from .recipe_admission import admit_recipes, RecipeAdmissionError
from .services.discovery import (
    normalize_discovery_list_id,
    normalize_discovery_list_type,
)

RECIPE_RESOLUTION_TIMEOUT = httpx.Timeout(120.0, connect=10.0)

RecipeIdentifierKind = Literal["oid", "uid"]
RecipeIdentifier = tuple[RecipeIdentifierKind, str]
MAX_IDENTIFIER_WRAPPER_DEPTH = 16


class RecipeIdentifierError(ValueError):
    """An identifier wrapper exceeded the supported structural limits."""


def ids_to_payload(ids: list[RecipeIdentifier]) -> list[dict]:
    """
    Convert a list of (type, id) tuples to a list of dicts that
    can be used as payload for the kptncook api.
    """
    payload = []
    for id_type, id_value in ids:
        if id_type == "oid":
            payload.append({"identifier": id_value})
        elif id_type == "uid":
            payload.append({"uid": id_value})
    return payload


def _coerce_recipe_identifier(
    value: object, *, _depth: int = 0, _ancestors: frozenset[int] = frozenset()
) -> RecipeIdentifier | None:
    if isinstance(value, tuple) and len(value) == 2:
        id_type, id_value = value
        if id_type in ("oid", "uid") and isinstance(id_value, str) and id_value.strip():
            return id_type, id_value
    if isinstance(value, dict):
        if _depth >= MAX_IDENTIFIER_WRAPPER_DEPTH or id(value) in _ancestors:
            raise RecipeIdentifierError(
                "Recipe identifier wrapper is cyclic or exceeds 16 levels"
            )
        ancestors = _ancestors | {id(value)}

        def nested_identifier(child: object) -> RecipeIdentifier | None:
            return _coerce_recipe_identifier(
                child, _depth=_depth + 1, _ancestors=ancestors
            )

        explicit_aliases: tuple[tuple[str, RecipeIdentifierKind], ...] = (
            ("identifier", "oid"),
            ("uid", "uid"),
        )
        for field, kind in explicit_aliases:
            explicit = value.get(field)
            if isinstance(explicit, str):
                try:
                    parsed = parse_id(explicit, strict_share=True)
                except MalformedRecipeShareError:
                    continue
                if explicit.strip():
                    return kind, parsed[1] if parsed is not None else explicit
            else:
                nested = nested_identifier(explicit)
                if nested is not None:
                    return kind, nested[1]
        for key in ("_id", "id", "recipeId", "recipe_id"):
            if key in value:
                nested = nested_identifier(value.get(key))
                if nested is not None:
                    return nested
        for key in ("$oid", "oid"):
            if key in value:
                nested = nested_identifier(value.get(key))
                if nested is not None:
                    return nested if nested[0] == "oid" else ("oid", nested[1])
        for key in ("recipe", "recipeSummary", "recipe_summary", "summary"):
            if key in value:
                nested = nested_identifier(value.get(key))
                if nested is not None:
                    return nested
    if isinstance(value, str):
        return parse_id(value)
    return None


def _collect_recipe_identifiers(items: Sequence[object]) -> list[RecipeIdentifier]:
    identifiers: list[RecipeIdentifier] = []
    seen: set[RecipeIdentifier] = set()
    for item in items:
        parsed = _coerce_recipe_identifier(item)
        if parsed is None or parsed in seen:
            continue
        identifiers.append(parsed)
        seen.add(parsed)
    return identifiers


def _extract_dailies_payload(payload: object) -> list[Any]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("recipes", "dailies", "items"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
    raise ResponseShapeError("Dailies response missing recipe list.")


UNREADABLE_RESPONSE_MESSAGE = "KptnCook returned an unreadable response."


class ResponseShapeError(ValueError):
    """An API response was refused with a fixed, value-free message."""


def _reject_constant(value: str) -> None:
    raise ValueError("Nonfinite JSON constant")


def _decode_source_json(response: httpx.Response) -> Any:
    try:
        return response.json(
            object_pairs_hook=_unique_object, parse_constant=_reject_constant
        )
    except (ValueError, RecursionError):
        raise ResponseShapeError(UNREADABLE_RESPONSE_MESSAGE) from None


def _admit_recipe_results(payload: Any) -> list[Any]:
    if not isinstance(payload, list):
        raise ResponseShapeError("Invalid recipe response list")
    try:
        admit_recipes(payload)
    except RecipeAdmissionError as exc:
        raise ResponseShapeError(str(exc)) from None
    return payload


MAX_RESPONSE_WRAPPER_DEPTH = 16
MAX_RESPONSE_WRAPPER_WORK = 4096
_FAVORITES_KEYS = ("favorites", "items", "recipes", "data", "results")
_DISCOVERY_KEYS = ("recipes", "items", "list", "data")


def _extract_wrapper_payload(
    payload: object, *, favorites: bool
) -> tuple[list[object], bool, bool]:
    """Depth-first envelope search with incremental iterators and a shared budget.

    Each frame carries its active ancestors, so shared acyclic dictionaries are
    allowed. A favorites key whose nested dictionary has no list is invalid;
    discovery skips empty nested lists when checking aliases, then searches the
    dictionaries under the remaining aliases and can continue with sibling
    wrappers.
    Lists of recipe records are leaves, not additional envelope work.
    """
    keys = _FAVORITES_KEYS if favorites else _DISCOVERY_KEYS
    # Iterator, depth, active ancestors, invalid if exhausted, allow a list leaf.
    stack: list[tuple[Iterator[object], int, frozenset[int], bool, bool]] = [
        (iter((payload,)), 0, frozenset(), False, True)
    ]
    work = 0

    def charge() -> None:
        nonlocal work
        work += 1
        if work > MAX_RESPONSE_WRAPPER_WORK:
            raise ResponseShapeError("Recipe response wrapper exceeds the work limit")

    while stack:
        children, depth, ancestors, invalid_on_empty, allow_list = stack[-1]
        try:
            node = next(children)
        except StopIteration:
            stack.pop()
            if invalid_on_empty:
                return [], True, True
            continue
        charge()
        if isinstance(node, list):
            if allow_list and (favorites or node or depth == 0):
                return node, True, False
            continue
        if not isinstance(node, dict):
            continue
        if depth >= MAX_RESPONSE_WRAPPER_DEPTH or id(node) in ancestors:
            raise ResponseShapeError(
                "Recipe response wrapper is cyclic or exceeds 16 levels"
            )
        active = ancestors | {id(node)}
        handled = False
        alias_wrappers: list[object] = []
        for key in keys:
            charge()
            if key not in node:
                continue
            value = node[key]
            if isinstance(value, list):
                if favorites or value or depth == 0:
                    return value, True, False
                handled = True
                continue
            if favorites:
                if not isinstance(value, dict):
                    return [], True, True
                stack.append((iter((value,)), depth + 1, active, True, True))
                handled = True
                break
            if isinstance(value, dict):
                alias_wrappers.append(value)
        if not handled:
            stack.append((iter(node.values()), depth + 1, active, False, False))
        elif not favorites and alias_wrappers:
            # An empty nested alias list still lets later dictionary aliases
            # supply recipes; other non-alias values stay unsearched.
            stack.append((iter(alias_wrappers), depth + 1, active, False, False))
    return [], False, False


def _extract_discovery_list_payload(payload: object) -> list[object]:
    return _extract_wrapper_payload(payload, favorites=False)[0]


def _extract_favorites_payload(payload: object) -> tuple[list[object], bool, bool]:
    return _extract_wrapper_payload(payload, favorites=True)


class KptnCookClient(BaseHttpClient):
    """
    Client for the kptncook api.
    """

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        access_token: str | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        current_settings = None
        if base_url is None or api_key is None:
            current_settings = get_settings()
        if base_url is None:
            assert current_settings is not None
            base_url = str(current_settings.kptncook_api_url)
        if api_key is None:
            assert current_settings is not None
            api_key = current_settings.kptncook_api_key
        if access_token is None and current_settings is not None:
            access_token = current_settings.kptncook_access_token
        headers = {
            "content-type": "application/json",
            "Accept": "application/vnd.kptncook.mobile-v8+json",
            "User-Agent": "Platform/Android/12.0.1 App/7.10.1",
            "hasIngredients": "yes",
        }
        if access_token is not None:
            headers["Token"] = validate_token(access_token)
        super().__init__(str(base_url), headers=headers, client=client)
        self.api_key = api_key

    @property
    def logged_in(self):
        return "Token" in self.headers

    def _standard_query_params(
        self,
        *,
        lang: str | None = None,
        store: str | None = None,
        preferences: str | None = None,
    ) -> dict[str, str]:
        if lang is None or store is None or preferences is None:
            current_settings = get_settings()
            if lang is None:
                lang = current_settings.kptncook_lang
            if store is None:
                store = current_settings.kptncook_store
            if preferences is None:
                preferences = current_settings.kptncook_preferences
        params = {"kptnkey": str(self.api_key)}
        if lang is not None:
            params["lang"] = str(lang)
        if store is not None:
            params["store"] = str(store)
        if preferences is not None:
            params["preferences"] = str(preferences)
        return params

    def _recipe_query(self) -> str:
        """Query for full recipes, which the API sends in one language only.

        Without a supported ``lang`` it answers in German, whatever the path says.
        """
        lang = normalize_language(get_settings().kptncook_lang)
        return f"kptnkey={self.api_key}&lang={lang}"

    def list_today(self) -> list[RecipeInDb]:
        """
        Get all recipes for today from kptncook api.
        """
        time_str = str(time())
        response = self.get(f"recipes/de/{time_str}?{self._recipe_query()}")
        response.raise_for_status()
        recipes = []
        today = date.today()
        for data in _admit_recipe_results(_decode_source_json(response)):
            recipes.append(RecipeInDb(date=today, data=data))
        return recipes

    def list_dailies(
        self,
        *,
        recipe_filter: str | None = None,
        zone: str | None = None,
        is_subscribed: Literal[False] | None = None,
        lang: str | None = None,
        store: str | None = None,
        preferences: str | None = None,
    ) -> list[RecipeInDb]:
        """
        Get daily recipes from kptncook api.

        ``is_subscribed=False`` sends ``isSubscribed=false``, as the free app
        does. ``None`` omits the parameter. Claiming a subscription
        (``True``) is not supported.
        """
        if is_subscribed is not None and is_subscribed is not False:
            raise ValueError(
                "is_subscribed only accepts False or None; "
                "claiming a subscription is not supported"
            )
        params = self._standard_query_params(
            lang=lang, store=store, preferences=preferences
        )
        if recipe_filter is not None:
            params["recipeFilter"] = recipe_filter
        if zone is not None:
            params["zone"] = zone
        if is_subscribed is False:
            params["isSubscribed"] = "false"
        response = self.get("/dailies", params=params)
        response.raise_for_status()
        payload = _extract_dailies_payload(_decode_source_json(response))
        _admit_recipe_results(payload)
        if any(not isinstance(item, dict) for item in payload):
            raise ResponseShapeError("Dailies response contains a non-object recipe.")
        today = date.today()
        return [RecipeInDb(date=today, data=data) for data in payload]

    def get_access_token(self, username: str, password: str) -> str:
        """
        Get access token for kptncook api.
        """
        headers = self.headers.copy()
        headers["kptnkey"] = str(self.api_key)
        response = self.post(
            "/auth/login",
            json={"email": username, "password": password},
            headers=headers,
        )
        response.raise_for_status()
        try:
            token_data = _decode_source_json(response)
            return validate_token(
                token_data.get("accessToken") if isinstance(token_data, dict) else None
            )
        except ValueError:
            raise InvalidTokenError("Invalid authentication response") from None

    def list_favorites(self) -> list[object]:
        """
        Get a list of favorite recipes.
        """
        params = self._standard_query_params()
        response = self.get("/accounts/me/favorites", params=params)
        response.raise_for_status()
        payload = _decode_source_json(response)
        favorites, found, invalid = _extract_favorites_payload(payload)
        if found and not invalid:
            return favorites
        if invalid:
            raise ValueError("Favorites response did not contain a list of favorites.")
        raise ValueError("Favorites response missing favorites list.")

    def get_by_ids(self, ids: list[RecipeIdentifier]) -> list[RecipeInDb]:
        """
        Get recipes from a list of ids.
        """
        return self.resolve_recipe_summaries(ids)

    def resolve_recipe_summaries(self, items: Sequence[object]) -> list[RecipeInDb]:
        """
        Resolve recipe summary payloads or identifiers into full recipes.
        """
        identifiers = _collect_recipe_identifiers(items)
        if not identifiers:
            return []
        payload = ids_to_payload(identifiers)
        if not payload:
            return []
        response = self.post(
            f"/recipes/search?{self._recipe_query()}",
            json=payload,
            # Favorites backup can resolve large batches, so allow a longer read timeout
            # without leaving the CLI hanging indefinitely.
            timeout=RECIPE_RESOLUTION_TIMEOUT,
        )
        response.raise_for_status()
        results = _decode_source_json(response)
        if results is None:
            results = []
        results = _admit_recipe_results(results)
        today = date.today()
        return [RecipeInDb(date=today, data=data) for data in results]

    def get_discovery_screen(
        self,
        *,
        lang: str | None = None,
        store: str | None = None,
        preferences: str | None = None,
        version: int = 2,
    ) -> dict[str, Any] | list[Any]:
        """
        Get discovery screen payload from kptncook api.
        """
        params = self._standard_query_params(
            lang=lang, store=store, preferences=preferences
        )
        params["v"] = str(version)
        response = self.get("discovery/screen", params=params)
        response.raise_for_status()
        return _decode_source_json(response)

    def get_discovery_list(
        self,
        *,
        list_type: str,
        list_id: str | None = None,
        lang: str | None = None,
        store: str | None = None,
        preferences: str | None = None,
    ) -> list[object]:
        """
        Get discovery list summary entries from kptncook api.
        """
        list_type = normalize_discovery_list_type(list_type)
        list_id = normalize_discovery_list_id(list_id)
        params = self._standard_query_params(
            lang=lang, store=store, preferences=preferences
        )
        if list_type in ("latest", "recommended"):
            path = f"discovery/list/{list_type}"
        else:
            if list_id is None:
                raise ValueError("list_id is required for curated or automated lists")
            path = f"discovery/list/{list_type}/{quote(list_id, safe='')}"
        response = self.get(path, params=params)
        response.raise_for_status()
        return _extract_discovery_list_payload(_decode_source_json(response))

    def get_onboarding_recipes(
        self,
        *,
        tags: list[str],
        lang: str | None = None,
        store: str | None = None,
        preferences: str | None = None,
    ) -> list[object]:
        """
        Get onboarding recipe summary entries from kptncook api.
        """
        if not tags:
            return []
        params = self._standard_query_params(
            lang=lang, store=store, preferences=preferences
        )
        response = self.post(
            "recipes/onboarding",
            params=params,
            json={"tags": tags},
        )
        response.raise_for_status()
        return _extract_discovery_list_payload(_decode_source_json(response))

    def list_popular_ingredients(
        self,
        *,
        lang: str | None = None,
        store: str | None = None,
    ) -> list[dict[str, Any]]:
        """
        Get popular ingredients from kptncook api.
        """
        if not self.logged_in:
            raise RuntimeError("Token required for /ingredients/popular")
        params = self._standard_query_params(lang=lang, store=store)
        response = self.get("ingredients/popular", params=params)
        response.raise_for_status()
        payload = _decode_source_json(response)
        if isinstance(payload, dict):
            for key in ("ingredients", "items", "data"):
                value = payload.get(key)
                if isinstance(value, list):
                    payload = value
                    break
        if not isinstance(payload, list) or any(
            not isinstance(item, dict) for item in payload
        ):
            raise ResponseShapeError(UNREADABLE_RESPONSE_MESSAGE)
        return payload

    def get_recipes_with_ingredients(
        self,
        *,
        ingredient_ids: list[str],
        lang: str | None = None,
        store: str | None = None,
        preferences: str | None = None,
    ) -> list[object]:
        """
        Get recipe summaries that match ingredient ids.
        """
        if not ingredient_ids:
            return []
        params = self._standard_query_params(
            lang=lang, store=store, preferences=preferences
        )
        response = self.post(
            "recipes/withIngredients",
            params=params,
            json={"ingredientIds": ingredient_ids},
        )
        response.raise_for_status()
        return _extract_discovery_list_payload(_decode_source_json(response))


def looks_like_uid(token: str) -> bool:
    correct_len = len(token) == 8 or len(token) == 7
    is_alnum = token.isalnum()
    return correct_len and is_alnum


def looks_like_oid(token: str) -> bool:
    return re.fullmatch(r"[0-9a-fA-F]{24}", token) is not None


_RECIPE_SHARE_PATHS = {
    "mobile.kptncook.com": re.compile(r"/(?:recipe/pinterest/(?:[^/]+/)?)?([^/]+)/?"),
    "share.kptncook.com": re.compile(r"/(?:[^/]+/)?([^/]+)/?"),
    # The web page the other two redirect to: /de/recipes/<title>/<uid>
    "app.kptncook.com": re.compile(r"/(?:[^/]+/)?recipes/(?:[^/]+/)?([^/]+)/?"),
}


class MalformedRecipeShareError(ValueError):
    """A recognized share route has an invalid recipe identifier."""


def _recipe_share_leaf(text: str) -> str | None:
    try:
        url = urlsplit(text)
    except ValueError:
        return None
    route = _RECIPE_SHARE_PATHS.get(url.hostname or "")
    if url.scheme not in ("http", "https") or route is None:
        return None
    match = route.fullmatch(url.path)
    return match[1] if match is not None else None


def parse_id(text: str, *, strict_share: bool = False) -> RecipeIdentifier | None:
    """Parse a recipe ID, optionally raising on malformed known share routes."""
    leaf = _recipe_share_leaf(text)
    if leaf is not None:
        if looks_like_uid(leaf):
            return "uid", leaf
        if looks_like_oid(leaf):
            return "oid", leaf
        if strict_share:
            raise MalformedRecipeShareError("Malformed recipe share URL.")
        return None
    try:
        uid = next(part for part in re.split(r"[/?#]", text) if looks_like_uid(part))
        return "uid", uid
    except StopIteration:
        pass
    try:
        oid = next(part for part in re.split(r"[\s,/?#]", text) if looks_like_oid(part))
        return "oid", oid
    except StopIteration:
        pass
    return None
