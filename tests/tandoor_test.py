import json
import tempfile
import zipfile

import httpx
import pytest
from typer.testing import CliRunner

from tandoor_archive import open_tandoor_export
from kptncook.cli import app
from kptncook.services import workflows
from kptncook.services.repository import RepositoryRecipesResult

from kptncook.config import get_settings
from kptncook.models import Recipe
from kptncook.tandoor import TandoorExporter


def test_export_recipe_writes_zip_with_image(
    full_recipe, mocker, tmp_path, monkeypatch
):
    exporter = TandoorExporter()
    recipe = Recipe.model_validate(full_recipe)
    monkeypatch.chdir(tmp_path)
    mocker.patch.object(
        Recipe,
        "get_image_url",
        autospec=True,
        return_value="https://example.com/cover.jpg",
    )
    httpx_get = mocker.patch(
        "kptncook.tandoor.download_image", return_value=b"image-bytes"
    )

    filename = exporter.export_recipe(recipe=recipe)

    zip_path = tmp_path / filename
    assert zip_path.is_file()
    with open_tandoor_export(zip_path) as zip_file:
        assert set(zip_file.namelist()) == {"recipe.json", "image.jpg"}
        payload = json.loads(zip_file.read("recipe.json").decode("utf-8"))
    assert payload["name"] == recipe.localized_title.de
    assert {"name": "kptncook"} in payload["keywords"]
    assert {"name": "main_ingredient_pasta"} in payload["keywords"]
    assert {"name": "Fish"} in payload["keywords"]
    assert "working_time" in payload
    assert "waiting_time" in payload
    assert "prep_time" not in payload
    assert "cook_time" not in payload
    httpx_get.assert_called_once_with(
        "https://example.com/cover.jpg",
        follow_redirects=True,
        budget=mocker.ANY,
    )


def test_export_recipe_skips_missing_cover_image(
    full_recipe, mocker, tmp_path, monkeypatch
):
    exporter = TandoorExporter()
    recipe = Recipe.model_validate(full_recipe)
    monkeypatch.chdir(tmp_path)
    mocker.patch.object(
        Recipe,
        "get_image_url",
        autospec=True,
        return_value="https://example.com/missing.jpg",
    )
    mock_response = mocker.Mock()
    mock_response.status_code = 404
    mock_response.raise_for_status = mocker.Mock(
        side_effect=httpx.HTTPStatusError(
            message="404 Not Found",
            request=mocker.Mock(),
            response=mock_response,
        )
    )
    mocker.patch(
        "kptncook.tandoor.download_image",
        side_effect=mock_response.raise_for_status.side_effect,
    )

    filename = exporter.export_recipe(recipe=recipe)

    zip_path = tmp_path / filename
    assert zip_path.is_file()
    with open_tandoor_export(zip_path) as zip_file:
        assert "recipe.json" in zip_file.namelist()
        assert "image.jpg" not in zip_file.namelist()


def test_export_recipe_skips_when_no_cover_image(
    full_recipe, mocker, tmp_path, monkeypatch
):
    exporter = TandoorExporter()
    recipe = Recipe.model_validate(full_recipe)
    recipe.image_list = []
    monkeypatch.chdir(tmp_path)
    httpx_get = mocker.patch("kptncook.tandoor.download_image")
    get_image_url = mocker.patch.object(Recipe, "get_image_url", autospec=True)

    filename = exporter.export_recipe(recipe=recipe)

    zip_path = tmp_path / filename
    assert zip_path.is_file()
    with open_tandoor_export(zip_path) as zip_file:
        assert "recipe.json" in zip_file.namelist()
        assert "image.jpg" not in zip_file.namelist()
    httpx_get.assert_not_called()
    get_image_url.assert_not_called()


def test_get_source_url_prefers_uid(full_recipe, minimal):
    exporter = TandoorExporter()
    with_uid = Recipe.model_validate(full_recipe)
    assert exporter.get_source_url(with_uid) == (
        f"https://mobile.kptncook.com/recipe/pinterest/{with_uid.uid}"
    )

    without_uid = Recipe.model_validate(minimal)
    assert without_uid.uid is None
    assert exporter.get_source_url(without_uid) == (
        f"https://mobile.kptncook.com/recipe/pinterest/{without_uid.id.oid}"
    )


