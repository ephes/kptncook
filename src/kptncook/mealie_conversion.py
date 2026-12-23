"""Convert a KptnCook recipe into a Mealie recipe, without any requests."""

import logging
import uuid

from pydantic import UUID4

from .config import Settings, get_settings
from .exporter_utils import get_step_text, unit_name
from .image_origin import ImageOriginError, allowed_image_hosts
from .ingredient_groups import iter_ingredient_groups
from .mealie_models import (
    IngredientReference,
    Nutrition,
    RecipeFood,
    RecipeIngredient,
    RecipeNote,
    RecipeStep,
    RecipeTag,
    RecipeUnit,
    RecipeWithImage,
)
from .models import Image, Ingredient, localized_fallback, scale_quantity
from .models import Recipe as KptnCookRecipe
from .models import RecipeStep as KptnCookRecipeStep

logger = logging.getLogger(__name__)


def kptncook_to_mealie_ingredients(
    kptncook_ingredients: list[Ingredient] | None,
    servings: int = 1,
    *,
    language: str | None = None,
    settings: Settings | None = None,
) -> tuple[list[RecipeIngredient], dict[str, list[UUID4]]]:
    if settings is None:
        settings = get_settings()
    if language is None:
        language = settings.kptncook_lang
    mealie_ingredients = []
    ingredient_id_to_reference_ids: dict[str, list[UUID4]] = {}
    groups = iter_ingredient_groups(kptncook_ingredients or [], settings=settings)
    for group_label, ingredients in groups:
        for idx, ingredient in enumerate(ingredients):
            ingredient_title = (
                localized_fallback(
                    ingredient.ingredient.localized_title,
                    language=language,
                )
                or ""
            )
            note = None
            if "," in ingredient_title:
                ingredient_title, note = (
                    p.strip() for p in ingredient_title.split(",", 1)
                )
            food = RecipeFood(name=ingredient_title)
            quantity = scale_quantity(ingredient.quantity, servings)
            measure = None
            if hasattr(ingredient, "measure"):
                if ingredient.measure is not None:
                    measure = RecipeUnit(name=unit_name(ingredient.measure, language))
            reference_id = uuid.uuid4()
            mealie_ingredient = RecipeIngredient(
                title=group_label if idx == 0 else None,
                quantity=quantity,
                unit=measure,
                note=note,
                food=food,
                referenceId=reference_id,
            )
            mealie_ingredients.append(mealie_ingredient)
            ingredient_id = None
            if ingredient.ingredient.id is not None:
                ingredient_id = ingredient.ingredient.id.oid
            if ingredient_id:
                ingredient_id_to_reference_ids.setdefault(ingredient_id, []).append(
                    reference_id
                )
    return mealie_ingredients, ingredient_id_to_reference_ids


def kptncook_to_mealie_steps(
    steps: list[KptnCookRecipeStep],
    api_key: str,
    ingredient_id_to_reference_ids: dict[str, list[UUID4]],
    *,
    language: str | None = None,
    hosts: frozenset[str] | None = None,
):
    if not steps:
        return []
    if language is None:
        language = get_settings().kptncook_lang
    mealie_instructions = []
    for step in steps:
        try:
            image: Image | None = step.image.get_image_with_api_key_url(
                api_key, hosts=hosts
            )
        except ImageOriginError:
            logger.warning("Skipping step image: not on an allowed image host")
            image = None
        seen_ingredient_ids: set[str] = set()
        seen_reference_ids: set[UUID4] = set()
        ingredient_references = []
        if step.ingredients:
            for ingredient in step.ingredients:
                if ingredient is None:
                    continue
                ingredient_id = ingredient.ingredient_id
                if (
                    ingredient_id is None
                    and ingredient.ingredient is not None
                    and ingredient.ingredient.id is not None
                ):
                    ingredient_id = ingredient.ingredient.id.oid
                if ingredient_id is None or ingredient_id in seen_ingredient_ids:
                    continue
                seen_ingredient_ids.add(ingredient_id)
                for reference_id in ingredient_id_to_reference_ids.get(
                    ingredient_id, []
                ):
                    if reference_id in seen_reference_ids:
                        continue
                    seen_reference_ids.add(reference_id)
                    ingredient_references.append(
                        IngredientReference(referenceId=reference_id)
                    )
        mealie_instructions.append(
            RecipeStep(
                title=None,
                text=get_step_text(step, language=language, markup=True),
                image=image,
                ingredientReferences=ingredient_references,
            )
        )
    return mealie_instructions


def kptncook_to_mealie_tags(active_tags: list[str] | None) -> list[RecipeTag]:
    tag_names = ["kptncook"]
    if active_tags:
        tag_names.extend(active_tags)

    seen = set()
    tags = []
    for name in tag_names:
        if not name or name in seen:
            continue
        seen.add(name)
        tags.append(RecipeTag.model_validate({"name": name, "group_id": None}))
    return tags


def kptncook_to_mealie(
    kcin: KptnCookRecipe, api_key: str | None = None
) -> RecipeWithImage:
    kcin.validate_scaled_quantities()
    settings = get_settings()
    language = settings.kptncook_lang
    hosts = allowed_image_hosts(settings=settings)
    if api_key is None:
        api_key = settings.kptncook_api_key
    ingredients, ingredient_id_to_reference_ids = kptncook_to_mealie_ingredients(
        kcin.ingredients, servings=kcin.servings, language=language, settings=settings
    )
    author_comment = localized_fallback(kcin.author_comment, language=language)
    kwargs = {
        "name": localized_fallback(kcin.localized_title, language=language),
        "notes": (
            [RecipeNote(title="author comment", text=author_comment)]
            if author_comment
            else []
        ),
        "nutrition": Nutrition(
            calories=str(kcin.recipe_nutrition.calories),
            proteinContent=str(kcin.recipe_nutrition.protein),
            fatContent=str(kcin.recipe_nutrition.fat),
            carbohydrateContent=str(kcin.recipe_nutrition.carbohydrate),
        ),
        "prep_time": kcin.preparation_time,
        "cook_time": kcin.cooking_time,
        "recipe_yield": f"{kcin.servings} Portionen",
        "recipe_servings": kcin.servings,
        "recipe_instructions": kptncook_to_mealie_steps(
            kcin.steps,
            api_key,
            ingredient_id_to_reference_ids,
            language=language,
            hosts=hosts,
        ),
        "recipe_ingredient": ingredients,
        "image_url": kcin.get_image_url(api_key, hosts=hosts),
        "tags": kptncook_to_mealie_tags(kcin.active_tags),
        "extras": {"kptncook_id": kcin.id.oid, "source": "kptncook"},
    }
    logger.debug(
        "Converted recipe %s: %d ingredients, %d instructions",
        kcin.id.oid,
        len(ingredients),
        len(kwargs["recipe_instructions"]),
    )
    return RecipeWithImage(**kwargs)
