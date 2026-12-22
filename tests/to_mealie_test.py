from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest

from kptncook.config import get_settings, settings
from kptncook.mealie import kptncook_to_mealie, kptncook_to_mealie_steps
from kptncook.models import Recipe


@pytest.mark.parametrize("api_key", [None, "override-key"])
def test_conversion_uses_one_settings_snapshot(minimal, monkeypatch, api_key):
    initial = get_settings().model_copy(
        update={
            "kptncook_lang": "en",
            "kptncook_api_key": "snapshot-key",
            "kptncook_group_ingredients_by_typ": True,
            "kptncook_image_hosts": "example.test",
        }
    )
    replacement = initial.model_copy(
        update={
            "kptncook_lang": "de",
            "kptncook_api_key": "replacement-key",
            "kptncook_group_ingredients_by_typ": False,
            "kptncook_image_hosts": None,
        }
    )
    lookups = []

    def changing_settings():
        snapshot = replacement if lookups else initial
        lookups.append(snapshot)
        return snapshot

    for module in ("config", "mealie_conversion", "ingredient_groups"):
        monkeypatch.setattr(f"kptncook.{module}.get_settings", changing_settings)

    image_url = "https://example.test/recipe.jpg"
    recipe = Recipe.model_validate(
        {
            **minimal,
            "localizedTitle": {"de": "Suppe", "en": "Soup"},
            "authorComment": {"de": "Geschmack", "en": "Season to taste"},
            "ingredients": [
                {
                    "quantity": 1.0,
                    "ingredient": {
                        "typ": "regular",
                        "localizedTitle": translations,
                        "numberTitle": translations,
                        "category": "spices",
                    },
                }
                for translations in ({"de": "Salz", "en": "Salt"}, {"de": "Pfeffer"})
            ],
            "steps": [
                {
                    **minimal["steps"][0],
                    "title": {"de": "Rühren", "en": "Stir"},
                    "image": {**minimal["steps"][0]["image"], "url": image_url},
                }
            ],
            "imageList": [{**minimal["imageList"][0], "url": image_url}],
        }
    )

    converted = kptncook_to_mealie(recipe, api_key=api_key)

    assert converted.name == "Soup"
    assert converted.notes[0].text == "Season to taste"
    assert [ingredient.food.name for ingredient in converted.recipe_ingredient] == [
        "Salt",
        "Pfeffer",
    ]
    assert converted.recipe_ingredient[0].title == "You need"
    assert converted.recipe_instructions[0].text == "Stir"
    for url in (converted.image_url, converted.recipe_instructions[0].image.url):
        assert parse_qs(urlsplit(url).query)["kptnkey"] == [api_key or "snapshot-key"]
    assert lookups == [initial]


def test_step_reference_expansion_visits_each_source_mapping_once(minimal):
    visits = 0

    class CountedReferences(list):
        def __iter__(self):
            nonlocal visits
            for reference in super().__iter__():
                visits += 1
                yield reference

    references = [uuid4() for _ in range(128)]
    mapping = {
        "first": CountedReferences(references),
        "second": CountedReferences([references[-1], uuid4()]),
    }
    recipe = Recipe.model_validate(
        {
            **minimal,
            "steps": [
                {
                    **minimal["steps"][0],
                    "ingredients": [
                        {"ingredientId": "second"},
                        *[{"ingredientId": "first"}] * 5000,
                        {"ingredient": {"_id": {"$oid": "second"}}},
                        {"ingredientId": "missing"},
                        {},
                    ],
                }
            ],
        }
    )

    steps = kptncook_to_mealie_steps(recipe.steps, "test-key", mapping)

    assert visits <= 130
    assert [ref.referenceId for ref in steps[0].ingredientReferences] == [
        mapping["second"][0],
        mapping["second"][1],
        *references[:-1],
    ]


def test_parse_full_recipe(full_recipe):
    kc_recipe = Recipe.model_validate(full_recipe)
    mealie_recipe = kptncook_to_mealie(kc_recipe)
    assert mealie_recipe.name == kc_recipe.localized_title.de
    assert mealie_recipe.tags is not None
    tag_names = {tag.name for tag in mealie_recipe.tags}
    assert "kptncook" in tag_names
    assert kc_recipe.active_tags is not None
    assert set(kc_recipe.active_tags).issubset(tag_names)
    assert mealie_recipe.extras is not None
    assert "kptncook_id" in mealie_recipe.extras
    assert mealie_recipe.extras["source"] == "kptncook"

    assert mealie_recipe.nutrition is not None
    assert mealie_recipe.nutrition.calories == "900"
    assert mealie_recipe.nutrition.fatContent == "41"
    assert mealie_recipe.nutrition.proteinContent == "40"
    assert mealie_recipe.nutrition.carbohydrateContent == "85"
    assert mealie_recipe.nutrition.fiberContent is None
    assert mealie_recipe.nutrition.sodiumContent is None
    assert mealie_recipe.nutrition.sugarContent is None


def test_mealie_export_includes_active_tags(full_recipe):
    recipe_data = {**full_recipe, "activeTags": ["kptncook", "quick", "dinner"]}
    kc_recipe = Recipe.model_validate(recipe_data)

    mealie_recipe = kptncook_to_mealie(kc_recipe)

    tag_names = [tag.name for tag in mealie_recipe.tags or []]
    assert tag_names == ["kptncook", "quick", "dinner"]