def test_get_keywords_includes_active_tags_and_rtype(minimal):
    exporter = TandoorExporter()
    recipe_data = {
        **minimal,
        "activeTags": ["kptncook", "quick", "dinner"],
        "rtype": "Fish",
    }
    recipe = Recipe.model_validate(recipe_data)

    assert exporter.get_keywords(recipe) == [
        {"name": "kptncook"},
        {"name": "quick"},
        {"name": "dinner"},
        {"name": "Fish"},
    ]
    assert exporter.get_keywords(recipe).count({"name": "kptncook"}) == 1


def test_export_deduplicates_exact_keyword_names_in_first_seen_order(
    minimal, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    recipe = Recipe.model_validate(
        {
            **minimal,
            "imageList": [],
            "activeTags": [
                "Fish",
                "kptncook",
                "quick",
                "Fish",
                "fish",
                "quick",
                "KptnCook",
            ],
            "rtype": "Fish",
        }
    )

    (filename,) = TandoorExporter().export([recipe])

    with open_tandoor_export(tmp_path / filename) as archive:
        payload = json.loads(archive.read("recipe.json"))
    assert payload["keywords"] == [
        {"name": "kptncook"},
        {"name": "Fish"},
        {"name": "quick"},
        {"name": "fish"},
        {"name": "KptnCook"},
    ]


def test_get_recipe_payload_uses_tandoor_time_fields(minimal):
    exporter = TandoorExporter()
    recipe = Recipe.model_validate({**minimal, "cookingTime": 45})

    payload = exporter.get_recipe_payload(recipe)

    assert payload["working_time"] == 20
    assert payload["waiting_time"] == 45
    assert "prep_time" not in payload
    assert "cook_time" not in payload


def check_tandoor_accepts(payload):
    """The rules of Tandoor's RecipeExportSerializer that an export can break.

    Unknown keys are ignored there, so ingredients outside steps would be lost.
    """
    assert "ingredients" not in payload
    assert 0 < len(payload["name"]) <= 128
    assert len(payload["description"]) <= 512
    assert payload["internal"] is True
    for field in ("working_time", "waiting_time", "servings"):
        assert type(payload[field]) is int
    for step in payload["steps"]:
        assert isinstance(step["instruction"], str)
        for row in step["ingredients"]:
            assert {"food", "unit", "amount"} <= row.keys()
            assert isinstance(row["amount"], (int, float))
            assert row["unit"] is None or row["unit"]["name"]
            if not row.get("is_header"):
                assert row["food"]["name"]


@pytest.mark.parametrize("step_format", ["none", "old", "current"])
@pytest.mark.parametrize("cooking_time", [None, 0, 25])
def test_export_is_importable_with_each_ingredient_once(
    minimal, tmp_path, monkeypatch, step_format, cooking_time
):
    monkeypatch.chdir(tmp_path)

    def details(name):
        return {
            "typ": "regular",
            "category": "synthetic",
            "localizedTitle": {"de": name},
        }

    step_ingredient = {
        "none": [],
        "old": [{"quantity": 100, "unit": "g", "ingredient": details("Mehl")}],
        # What the API sends today: plain strings without an "ingredient" object.
        "current": [
            {
                "ingredientId": "synthetic",
                "title": "Mehl",
                "numberTitle": "Mehl",
                "unit": {"quantity": 100, "measure": "g"},
            }
        ],
    }[step_format]
    image = minimal["steps"][0]["image"]
    recipe = Recipe.model_validate(
        {
            **minimal,
            "cookingTime": cooking_time,
            "imageList": [],
            "ingredients": [
                {"quantity": 100, "measure": "g", "ingredient": details("Mehl")},
                {"quantity": 1, "measure": "", "ingredient": details("Ei")},
                {"ingredient": details("Salz")},
            ],
            "steps": [
                {"title": {"de": "Alles parat?"}, "ingredients": [], "image": image},
                {
                    "title": {"de": "Mehl abwiegen."},
                    "ingredients": step_ingredient,
                    "image": image,
                },
            ],
        }
    )

    [filename] = TandoorExporter().export([recipe])
    with open_tandoor_export(filename) as archive:
        payload = json.loads(archive.read("recipe.json"))

    check_tandoor_accepts(payload)
    assert payload["waiting_time"] == (cooking_time or 0)
    assert [step["order"] for step in payload["steps"]] == [0, 1]
    rows = [row for step in payload["steps"] for row in step["ingredients"]]
    assert [
        (
            row["food"]["name"],
            row["amount"],
            row["unit"] and row["unit"]["name"],
            row["no_amount"],
        )
        for row in rows
    ] == [
        ("Mehl", 200, "g", False),
        ("Ei", 2, None, False),
        ("Salz", 0, None, True),
    ]


def test_export_of_api_fixture_is_importable(full_recipe):
    recipe = Recipe.model_validate(full_recipe)

    payload = TandoorExporter().get_recipe_payload(recipe)

    check_tandoor_accepts(payload)
    rows = [row for step in payload["steps"] for row in step["ingredients"]]
    assert len(rows) == len(recipe.ingredients) > 0


def test_export_keeps_ingredients_of_a_recipe_without_steps(full_recipe):
    recipe = Recipe.model_validate({**full_recipe, "steps": []})

    [step] = TandoorExporter().get_recipe_payload(recipe)["steps"]

    assert len(step["ingredients"]) == len(recipe.ingredients)


def test_get_recipe_payload_uses_empty_description_without_author_comment(minimal):
    exporter = TandoorExporter()
    recipe_data = {**minimal}
    recipe_data.pop("authorComment")
    recipe = Recipe.model_validate(recipe_data)

    payload = exporter.get_recipe_payload(recipe)

    assert payload["description"] == ""


def test_export_expands_timer_placeholders(minimal, mocker, tmp_path, monkeypatch):
    exporter = TandoorExporter()
    recipe_data = {
        **minimal,
        "steps": [
            {
                "title": {"de": "Kartoffeln ca. <timer> kochen."},
                "ingredients": [],
                "image": minimal["steps"][0]["image"],
                "timers": [{"minOrExact": 15}],
            }
        ],
    }
    recipe = Recipe.model_validate(recipe_data)
    monkeypatch.chdir(tmp_path)
    mocker.patch.object(
        Recipe,
        "get_image_url",
        autospec=True,
        return_value="https://example.com/cover.jpg",
    )
    mocker.patch(
        "kptncook.tandoor.download_image",
        return_value=b"image",
    )

    filename = exporter.export_recipe(recipe=recipe)

    with open_tandoor_export(tmp_path / filename) as zip_file:
        payload = json.loads(zip_file.read("recipe.json").decode("utf-8"))
    instruction = payload["steps"][0]["instruction"]
    assert "15 Min." in instruction
    assert "<timer>" not in instruction


def _synthetic_recipe(minimal, oid: str, title: str) -> Recipe:
    data = json.loads(json.dumps(minimal))
    data["_id"] = {"$oid": oid}
    data["localizedTitle"] = {"de": title}
    recipe = Recipe.model_validate(data)
    recipe.image_list = []
    return recipe


def test_export_keeps_same_titled_recipes_apart(minimal, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    first = _synthetic_recipe(minimal, "aaaaaaaaaaaaaaaaaaaaaaaa", "Synthetic Soup")
    second = _synthetic_recipe(minimal, "bbbbbbbbbbbbbbbbbbbbbbbb", "Synthetic Soup")

    filenames = TandoorExporter().export([first, second])

    assert filenames == [
        "Synthetic_Soup.zip",
        "Synthetic_Soup-bbbbbbbbbbbbbbbbbbbbbbbb.zip",
    ]
    sources = []
    for filename in filenames:
        with open_tandoor_export(tmp_path / filename) as zip_file:
            payload = json.loads(zip_file.read("recipe.json").decode("utf-8"))
        sources.append(payload["source_url"])
    assert len(set(sources)) == 2
    zips = sorted(p.name for p in tmp_path.glob("*.zip"))
    assert zips == sorted(filenames)


def test_export_reports_published_zip_after_temp_cleanup_fault(
    minimal, tmp_path, monkeypatch, caplog
):
    monkeypatch.chdir(tmp_path)
    first = _synthetic_recipe(minimal, "a" * 24, "Synthetic Soup")
    second = _synthetic_recipe(minimal, "b" * 24, "Synthetic Stew")
    cleanup = tempfile.TemporaryDirectory.cleanup
    scratch_paths = []

    def fail_first_cleanup(directory):
        cleanup(directory)
        scratch_paths.append(directory.name)
        if len(scratch_paths) == 1:
            assert (tmp_path / "Synthetic_Soup.zip").is_file()
            raise PermissionError("synthetic scratch cleanup fault")

    monkeypatch.setattr(tempfile.TemporaryDirectory, "cleanup", fail_first_cleanup)

    filenames = TandoorExporter().export([first, second])

    assert filenames == ["Synthetic_Soup.zip", "Synthetic_Stew.zip"]
    for filename in filenames:
        with open_tandoor_export(tmp_path / filename) as archive:
            assert json.loads(archive.read("recipe.json"))["name"].startswith(
                "Synthetic "
            )
    assert "Could not clean up Tandoor staging directory" in caplog.text
    assert scratch_paths[0] in caplog.text


def test_export_does_not_clobber_existing_file(minimal, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    existing = tmp_path / "Synthetic_Soup.zip"
    existing.write_bytes(b"keep me")
    recipe = _synthetic_recipe(minimal, "cccccccccccccccccccccccc", "Synthetic Soup")

    first = TandoorExporter().export_recipe(recipe=recipe)
    second = TandoorExporter().export_recipe(recipe=recipe)

    assert existing.read_bytes() == b"keep me"
    assert first == "Synthetic_Soup-cccccccccccccccccccccccc.zip"
    assert second == "Synthetic_Soup-cccccccccccccccccccccccc-2.zip"
    assert zipfile.is_zipfile(tmp_path / first)
    assert zipfile.is_zipfile(tmp_path / second)


def test_batch_omits_unnamed_main_ingredients(minimal, tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(get_settings(), "kptncook_group_ingredients_by_typ", True)
    recipe = Recipe.model_validate(
        {
            **minimal,
            "imageList": [],
            "servings": 2,
            "ingredients": [
                {
                    "quantity": 1,
                    "ingredient": {
                        "typ": group,
                        "category": "synthetic",
                        "localizedTitle": {"en": title},
                    },
                    "measure": "g",
                }
                for group, title in [
                    ("basic", " "),
                    ("regular", "Flour, sifted twice"),
                    ("regular", ""),
                ]
            ],
        }
    )

    (filename,) = TandoorExporter().export([recipe])
    with open_tandoor_export(filename) as archive:
        payload = json.loads(archive.read("recipe.json"))

    assert payload["steps"][0]["ingredients"] == [
        {
            "food": None,
            "unit": None,
            "amount": 0,
            "note": "You need",
            "is_header": True,
            "no_amount": True,
            "order": 0,
        },
        {
            "food": {"name": "Flour, sifted twice"},
            "unit": {"name": "g"},
            "amount": 2,
            "no_amount": False,
            "order": 1,
        },
    ]
    for row in (1, 3):
        assert (
            f"Skipping Tandoor main ingredient row {row} in recipe {recipe.id.oid}"
            in caplog.text
        )


@pytest.mark.parametrize("selected", [True, False])
def test_local_export_without_cover(selected, minimal, tmp_path, monkeypatch, mocker):
    monkeypatch.chdir(tmp_path)
    recipes = [
        Recipe.model_validate(dict(minimal, _id={"$oid": char * 24}))
        for char in ("a", "b")
    ]
    oid = recipes[0].id.oid
    selection = [recipes[0]] if selected else recipes
    loader = mocker.patch.object(
        workflows,
        "load_recipe_from_repository_by_id"
        if selected
        else "load_kptncook_recipes_from_repository",
        return_value=RepositoryRecipesResult(selection, []),
    )
    download = mocker.patch("kptncook.tandoor.download_image", return_value=b"cover")
    with_images = workflows.export_recipes_to_tandoor(oid if selected else None)
    assert download.call_count == len(selection)
    download.reset_mock()
    download.side_effect = AssertionError("unexpected download")
    lookup = mocker.patch.object(
        Recipe,
        "get_image_url",
        side_effect=AssertionError("unexpected image URL lookup"),
    )
    result = CliRunner().invoke(
        app, ["export-recipes-to-tandoor", "--no-images", *([oid] if selected else [])]
    )
    assert result.exit_code == 0, result.output
    if selected:
        loader.assert_called_with(oid)
    else:
        loader.assert_called_with()
    download.assert_not_called()
    lookup.assert_not_called()
    offline = [p for p in tmp_path.glob("*.zip") if p.name not in with_images]
    assert len(offline) == len(selection)
    expected = set()
    for name in with_images:
        with open_tandoor_export(name) as archive:
            assert archive.read("image.jpg") == b"cover"
            expected.add(archive.read("recipe.json"))
    for path in offline:
        assert path.name in result.output.replace("\n", "")
        with open_tandoor_export(path) as archive:
            assert archive.namelist() == ["recipe.json"]
            expected.remove(archive.read("recipe.json"))
    assert not expected
