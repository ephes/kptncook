"""Match a recipe's units, foods and tags with the ones that exist in Mealie."""

import re
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import TypeAdapter
from unidecode import unidecode

from .http_errors import extract_mealie_detail_message
from .mealie_models import NameIsIdModel, Recipe, RecipeFood, RecipeTag, RecipeUnit


def _same_name(name: str) -> str:
    return name


def _tag_key(name: str) -> str:
    """Match tags like Mealie, which allows only one tag per slug of the name."""
    slug = re.sub(r"[^a-z0-9]+", "-", unidecode(name).lower()).strip("-")
    return slug or name.casefold()


@dataclass(frozen=True)
class OrganizerKind:
    """One kind of organizer; names with the same ``key`` mean the same item."""

    endpoint: str
    label: str
    model: type[Any]
    key: Callable[[str], str] = _same_name

    def describe(self, name: str) -> str:
        shown = name if len(name) <= 80 else name[:77] + "..."
        return f"{self.label} {shown!r}"


UNITS = OrganizerKind("units", "unit", RecipeUnit)
FOODS = OrganizerKind("foods", "food", RecipeFood)
TAGS = OrganizerKind("organizers/tags", "tag", RecipeTag, _tag_key)
# The ingredient attribute that holds each kind.
INGREDIENT_KINDS = ((UNITS, "unit"), (FOODS, "food"))


class MealieOrganizerCreateError(httpx.HTTPStatusError):
    """Mealie refused to create the unit, food or tag named by ``organizer``."""

    def __init__(self, error: httpx.HTTPStatusError, organizer: str) -> None:
        super().__init__(str(error), request=error.request, response=error.response)
        self.organizer = organizer


class MealieOrganizerAmbiguityError(ValueError):
    """Several existing organizers with different IDs match one name."""


def _ingredient_organizers(recipe: Recipe, attr_name: str) -> set[Any]:
    return {
        getattr(ingredient, attr_name)
        for ingredient in recipe.recipe_ingredient
        if getattr(ingredient, attr_name) is not None
    }


class MealieOrganizers:
    """Existing organizers by name, read once and kept for one sync.

    Each kind is filled from a complete inventory (``fetch_items``), then updated
    only by validated creates (``create_item``) and explicit 409 refreshes.
    """

    def __init__(
        self,
        fetch_items: Callable[[str], list[dict[str, Any]]],
        create_item: Callable[[OrganizerKind, NameIsIdModel], dict[str, Any]],
    ) -> None:
        self._fetch_items = fetch_items
        self._create_item = create_item
        # endpoint -> key of the name -> distinct existing items
        self._index: dict[str, dict[str, list[Any]]] = {}

    def clear(self) -> None:
        self._index.clear()

    def check_recipe(self, recipe: Recipe) -> None:
        """Refuse ambiguous existing units, foods or tags before any write."""
        for kind, attr_name in INGREDIENT_KINDS:
            for item in _ingredient_organizers(recipe, attr_name):
                self._existing(kind, item.name)
        for tag in set(recipe.tags or []):
            self._existing(TAGS, tag.name)

    def assign_ids(self, recipe: Recipe) -> None:
        """Replace the recipe's organizers with Mealie's, creating missing ones."""
        for kind, attr_name in INGREDIENT_KINDS:
            by_name = self.resolve(kind, _ingredient_organizers(recipe, attr_name))
            for ingredient in recipe.recipe_ingredient:
                item = getattr(ingredient, attr_name)
                if item is not None:
                    setattr(ingredient, attr_name, by_name[item.name])
        tags = list(dict.fromkeys(recipe.tags or []))
        if tags:
            by_name = self.resolve(TAGS, tags)
            # Several source tags may share one Mealie tag; list it once.
            recipe.tags = list(dict.fromkeys(by_name[tag.name] for tag in tags))

    def resolve(
        self, kind: OrganizerKind, items: Iterable[NameIsIdModel]
    ) -> dict[str, Any]:
        """Map each requested name to its existing or newly created organizer."""
        items = list(items)
        resolved: dict[str, Any] = {}
        # Refuse ambiguity for every requested name before any create.
        for item in items:
            existing = self._existing(kind, item.name)
            if existing is not None:
                resolved[kind.key(item.name)] = existing
        for item in items:
            key = kind.key(item.name)
            if key not in resolved:
                resolved[key] = self._create(kind, item)
        return {item.name: resolved[kind.key(item.name)] for item in items}

    def _lookup(self, kind: OrganizerKind) -> dict[str, list[Any]]:
        index = self._index.get(kind.endpoint)
        if index is None:
            # Only a complete, validated inventory is cached.
            index = self._load(kind)
            self._index[kind.endpoint] = index
        return index

    def _load(self, kind: OrganizerKind) -> dict[str, list[Any]]:
        existing_items = TypeAdapter(list[kind.model]).validate_python(  # type: ignore[name-defined]
            self._fetch_items(kind.endpoint)
        )
        index: dict[str, list[Any]] = {}
        seen_ids: dict[str, set[uuid.UUID]] = {}
        for item in existing_items:
            key = kind.key(item.name)
            if item.id is not None:
                ids = seen_ids.setdefault(key, set())
                if item.id in ids:
                    continue
                ids.add(item.id)
            index.setdefault(key, []).append(item)
        return index

    def _existing(self, kind: OrganizerKind, name: str) -> Any | None:
        matches = self._lookup(kind).get(kind.key(name), [])
        if len(matches) > 1:
            raise MealieOrganizerAmbiguityError(
                f"Ambiguous existing Mealie {kind.describe(name)}: {len(matches)} "
                "entries with different IDs match. Merge or rename them in "
                "Mealie, then sync again."
            )
        if matches and matches[0].id is None:
            raise ValueError(
                f"Existing Mealie {kind.describe(name)} has no organizer ID. "
                "Check or recreate it in Mealie, then sync again."
            )
        return matches[0] if matches else None

    def _reread(self, kind: OrganizerKind, key: str) -> Any | None:
        """Read the inventory again; return the only usable match, if any.

        The new inventory stays cached even without a match, so later lookups see
        any newly revealed ambiguity.
        """
        self._index.pop(kind.endpoint, None)
        matches = self._lookup(kind).get(key, [])
        if len(matches) != 1 or matches[0].id is None:
            return None
        return matches[0]

    def _create(self, kind: OrganizerKind, item: NameIsIdModel) -> Any:
        key = kind.key(item.name)
        try:
            created = kind.model(**self._create_item(kind, item))
        except httpx.HTTPStatusError as exc:
            if (
                exc.response.status_code != 409
                or extract_mealie_detail_message(exc.response)
                != "This item already exists."
            ):
                raise
            existing = self._reread(kind, key)
            if existing is None:
                raise
            return existing
        if kind.key(created.name) != key:
            # Never substitute a different organizer for the request.
            self._index.pop(kind.endpoint, None)
            raise ValueError(
                f"Mealie created a {kind.label} with a different name than "
                "requested; the recipe was not imported"
            )
        if created.id is None:
            confirmed = self._reread(kind, key)
            if confirmed is None:
                raise ValueError(
                    "Mealie did not confirm a unique organizer ID after creation; "
                    "the recipe was not imported"
                )
            return confirmed
        self._lookup(kind)[key] = [created]
        return created