def test_mealie_export_includes_author_note_with_author_comment(minimal):
    kc_recipe = Recipe.model_validate(minimal)

    mealie_recipe = kptncook_to_mealie(kc_recipe)

    assert mealie_recipe.notes is not None
    assert len(mealie_recipe.notes) == 1
    assert mealie_recipe.notes[0].title == "author comment"
    assert mealie_recipe.notes[0].text == "Dies ist ein Kommentar"


def test_mealie_export_omits_author_note_without_author_comment(minimal):
    recipe_data = {**minimal}
    recipe_data.pop("authorComment")
    kc_recipe = Recipe.model_validate(recipe_data)

    mealie_recipe = kptncook_to_mealie(kc_recipe)

    assert mealie_recipe.notes == []


def test_mealie_export_includes_step_ingredient_references(full_recipe):
    kc_recipe = Recipe.model_validate(full_recipe)

    mealie_recipe = kptncook_to_mealie(kc_recipe)

    ingredient_reference_ids = [
        ingredient.referenceId for ingredient in mealie_recipe.recipe_ingredient or []
    ]
    assert ingredient_reference_ids
    assert all(reference_id is not None for reference_id in ingredient_reference_ids)
    assert len(set(ingredient_reference_ids)) == len(ingredient_reference_ids)

    steps_with_refs = [
        step
        for step in mealie_recipe.recipe_instructions or []
        if step.ingredientReferences
    ]
    assert steps_with_refs

    for step in steps_with_refs:
        for reference in step.ingredientReferences:
            assert reference.referenceId in ingredient_reference_ids


def test_mealie_export_handles_duplicate_ingredient_ids(minimal):
    ingredient_details = {
        "_id": {"$oid": "dup-ingredient"},
        "typ": "regular",
        "localizedTitle": {"de": "Salz"},
        "numberTitle": {"de": "Salz"},
        "uncountableTitle": {"de": "Salz"},
        "category": "spices",
    }
    recipe_data = {
        **minimal,
        "ingredients": [
            {"quantity": 1.0, "measure": "g", "ingredient": ingredient_details},
            {
                "quantity": 2.0,
                "measure": "g",
                "ingredient": {**ingredient_details},
            },
        ],
        "steps": [
            {
                "title": {"de": "All set?"},
                "ingredients": [{"ingredientId": "dup-ingredient"}],
                "image": minimal["steps"][0]["image"],
            }
        ],
    }

    kc_recipe = Recipe.model_validate(recipe_data)
    mealie_recipe = kptncook_to_mealie(kc_recipe)

    ingredient_reference_ids = [
        ingredient.referenceId for ingredient in mealie_recipe.recipe_ingredient or []
    ]
    step_reference_ids = [
        reference.referenceId
        for reference in mealie_recipe.recipe_instructions[0].ingredientReferences
    ]

    assert len(ingredient_reference_ids) == 2
    assert len(set(ingredient_reference_ids)) == 2
    assert set(step_reference_ids) == set(ingredient_reference_ids)


def test_mealie_export_expands_timer_placeholders(minimal):
    recipe_data = {
        **minimal,
        "steps": [
            {
                "title": {"de": "Kartoffeln ca. <timer> in Wasser kochen."},
                "ingredients": [],
                "image": minimal["steps"][0]["image"],
                "timers": [{"minOrExact": 15}],
            }
        ],
    }
    kc_recipe = Recipe.model_validate(recipe_data)
    mealie_recipe = kptncook_to_mealie(kc_recipe)

    step_text = mealie_recipe.recipe_instructions[0].text
    assert "15 Min." in step_text
    assert "<timer>" not in step_text


def test_ingredient_group_title_only_on_first(minimal, monkeypatch):
    """Group label should appear only on the first ingredient per group (#75)."""
    monkeypatch.setattr(settings, "kptncook_group_ingredients_by_typ", True)
    recipe_data = {
        **minimal,
        "ingredients": [
            {
                "quantity": 1.0,
                "measure": "g",
                "ingredient": {
                    "typ": "regular",
                    "localizedTitle": {"de": "Salz"},
                    "numberTitle": {"de": "Salz"},
                    "category": "spices",
                },
            },
            {
                "quantity": 2.0,
                "measure": "g",
                "ingredient": {
                    "typ": "regular",
                    "localizedTitle": {"de": "Pfeffer"},
                    "numberTitle": {"de": "Pfeffer"},
                    "category": "spices",
                },
            },
            {
                "quantity": 100.0,
                "measure": "ml",
                "ingredient": {
                    "typ": "basic",
                    "localizedTitle": {"de": "Olivenöl"},
                    "numberTitle": {"de": "Olivenöl"},
                    "category": "oils",
                },
            },
        ],
    }
    kc_recipe = Recipe.model_validate(recipe_data)
    mealie_recipe = kptncook_to_mealie(kc_recipe)

    ingredients = mealie_recipe.recipe_ingredient
    assert len(ingredients) == 3
    # First ingredient in "You need" group gets the title
    assert ingredients[0].title == "You need"
    # Second ingredient in same group gets no title
    assert ingredients[1].title is None
    # First ingredient in "Pantry" group gets that title
    assert ingredients[2].title == "Pantry"
