"""
Export recipes to Tandoor.

Tandoor's default importer opens the uploaded zip and reads every entry as a zip
of its own that holds a recipe.json file and an optional image.jpg. recipe.json
follows Tandoor's ``RecipeExportSerializer`` (checked in 1.5.34, 2.3.5, 2.7.12):
ingredients exist only inside steps and need ``food``, ``unit`` and ``amount``.
"""

import json
import logging
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx

from kptncook.config import get_settings
from kptncook.export_publication import (
    BatchExportError,
    ExportBudget,
    ZipContent,
    bounded_export_filename,
    move_to_free_target,
    staging_directory,
    validate_export_batch_size,
    validate_export_id,
    write_zip,
)
from kptncook.exporter_utils import (
    asciify_string,
    get_cover,
    get_step_text,
    ingredient_name,
    recipe_source_segment,
    unit_name,
)
from kptncook.image_download import download_image
from kptncook.ingredient_groups import iter_ingredient_groups
from kptncook.models import (
    Ingredient,
    localized_fallback,
    Recipe,
    scale_quantity,
)

logger = logging.getLogger(__name__)


class TandoorExporter:
    def __init__(self, *, include_images: bool = True) -> None:
        self.include_images = include_images

    def export(self, recipes: list[Recipe]) -> list[str]:
        validate_export_batch_size(len(recipes))
        for recipe in recipes:
            recipe.validate_scaled_quantities()
            validate_export_id(recipe.id.oid)
        filenames = []
        for index, recipe in enumerate(recipes):
            try:
                filenames.append(self.export_recipe(recipe=recipe))
            except Exception as exc:
                raise BatchExportError(
                    (Path.cwd() / name for name in filenames),
                    recipe.id.oid,
                    len(recipes) - index - 1,
                    exc,
                ) from exc
        return filenames

    def export_recipe(
        self, recipe: Recipe, *, budget: ExportBudget | None = None
    ) -> str:
        budget = budget or ExportBudget()
        validate_export_id(recipe.id.oid)
        filename = self.get_export_filename(recipe=recipe)
        payload = self.get_recipe_payload(recipe=recipe)
        with staging_directory("Tandoor") as staging:
            recipe_zip = staging / "recipe"
            entries: list[tuple[str, ZipContent]] = [
                (
                    "recipe.json",
                    json.dumps(payload, ensure_ascii=False, indent=2),
                )
            ]
            if self.include_images:
                image_bytes = self.get_cover_image_bytes(recipe=recipe, budget=budget)
                if image_bytes is not None:
                    entries.append(("image.jpg", image_bytes))
            write_zip(recipe_zip, entries, budget=budget)
            zip_path = staging / filename
            write_zip(zip_path, [("recipe.zip", recipe_zip)], budget=budget)
            target = move_to_free_target(
                zip_path,
                Path.cwd(),
                stem=Path(filename).stem,
                extension=".zip",
                disambiguator=recipe.id.oid,
                budget=budget,
            )
        return target.name

    def get_export_filename(self, recipe: Recipe) -> str:
        """Return the preferred file name.

        The actual name may get the recipe id appended if a file with this
        name already exists (for example a second recipe with the same title).
        """
        title = (
            localized_fallback(
                recipe.localized_title, language=get_settings().kptncook_lang
            )
            or "kptncook-recipe"
        )
        return bounded_export_filename(asciify_string(title), ".zip")

    def get_cover_image_bytes(
        self, recipe: Recipe, *, budget: ExportBudget | None = None
    ) -> bytes | None:
        cover = get_cover(image_list=recipe.image_list)
        if cover is None:
            return None
        cover_url = recipe.get_image_url(api_key=get_settings().kptncook_api_key)
        if cover_url is None:
            return None
        try:
            return download_image(cover_url, follow_redirects=True, budget=budget)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                logger.info(
                    'Cover image for "%s" not found online any more.',
                    localized_fallback(
                        recipe.localized_title, language=get_settings().kptncook_lang
                    )
                    or "kptncook-recipe",
                )
            else:
                logger.warning(
                    "While trying to fetch the cover img a HTTP error occurred: %s",
                    exc.response.status_code,
                )
            return None
        except httpx.RequestError:
            logger.warning(
                "Skipping cover image: download failed or exceeded limits",
            )
            return None

    def get_recipe_payload(self, recipe: Recipe) -> dict[str, Any]:
        recipe.validate_scaled_quantities()
        return {
            "name": localized_fallback(
                recipe.localized_title, language=get_settings().kptncook_lang
            )
            or "",
            "description": localized_fallback(
                recipe.author_comment, language=get_settings().kptncook_lang
            )
            or "",
            "servings": recipe.servings,
            "source_url": self.get_source_url(recipe=recipe),
            "working_time": recipe.preparation_time,
            # Tandoor has no "unknown" and refuses a recipe with null here.
            "waiting_time": recipe.cooking_time or 0,
            # Otherwise Tandoor takes the recipe for a link to an external file.
            "internal": True,
            "keywords": self.get_keywords(recipe=recipe),
            "steps": self.get_steps(recipe=recipe),
        }

    def get_source_url(self, recipe: Recipe) -> str:
        return (
            "https://mobile.kptncook.com/recipe/pinterest/"
            f"{recipe_source_segment(recipe)}"
        )

    def get_keywords(self, recipe: Recipe) -> list[dict[str, str]]:
        names = ["kptncook", *(recipe.active_tags or [])]
        if recipe.rtype:
            names.append(recipe.rtype)
        return [{"name": name} for name in dict.fromkeys(names)]

    def get_steps(self, recipe: Recipe) -> list[dict[str, Any]]:
        """All ingredients go to the first step, usually "Alles parat?".

        Tandoor adds up the ingredients of all steps for its overview and the
        shopping list, so repeating KptnCook's amounts per step would double them.
        """
        steps: list[dict[str, Any]] = [
            {
                "instruction": get_step_text(
                    step, language=get_settings().kptncook_lang, markup=True
                ),
                "ingredients": [],
            }
            for step in recipe.steps
        ]
        ingredients = self.get_ingredients(recipe=recipe)
        if ingredients and not steps:
            steps.append({"instruction": "", "ingredients": []})
        if steps:
            steps[0]["ingredients"] = ingredients
        for collection in (steps, ingredients):
            for order, item in enumerate(collection):
                item["order"] = order
        return steps

    def get_ingredients(self, recipe: Recipe) -> list[dict[str, Any]]:
        ingredients = []
        skipped: set[int] = set()
        for group_label, group_ingredients in iter_ingredient_groups(
            recipe.ingredients
        ):
            rows = []
            for ingredient in group_ingredients:
                payload = self.get_ingredient_payload(
                    ingredient=ingredient, servings=recipe.servings
                )
                if payload is None:
                    skipped.add(id(ingredient))
                else:
                    rows.append(payload)
            if rows and group_label:
                ingredients.append(self.get_group_header_payload(label=group_label))
            ingredients.extend(rows)
        if skipped:
            for row, ingredient in enumerate(recipe.ingredients, start=1):
                if id(ingredient) in skipped:
                    with suppress(Exception):
                        logger.warning(
                            "Skipping Tandoor main ingredient row %d in recipe %s "
                            "without a resolvable food name",
                            row,
                            recipe.id.oid,
                        )
        return ingredients

    def get_group_header_payload(self, label: str) -> dict[str, Any]:
        return {
            "food": None,
            "unit": None,
            "amount": 0,
            "note": label,
            "is_header": True,
            "no_amount": True,
        }

    def get_ingredient_payload(
        self, ingredient: Ingredient, servings: int = 1
    ) -> dict[str, Any] | None:
        ingredient_name = self.get_ingredient_name(ingredient=ingredient)
        if not ingredient_name:
            return None
        amount = scale_quantity(ingredient.quantity, servings)
        return {
            "food": {"name": ingredient_name},
            "unit": self.get_unit_payload(measure=ingredient.measure),
            "amount": amount or 0,
            "no_amount": not amount,
        }

    def get_ingredient_name(self, ingredient: Ingredient) -> str | None:
        return ingredient_name(ingredient.ingredient, get_settings().kptncook_lang)

    def get_unit_payload(self, measure: str | None) -> dict[str, str] | None:
        if not measure:
            return None
        return {"name": unit_name(measure, get_settings().kptncook_lang)}
