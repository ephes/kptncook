"""Synthetic, offline checks of local selection and serialized recipe metadata."""

import gzip
import json
from datetime import date
from pathlib import Path
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile

import pytest
import yaml

from tandoor_archive import open_tandoor_export
from kptncook.markdown_exporter import MarkdownExporter
from kptncook.mealie import kptncook_to_mealie
from kptncook.models import Image, Recipe
from kptncook.paprika import GeneratedData, PaprikaExporter
from kptncook.repositories import RecipeInDb
from kptncook.services import repository as repository_service
from kptncook.services import workflows
from kptncook.tandoor import TandoorExporter


@pytest.fixture
def synthetic_recipe():
    return Recipe.model_validate(
        {
            "_id": {"$oid": "0123456789abcdef01234567"},
            "uid": "Abc1234",
            "localizedTitle": {"en": "Synthetic soup"},
            "preparationTime": 5,
            "recipeNutrition": {
                "calories": 100,
                "protein": 1,
                "fat": 2,
                "carbohydrate": 3,
            },
            "steps": [],
            "imageList": [],
            "ingredients": [
                {
                    "quantity": 40,
                    "measure": "g",
                    "ingredient": {
                        "typ": "regular",
                        "category": "baking",
                        "localizedTitle": {"en": "Flour"},
                        "uncountableTitle": {"en": "Flour"},
                    },
                }
            ],
        }
    )


@pytest.fixture
def offline_exports(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(TandoorExporter, "get_cover_image_bytes", lambda *a, **kw: None)
    monkeypatch.setattr(
        PaprikaExporter,
        "get_generated_data",
        lambda *a, **kw: GeneratedData(None, None, "2026-11-07"),
    )
    monkeypatch.setattr(
        workflows,
        "KptnCookClient",
        lambda: pytest.fail("local export used network client"),
    )


def read_export(kind, result):
    if kind == "paprika":
        with ZipFile(result.filename) as archive:
            return json.loads(gzip.decompress(archive.read(archive.namelist()[0])))
    if kind == "tandoor":
        with open_tandoor_export(result.filenames[0]) as archive:
            return json.loads(archive.read("recipe.json"))
    return yaml.safe_load(
        Path(result.filenames[0]).read_text(encoding="utf-8").split("---", 2)[1]
    )


@pytest.mark.parametrize("selected", [False, True])
@pytest.mark.parametrize(
    "overrides",
    [
        {"localizedTitle": {"en": "Synthetic \ud800 soup"}},
        {"metadata": {"synthetic \udfff key": None}},
    ],
)
def test_restored_batch_rejects_surrogates_before_hydration_and_export(
    monkeypatch, synthetic_recipe, overrides, selected
):
    valid = synthetic_recipe.model_dump(by_alias=True)
    invalid = {**valid, **overrides, "_id": {"$oid": "0" * 24}}
    path = repository_service.get_repository().path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps([{"date": "2026-11-20", "data": data} for data in (valid, invalid)]),
        encoding="utf-8",
    )
    monkeypatch.setattr(Recipe, "model_validate", lambda *a: pytest.fail("hydrated"))
    monkeypatch.setattr(
        MarkdownExporter, "export", lambda *a, **kw: pytest.fail("exported")
    )

    selector = synthetic_recipe.id.oid if selected else None
    with pytest.raises(
        workflows.UserFacingError,
        match="record 2 contains invalid data: invalid Unicode scalar text",
    ):
        workflows.export_recipes_to_markdown_result(selector)


def test_restored_recipe_roundtrips_supplementary_text(
    offline_exports, synthetic_recipe
):
    title = "Soupe épicée 🍲"
    metadata = {"🥕": "🍲"}
    data = {
        **synthetic_recipe.model_dump(by_alias=True),
        "localizedTitle": {"fr": title},
        "metadata": metadata,
    }
    path = repository_service.get_repository().path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps([{"date": "2026-11-20", "data": data}]), encoding="utf-8"
    )

    repo = repository_service.get_repository()
    (stored,) = repo.list()
    assert stored.data["metadata"] == metadata
    repo.add(stored)
    assert title.encode("utf-8") in path.read_bytes()
    assert '"🥕":"🍲"'.encode("utf-8") in path.read_bytes()

    result = workflows.export_recipes_to_markdown_result(None)
    assert read_export("markdown", result)["title"] == title


@pytest.mark.parametrize("kind", ["paprika", "tandoor", "markdown"])
@pytest.mark.parametrize("selector", ["uid", "oid", "uid-url", "oid-url"])
def test_local_exports_resolve_both_identifiers(
    monkeypatch, offline_exports, synthetic_recipe, kind, selector
):
    recipe = synthetic_recipe
    monkeypatch.setattr(
        repository_service,
        "list_repository_entries",
        lambda: [RecipeInDb(date=date.today(), data=recipe.model_dump(by_alias=True))],
    )
    value = recipe.uid if selector.startswith("uid") else recipe.id.oid
    if selector.endswith("url"):
        value = f"https://share.kptncook.com/{value}?x=1#part"
    result = getattr(workflows, f"export_recipes_to_{kind}_result")(value)
    payload = read_export(kind, result)
    if kind == "markdown":
        assert payload["link"].endswith(recipe.uid)
    else:
        assert payload["name"] == "Synthetic soup"
    assert result.invalid_repository_entries == []


