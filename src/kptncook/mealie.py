"""Mealie API client: login, inventory, import of recipes and their images."""

import io
import json
import logging
import math
import re
from contextlib import suppress
from copy import deepcopy
from getpass import getpass
from pathlib import Path
from time import monotonic
from typing import Any
from urllib.parse import quote
from zipfile import ZIP_DEFLATED, ZipFile

import httpx
from pydantic import UUID4, TypeAdapter, ValidationError

from .auth import validate_token
from .control_json import decode_control_json
from .http_client import BaseHttpClient
from .image_download import detect_image_extension, download_image
from .image_origin import is_allowed_image_url

# ``X as X`` marks names that scripts and notebooks import from this module.
from .mealie_conversion import (
    kptncook_to_mealie as kptncook_to_mealie,
    kptncook_to_mealie_ingredients as kptncook_to_mealie_ingredients,
    kptncook_to_mealie_steps as kptncook_to_mealie_steps,
    kptncook_to_mealie_tags as kptncook_to_mealie_tags,
)
from .mealie_models import (
    IngredientReference as IngredientReference,
    MealieModel as MealieModel,
    NameIsIdModel,
    Nutrition as Nutrition,
    Recipe,
    RecipeAsset as RecipeAsset,
    RecipeCategory as RecipeCategory,
    RecipeFood as RecipeFood,
    RecipeIngredient as RecipeIngredient,
    RecipeNote as RecipeNote,
    RecipeSettings as RecipeSettings,
    RecipeStep,
    RecipeSummary as RecipeSummary,
    RecipeTag as RecipeTag,
    RecipeTool as RecipeTool,
    RecipeUnit as RecipeUnit,
    RecipeWithImage,
    UnitFoodBase as UnitFoodBase,
)
from .mealie_organizers import (
    FOODS,
    TAGS,
    UNITS,
    MealieOrganizerAmbiguityError as MealieOrganizerAmbiguityError,
    MealieOrganizerCreateError,
    MealieOrganizers,
    OrganizerKind,
)
from .mealie_step_images import (
    recipe_instructions,
    step_image_src,
    step_images_acknowledged,
    step_text_with_image,
    steps_match_source,
)
from .models import Image

logger = logging.getLogger(__name__)

# Kept for library callers.
ORGANIZER_LABELS = {kind.endpoint: kind.label for kind in (UNITS, FOODS, TAGS)}

MAX_INVENTORY_PAGES = 1000
MAX_INVENTORY_ITEMS = 50_000
MAX_INVENTORY_PAGE_BYTES = 8 * 1024 * 1024
MAX_INVENTORY_BYTES = 64 * 1024 * 1024
DEFAULT_INVENTORY_TIMEOUT_SECONDS = 120.0


def _recipe_path(slug: str) -> str:
    """Build one authenticated route from a supported, unambiguous slug."""
    if (
        not isinstance(slug, str)
        or not slug
        or not all(char.isalnum() or char in "-_" for char in slug)
    ):
        raise ValueError("Invalid Mealie recipe slug")
    return f"/recipes/{quote(slug, safe='-_')}"


def _require_recipe_identity(
    payload: object, slug: str, recipe_id: UUID4 | None = None
) -> None:
    if isinstance(payload, dict):
        actual_slug = payload.get("slug")
        if not isinstance(actual_slug, str):
            raise ValueError("Invalid Mealie recipe slug")
        _recipe_path(actual_slug)
        try:
            actual_id = TypeAdapter(UUID4).validate_python(payload.get("id"))
        except ValidationError:
            actual_id = None
        if (
            payload.get("slug") == slug
            and actual_id is not None
            and (recipe_id is None or actual_id == recipe_id)
        ):
            return
    raise ValueError(
        "Mealie recipe identity does not match requested slug/ID; "
        "the import may have completed. Reconcile inventory before retrying."
    )


def _warn_media(message: str, *args: str) -> None:
    with suppress(Exception):
        logger.warning(message, *args)


class _UnsupportedStepImageFormat(ValueError):
    """The download has no supported image signature."""


