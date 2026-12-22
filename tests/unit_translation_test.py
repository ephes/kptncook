"""German units of metric amounts follow the configured output language."""

import json

import pytest

from kptncook.config import settings
from kptncook.markdown_exporter import MarkdownExporter
from kptncook.mealie import kptncook_to_mealie
from kptncook.models import Recipe
from kptncook.paprika import GeneratedData, PaprikaExporter
from kptncook.tandoor import TandoorExporter


def exported_units(minimal, monkeypatch, lang, measure):
    """The unit each exporter writes for ``measure`` with quantity 2 x 1.5."""
    monkeypatch.setattr(settings, "kptncook_lang", lang)
    monkeypatch.setattr(
        PaprikaExporter,
        "get_generated_data",
        lambda *a, **kw: GeneratedData(None, None, "synthetic"),
    )
    details = {
        "typ": "regular",
        "category": "synthetic",
        "localizedTitle": {"de": "Zutat", "en": "Zutat"},
    }
    minimal["ingredients"] = [
        {
            "quantity": 1.5,
            "measure": measure,
            "quantityUS": 7,
            "measureUS": "cup(s)",
            "ingredient": details,
        }
    ]
    minimal["steps"][0]["ingredients"] = [
        {"quantity": 1.5, "unit": measure, "ingredient": details}
    ]
    recipe = Recipe.model_validate(minimal)

    def from_line(text):
        [line] = [line for line in text.splitlines() if line.endswith(" Zutat")]
        return line.removeprefix("- ").removeprefix("3 ").removesuffix(" Zutat")

    paprika = json.loads(PaprikaExporter().get_recipe_as_json_string(recipe))
    tandoor = TandoorExporter()
    [main_row] = tandoor.get_ingredients(recipe)
    [step_row] = tandoor.get_recipe_payload(recipe)["steps"][0]["ingredients"]
    [mealie] = kptncook_to_mealie(recipe, api_key="synthetic").recipe_ingredient
    assert main_row["amount"] == step_row["amount"] == mealie.quantity == 3
    return {
        "paprika": from_line(paprika["ingredients"]),
        "markdown": from_line(MarkdownExporter().render_recipe(recipe)),
        "tandoor": main_row["unit"]["name"],
        "tandoor step": step_row["unit"]["name"],
        "mealie": mealie.unit.name,
    }


@pytest.mark.parametrize(
    "lang, measure, expected",
    [
        ("en", "EL", "tbsp"),
        ("en", "Zehe(n)", "clove(s)"),
        ("en", "Prise(n)", "pinch(es)"),
        (" EN ", "TL", "tsp"),
        # Unknown languages get English output everywhere else, too.
        ("it", "EL", "tbsp"),
        # Metric units and units without a known translation stay as they are.
        ("en", "g", "g"),
        ("en", "Schuss", "Schuss"),
        ("de", "EL", "EL"),
        ("de", "Zehe(n)", "Zehe(n)"),
        ("fr", "EL", "EL"),
    ],
)
def test_every_exporter_writes_the_unit_in_the_output_language(
    minimal, monkeypatch, lang, measure, expected
):
    units = exported_units(minimal, monkeypatch, lang, measure)
    assert units == dict.fromkeys(units, expected)