@pytest.mark.parametrize("kind", ["paprika", "tandoor", "markdown"])
@pytest.mark.parametrize("count", [0, 2])
def test_local_uid_export_keeps_selection_errors(
    monkeypatch, synthetic_recipe, kind, count
):
    monkeypatch.setattr(
        repository_service,
        "list_repository_entries",
        lambda: (
            [
                RecipeInDb(
                    date=date.today(), data=synthetic_recipe.model_dump(by_alias=True)
                )
            ]
            * count
        ),
    )
    message = "Recipe not found" if count == 0 else "More than one recipe"
    with pytest.raises(workflows.UserFacingError, match=message):
        getattr(workflows, f"export_recipes_to_{kind}_result")(synthetic_recipe.uid)


@pytest.mark.parametrize("kind", ["paprika", "tandoor", "markdown", "mealie"])
@pytest.mark.parametrize("portions", [7, None])
def test_exported_portions_scale_single_serving_quantities(
    offline_exports, synthetic_recipe, kind, portions
):
    # KptnCook quantities are per serving (40 g here); exports scale them to the
    # portion count they write: the fixed count, otherwise two.
    recipe = synthetic_recipe
    recipe.fixed_portion_count = portions
    expected = portions if portions is not None else 2
    amount = 40 * expected
    if kind == "mealie":
        payload = json.loads(
            kptncook_to_mealie(recipe, api_key="synthetic").model_dump_json()
        )
        assert payload["recipe_yield"] == f"{expected} Portionen"
        assert payload["recipe_servings"] == expected
        assert payload["recipe_ingredient"][0]["quantity"] == amount
    elif kind == "markdown":
        [path] = MarkdownExporter().export([recipe])
        text = path.read_text(encoding="utf-8")
        assert yaml.safe_load(text.split("---", 2)[1])["servings"] == expected
        assert f"- {amount} g Flour" in text
    elif kind == "paprika":
        filename = PaprikaExporter().export([recipe])
        with ZipFile(filename) as archive:
            payload = json.loads(gzip.decompress(archive.read(archive.namelist()[0])))
        assert payload["servings"] == str(expected)
        assert payload["ingredients"] == f"{amount} g Flour\n"
    else:
        [filename] = TandoorExporter().export([recipe])
        with open_tandoor_export(filename) as archive:
            payload = json.loads(archive.read("recipe.json"))
        assert payload["servings"] == expected
        assert payload["steps"][0]["ingredients"][0]["amount"] == amount


@pytest.mark.parametrize(
    ("uid", "oid", "segment"),
    [
        ("Abc1234", "0123456789abcdef01234567", "Abc1234"),
        (None, "0123456789abcdef01234567", "0123456789abcdef01234567"),
        ("AB12#CD", "oid", "AB12%23CD"),
        ("a/b?c %2Fü", "oid", "a%2Fb%3Fc%20%252F%C3%BC"),
        ("", "OID #é", "OID%20%23%C3%A9"),
    ],
)
@pytest.mark.parametrize("kind", ["markdown", "tandoor"])
def test_export_source_link_is_one_segment(
    offline_exports, synthetic_recipe, kind, uid, oid, segment
):
    recipe = synthetic_recipe
    recipe.uid = uid
    recipe.id.oid = oid
    if kind == "markdown":
        [path] = MarkdownExporter().export([recipe])
        frontmatter = path.read_text(encoding="utf-8").split("---", 2)[1]
        link = yaml.safe_load(frontmatter)["link"]
    else:
        [filename] = TandoorExporter().export([recipe])
        with open_tandoor_export(filename) as archive:
            link = json.loads(archive.read("recipe.json"))["source_url"]

    assert link == "https://mobile.kptncook.com/recipe/pinterest/" + segment
    url = urlsplit(link)
    assert url.query == url.fragment == ""
    assert unquote(url.path.rsplit("/", 1)[1]) == (uid or oid)


def test_markdown_frontmatter_roundtrips_strings(synthetic_recipe, monkeypatch):
    image_bytes = b"\xff\xd8\xffsynthetic"
    monkeypatch.setattr(
        "kptncook.markdown_exporter.download_image",
        lambda *a, **kw: image_bytes,
    )
    recipe = synthetic_recipe
    tags = [
        "contains: colon",
        "hash # value",
        "line\nextra: field",
        "true",
        "[list]",
        'quote " and \\ slash',
        "café",
        "soup 🍲",
        "control\x7f\x85separator\u2029",
        "line\u2028break",
    ]
    recipe.active_tags = tags
    recipe.uid = "Abc1234\nextra: injected"
    recipe.image_list = [
        Image(
            name="synthetic",
            type="cover",
            url="https://example.test/🍲#hash",
        )
    ]
    [path] = MarkdownExporter().export([recipe])
    frontmatter, body = path.read_text(encoding="utf-8").split("---", 2)[1:]
    payload = yaml.safe_load(frontmatter)
    assert payload["tags"] == tags
    assert (
        payload["link"]
        == "https://mobile.kptncook.com/recipe/pinterest/Abc1234%0Aextra%3A%20injected"
    )
    assert unquote(urlsplit(payload["link"]).path.rsplit("/", 1)[1]) == recipe.uid
    assert payload["image"].startswith("assets/")
    assert (path.parent / payload["image"]).read_bytes() == image_bytes
    assert "test-key" not in frontmatter + body
    assert isinstance(payload["date"], date)
    assert payload["prepTime"] == "5m"
    assert payload["author"] == "KptnCook"
    assert set(payload) == {
        "title",
        "date",
        "servings",
        "nutritionPerServing",
        "prepTime",
        "author",
        "link",
        "image",
        "tags",
    }
    assert "- 80 g Flour" in body  # 40 g per serving, two servings