def _media_failure_reason(exc: BaseException) -> str:
    """A log-safe reason for an optional media failure (never the URL)."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, _UnsupportedStepImageFormat):
        return "unsupported image format"
    return type(exc).__name__


class MealieInventoryError(ValueError):
    """An incomplete inventory must not be used to decide remote writes."""


class MealieInventoryDeadlineError(MealieInventoryError):
    """The shared acquisition time has expired."""

    def __init__(self) -> None:
        super().__init__(
            "Incomplete Mealie inventory: reading all recipes took too long; "
            "raise MEALIE_INVENTORY_TIMEOUT_SECONDS and run the sync again"
        )


def _inventory_time_remaining(deadline: float) -> float:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise MealieInventoryDeadlineError()
    return remaining


class MealieApiClient(BaseHttpClient):
    def __init__(
        self,
        base_url: str,
        *,
        client: httpx.Client | None = None,
        inventory_timeout: float = DEFAULT_INVENTORY_TIMEOUT_SECONDS,
    ) -> None:
        if (
            isinstance(inventory_timeout, bool)
            or not math.isfinite(inventory_timeout)
            or not 0 < inventory_timeout <= 86_400
        ):
            raise ValueError(
                "Mealie inventory timeout must be finite, positive and at most 86400 seconds"
            )
        self.inventory_timeout = float(inventory_timeout)
        super().__init__(str(base_url), client=client)
        self._archive_endpoint: str | None = None
        # Existing units, foods and tags for one sync on this client. Cleared on
        # login, token change and close.
        self._organizers = MealieOrganizers(
            lambda endpoint_name: self._get_all_items(endpoint_name),
            lambda kind, item: self._create_item(kind, item),
        )

    @property
    def logged_in(self):
        return "authorization" in self.headers

    def fetch_api_token(self, username, password):
        login_data = {"username": username, "password": password}
        r = self.post("/auth/token", data=login_data, timeout=60)
        r.raise_for_status()
        try:
            payload = decode_control_json(r)
        except ValueError:
            raise ValueError(
                "Invalid Mealie login response; check that MEALIE_URL ends in /api"
            ) from None
        token = payload.get("access_token") if isinstance(payload, dict) else None
        try:
            return validate_token(token)
        except ValueError:
            raise ValueError("Invalid Mealie login response") from None

    def login(self, username: str = "admin", password: str = ""):
        if password == "":
            password = getpass()
        access_token = self.fetch_api_token(username, password)
        self.headers["authorization"] = f"Bearer {validate_token(access_token)}"
        self.clear_organizer_cache()

    def login_with_token(self, token: str):
        self.headers["authorization"] = f"Bearer {validate_token(token)}"
        self.clear_organizer_cache()

    def clear_organizer_cache(self) -> None:
        """Forget cached units/foods/tags so the next lookup rereads Mealie."""
        self._organizers.clear()

    def close(self) -> None:
        self.clear_organizer_cache()
        super().close()

    def upload_asset(self, recipe_slug, image: Image):
        asset_path = _recipe_path(recipe_slug) + "/assets"
        image_bytes = download_image(image.url, follow_redirects=True)
        extension = detect_image_extension(image_bytes)
        if extension is None:
            raise _UnsupportedStepImageFormat("Unsupported step image format")

        stem = Path(image.name).stem or "step"
        data = {
            "name": stem,
            "icon": "mdi-file-image",
            "extension": extension,
        }
        r = self.post(
            asset_path, data=data, files={"file": (f"{stem}.{extension}", image_bytes)}
        )
        r.raise_for_status()

        return decode_control_json(r)

    def _scrape_image_for_recipe(self, recipe, slug):
        """Set the recipe cover from ``recipe.image_url``.

        The image is downloaded here, through the origin-checked downloader that
        also checks every redirect, and uploaded as bytes. Mealie is never asked
        to fetch the keyed URL itself, because its scraper follows redirects
        without that check.
        """
        if not recipe.image_url:
            return
        image_path = _recipe_path(slug) + "/image"
        if not is_allowed_image_url(recipe.image_url):
            _warn_media("Skipping cover image: not on an allowed image host")
            return
        image_bytes = download_image(recipe.image_url, follow_redirects=True)
        extension = detect_image_extension(image_bytes)
        if extension is None:
            _warn_media("Skipping cover image: unsupported image format")
            return
        r = self.put(
            image_path,
            files={"image": (f"cover.{extension}", image_bytes)},
            data={"extension": extension},
        )
        r.raise_for_status()

    def _read_inventory_response(
        self, path: str, *, byte_limit: int, deadline: float
    ) -> tuple[Any, int]:
        body = bytearray()
        remaining = _inventory_time_remaining(deadline)
        try:
            with self.stream(
                "GET",
                path,
                headers={"Accept-Encoding": "identity"},
                timeout=httpx.Timeout(
                    min(30.0, remaining), connect=min(10.0, remaining)
                ),
            ) as response:
                remaining = _inventory_time_remaining(deadline)
                response.raise_for_status()
                # Apply a byte limit before decoding.
                if (
                    response.headers.get("content-encoding", "identity").strip().lower()
                    != "identity"
                ):
                    raise MealieInventoryError(
                        "Invalid Mealie inventory: unsupported content encoding"
                    )
                # Headers may have used part of the initial read allowance. The
                # transport can sample the read timeout when body iteration begins.
                response.request.extensions["timeout"]["read"] = min(30.0, remaining)
                for chunk in response.iter_bytes():
                    _inventory_time_remaining(deadline)
                    if len(body) + len(chunk) > byte_limit:
                        raise MealieInventoryError(
                            "Incomplete Mealie inventory: response byte budget exceeded"
                        )
                    body.extend(chunk)
        except httpx.TimeoutException:
            _inventory_time_remaining(deadline)
            raise
        _inventory_time_remaining(deadline)
        try:
            return decode_control_json(body), len(body)
        except ValueError:
            raise MealieInventoryError(
                "Invalid Mealie inventory: expected JSON; "
                "check that MEALIE_URL ends in /api"
            ) from None

    @staticmethod
    def _validate_page(payload):
        if not isinstance(payload, dict):
            raise MealieInventoryError(
                "Invalid Mealie inventory: expected a page object"
            )
        items = payload.get("items")
        total_pages = payload.get("total_pages")
        if not isinstance(items, list) or any(
            not isinstance(item, dict) for item in items
        ):
            raise MealieInventoryError(
                "Invalid Mealie inventory: expected a list of objects"
            )
        if type(total_pages) is not int or not 0 <= total_pages <= MAX_INVENTORY_PAGES:
            raise MealieInventoryError(
                "Invalid Mealie inventory: page count outside the supported budget"
            )
        if total_pages == 0 and items:
            raise MealieInventoryError(
                "Invalid Mealie inventory: items with zero pages"
            )
        return items, total_pages

    def _get_all_items(
        self, endpoint_name: str, *, deadline: float | None = None
    ) -> list[dict[str, Any]]:
        all_items: list[dict[str, Any]] = []
        seen = set()
        total_pages = None
        total = None
        page_num = 1
        remaining_bytes = MAX_INVENTORY_BYTES
        if deadline is None:
            deadline = monotonic() + self.inventory_timeout
        while total_pages is None or page_num <= total_pages:
            payload, page_bytes = self._read_inventory_response(
                f"/{endpoint_name}?page={page_num}&perPage=50",
                byte_limit=min(MAX_INVENTORY_PAGE_BYTES, remaining_bytes),
                deadline=deadline,
            )
            remaining_bytes -= page_bytes
            items, pages = self._validate_page(payload)
            if total_pages is None:
                total_pages = pages
                total = payload.get("total")
            if pages != total_pages or payload.get("total") != total:
                raise MealieInventoryError(
                    "Incomplete Mealie inventory: pagination totals changed"
                )
            if "page" in payload and (
                type(payload["page"]) is not int or payload["page"] != page_num
            ):
                raise MealieInventoryError(
                    "Incomplete Mealie inventory: unexpected page number"
                )
            if total is not None and (
                type(total) is not int or not 0 <= total <= MAX_INVENTORY_ITEMS
            ):
                raise MealieInventoryError(
                    "Invalid Mealie inventory: item total outside the supported budget"
                )
            if not items and total_pages > 1:
                raise MealieInventoryError("Incomplete Mealie inventory: empty page")
            if len(all_items) + len(items) > MAX_INVENTORY_ITEMS:
                raise MealieInventoryError(
                    "Incomplete Mealie inventory: item budget exceeded"
                )
            for item in items:
                # IDs catch repeated entities even if their presentation changes.
                identity = next(
                    (
                        (key, str(item[key]))
                        for key in ("id", "slug", "name")
                        if item.get(key)
                    ),
                    None,
                )
                key = identity or ("payload", json.dumps(item, sort_keys=True))
                if key in seen:
                    raise MealieInventoryError(
                        "Incomplete Mealie inventory: repeated item"
                    )
                seen.add(key)
            all_items.extend(items)
            page_num += 1
        if total is not None and len(all_items) != total:
            raise MealieInventoryError(
                "Incomplete Mealie inventory: item total does not match"
            )
        _inventory_time_remaining(deadline)
        return all_items

    def _create_item(self, kind: OrganizerKind, item: NameIsIdModel) -> dict[str, Any]:
        r = self.post(
            f"/{kind.endpoint}",
            content=item.model_dump_json(),
            headers={"Content-Type": "application/json"},
        )
        try:
            r.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise MealieOrganizerCreateError(exc, kind.describe(item.name)) from None
        return decode_control_json(r)

    def _get_archive_endpoint(self) -> str:
        if self._archive_endpoint is None:
            response = self.get("/app/about")
            response.raise_for_status()
            version = str(decode_control_json(response)["version"])
            # Mealie 2 and 3 renamed the legacy v1 create routes.
            match = re.match(r"v?(\d+)\.", version)
            if match is None:
                # Development builds may not report a release number. Assume a
                # current Mealie; a wrong route fails without creating anything.
                logger.warning(
                    "Unrecognized Mealie version %r; using the Mealie 2+ import route",
                    version,
                )
            self._archive_endpoint = (
                "/recipes/create-from-zip"
                if match is not None and int(match.group(1)) < 2
                else "/recipes/create/zip"
            )
        return self._archive_endpoint

    def _import_recipe_archive(self, recipe: RecipeWithImage) -> dict[str, Any]:
        # Native archives use snake_case, unlike the camelCase HTTP API. Omit
        # remote identity and media: Mealie assigns ownership, IDs and collisions.
        payload = recipe.model_dump(
            mode="json",
            exclude_none=True,
            exclude={
                "id": True,
                "user_id": True,
                "group_id": True,
                "slug": True,
                "image": True,
                "image_url": True,
                "recipe_instructions": {"__all__": {"image"}},
            },
        )
        for ingredient in payload.get("recipe_ingredient", []):
            # Mealie up to at least 3.0 reads an absent quantity as 1 ("1 Salz").
            ingredient.setdefault("quantity", 0)
        archive_bytes = io.BytesIO()
        with ZipFile(archive_bytes, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("recipe.json", json.dumps(payload))
        response = self.post(
            self._get_archive_endpoint(),
            files={
                "archive": ("recipe.zip", archive_bytes.getvalue(), "application/zip")
            },
        )
        # Never retry or roll back an ambiguous import. Identity was present at
        # commit, so the next inventory pass can discover a completed recipe.
        response.raise_for_status()
        slug = decode_control_json(response)
        response = self.get(_recipe_path(slug))
        response.raise_for_status()
        stored = decode_control_json(response)
        _require_recipe_identity(stored, slug)
        return stored

    def _attach_step_images(
        self, recipe: Recipe, stored: dict[str, Any], source: RecipeWithImage
    ) -> Recipe:
        source_steps = source.recipe_instructions or []
        if not any(step.image is not None for step in source_steps):
            return recipe
        original = recipe_instructions(stored)
        if not steps_match_source(original, source_steps):
            _warn_media(
                "Skipping step images: imported instructions do not match source unambiguously"
            )
            return recipe
        instructions = deepcopy(original)
        expected_images = self._upload_step_images(recipe, instructions, source_steps)
        if not expected_images:
            return recipe
        # Mealie v1.12/v3.28 PATCH accepts no conditional revision. Re-read
        # immediately before the write; never compensate or retry a PATCH.
        response = self.get(_recipe_path(recipe.slug))
        response.raise_for_status()
        current = decode_control_json(response)
        if (
            not isinstance(current, dict)
            or any(
                current.get(key) != stored.get(key) for key in ("id", "slug", "extras")
            )
            or recipe_instructions(current) != original
        ):
            _warn_media("Skipping step images: recipe changed during asset uploads")
            return recipe
        response = self.request(
            "PATCH",
            _recipe_path(recipe.slug),
            json={"recipeInstructions": instructions},
        )
        response.raise_for_status()
        updated = decode_control_json(response)
        _require_recipe_identity(updated, recipe.slug, recipe.id)
        if updated.get("extras") != stored.get("extras"):
            raise ValueError("Mealie step-image response changed recipe identity")
        if not step_images_acknowledged(updated, original, expected_images):
            _warn_media(
                "Skipping step image update for recipe %s (PATCH response did not confirm attachment)",
                recipe.slug,
            )
            return recipe
        return Recipe.model_validate(updated)

    def _upload_step_images(
        self,
        recipe: Recipe,
        instructions: list[dict[str, Any]],
        source_steps: list[RecipeStep],
    ) -> list[tuple[int, str]]:
        """Upload the images and add them to the texts of ``instructions``.

        Returns the position and image URL of every changed step.
        """
        expected_images: list[tuple[int, str]] = []
        for position, (instruction, source_step) in enumerate(
            zip(instructions, source_steps)
        ):
            if source_step.image is None:
                continue
            try:
                # KptnCook reuses file names within a recipe, and Mealie before
                # 3.27 overwrites an asset of the same name.
                source_name = Path(source_step.image.name).name
                image = source_step.image.model_copy(
                    update={"name": f"step-{position + 1:02d}-{source_name}"}
                )
                filename = self.upload_asset(recipe.slug, image)["fileName"]
                # Keep server-assigned step IDs, references and other fields.
                instruction["text"] = step_text_with_image(
                    recipe.id, instruction["text"], filename
                )
                expected_images.append((position, step_image_src(recipe.id, filename)))
            except Exception as exc:
                _warn_media(
                    "Skipping step image for recipe %s (%s)",
                    recipe.slug,
                    _media_failure_reason(exc),
                )
        return expected_images

    def create_recipe(self, recipe: RecipeWithImage) -> Recipe:
        try:
            return self._create_recipe(recipe)
        except Exception:
            # A stale remote organizer can poison all later recipes. Retire the
            # inventory for the next independent recipe; never replay this import.
            self._organizers.clear()
            raise

    def _create_recipe(self, recipe: RecipeWithImage) -> Recipe:
        self._get_archive_endpoint()
        recipe = recipe.model_copy(deep=True)
        self._organizers.check_recipe(recipe)
        self._organizers.assign_ids(recipe)
        stored = self._import_recipe_archive(recipe)
        created = Recipe.model_validate(stored)
        _recipe_path(created.slug)
        for key in ("source", "kptncook_id"):
            if key in recipe.extras and created.extras.get(key) != recipe.extras[key]:
                raise ValueError(
                    f"Imported recipe {created.slug} is missing matching identity "
                    "extras; delete it in Mealie before the next sync to avoid "
                    "a duplicate"
                )
        try:
            self._scrape_image_for_recipe(recipe, created.slug)
        except Exception as exc:
            # The download error carries the keyed image URL: log no traceback,
            # message or URL, only the status or error type.
            _warn_media(
                "Skipping cover image for recipe %s (%s)",
                created.slug,
                _media_failure_reason(exc),
            )
        try:
            created = self._attach_step_images(created, stored, recipe)
        except Exception as exc:
            _warn_media(
                "Skipping step image update for recipe %s (%s)",
                created.slug,
                _media_failure_reason(exc),
            )
        return created

    @staticmethod
    def validate_recipes(recipes):
        validated_recipes = []
        for position, recipe in enumerate(recipes, start=1):
            try:
                validated = Recipe.model_validate(recipe)
            except ValidationError:
                raise MealieInventoryError(
                    f"Incomplete Mealie inventory: invalid recipe at position {position}"
                ) from None
            try:
                _recipe_path(validated.slug)
            except ValueError:
                raise MealieInventoryError(
                    f"Incomplete Mealie inventory: unreadable identity at position {position}"
                ) from None
            if validated.extras.get("source") == "kptncook" and (
                not isinstance(validated.extras.get("kptncook_id"), str)
                or not validated.extras["kptncook_id"].strip()
            ):
                raise MealieInventoryError(
                    f"Incomplete Mealie inventory: unreadable identity at position {position}"
                )
            validated_recipes.append(validated)
        return validated_recipes

    def get_all_recipes(self, *, deadline: float | None = None) -> list[Recipe]:
        """Read recipe pages under a caller-supplied absolute monotonic deadline."""
        return self.validate_recipes(self._get_all_items("recipes", deadline=deadline))

    def delete_via_slug(self, slug):
        r = self.delete(_recipe_path(slug))
        r.raise_for_status()
        return decode_control_json(r) if r.content else None

    def get_inventory_detail(self, slug: str, *, deadline: float) -> Recipe:
        payload, _ = self._read_inventory_response(
            _recipe_path(slug), byte_limit=MAX_INVENTORY_PAGE_BYTES, deadline=deadline
        )
        detail = self.validate_recipes([payload])[0]
        _inventory_time_remaining(deadline)
        return detail

    def get_via_slug(self, slug, *, timeout=httpx.USE_CLIENT_DEFAULT):
        r = self.get(_recipe_path(slug), timeout=timeout)
        r.raise_for_status()
        try:
            payload = decode_control_json(r)
        except ValueError:
            raise MealieInventoryError(
                "Invalid Mealie inventory: expected recipe JSON"
            ) from None
        return self.validate_recipes([payload])[0]
