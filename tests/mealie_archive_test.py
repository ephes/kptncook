"""HTTP-boundary regressions for native Mealie archive creation."""

import io
import json
import logging
import os
import subprocess
import sys
from email.parser import BytesParser
from email.policy import default
from importlib import import_module
from pathlib import Path
from zipfile import ZipFile

import httpx
import pytest
from typer.testing import CliRunner

from kptncook.cli import app
from kptncook.mealie import (
    MealieApiClient,
    RecipeWithImage,
    RecipeStep,
    Recipe,
    RecipeCategory,
    RecipeIngredient,
    RecipeFood,
    RecipeUnit,
    RecipeTag,
    kptncook_to_mealie,
)
from kptncook.models import Image
from kptncook.models import Recipe as KptnCookRecipe
from kptncook.services import mealie_sync
from kptncook.services.repository import RepositoryRecipesResult


def archive_payload(request):
    message = BytesParser(policy=default).parsebytes(
        b"Content-Type: "
        + request.headers["content-type"].encode()
        + b"\r\n\r\n"
        + request.content
    )
    parts = list(message.iter_parts())
    assert len(parts) == 1
    assert parts[0].get_param("name", header="content-disposition") == "archive"
    with ZipFile(io.BytesIO(parts[0].get_payload(decode=True))) as archive:
        assert archive.namelist() == ["recipe.json"]
        return json.loads(archive.read("recipe.json"))


@pytest.mark.parametrize("entrypoint", ["workflow", "sync-with-mealie", "sync"])
def test_interrupted_mealie_import_keeps_progress(monkeypatch, minimal, entrypoint):
    interrupt = KeyboardInterrupt("private transport detail")
    ids = [digit * 24 for digit in "123"]
    recipes = [
        KptnCookRecipe.model_validate({**minimal, "_id": {"$oid": oid}}) for oid in ids
    ]
    stored = {}
    posts = []

    def handle(request):
        path = request.url.path
        if path == "/api/app/about":
            return httpx.Response(200, json={"version": "v3.28.0"})
        if request.method == "POST" and path == "/api/recipes/create/zip":
            extras = archive_payload(request)["extras"]
            oid = extras["kptncook_id"]
            posts.append(oid)
            stored[oid] = {
                "id": "11111111-1111-4111-8111-111111111111",
                "slug": oid,
                "extras": extras,
                "name": "Synthetic",
            }
            if oid == ids[1]:
                raise interrupt
            return httpx.Response(201, json=oid)
        if request.method == "GET" and path.startswith("/api/recipes/"):
            return httpx.Response(200, json=stored[path.rsplit("/", 1)[-1]])
        pytest.fail(f"Unexpected {request.method} {path}")

    monkeypatch.setattr(
        mealie_sync,
        "get_kptncook_recipes_from_mealie",
        lambda _client: list(map(Recipe.model_validate, stored.values())),
    )
    monkeypatch.setattr(
        mealie_sync,
        "load_repository_recipes",
        lambda: RepositoryRecipesResult(recipes, []),
    )
    monkeypatch.setattr(
        mealie_sync,
        "kptncook_to_mealie",
        lambda recipe: RecipeWithImage(
            name="Synthetic",
            extras={"source": "kptncook", "kptncook_id": recipe.id.oid},
        ),
    )
    monkeypatch.setattr(
        import_module("kptncook.cli"), "save_todays_recipes", lambda: None
    )

    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        client = MealieApiClient("https://example.test/api", client=http)
        monkeypatch.setattr(mealie_sync, "get_mealie_client", lambda: client)
        if entrypoint == "workflow":
            with pytest.raises(KeyboardInterrupt) as caught:
                mealie_sync.sync_with_mealie_result()
            assert caught.value is interrupt
            receipt = caught.value.mealie_sync_progress
            assert receipt.created_count == 1
            assert receipt.failed_count == 0
            assert receipt.unverified_recipe_id == ids[1]
        else:
            result = CliRunner().invoke(app, [entrypoint])
            assert result.exit_code == 130
            assert "Confirmed creations: 1. Failed attempts: 0." in result.output
            assert f"Unverified Mealie import for recipe {ids[1]}" in result.output
            assert "private transport detail" not in result.output

        assert posts == ids[:2]
        assert mealie_sync.sync_with_mealie_result().created_count == 1
        assert posts == ids


def _capture_archive_tags():
    stored_tags = [
        {"id": "5edb3a89-69e3-4c2d-96d9-18b72dc285de", "name": "Zesty"},
        {"id": "31748ce4-465f-48af-b222-a84a9d95573e", "name": "Quick"},
        {"id": "77a6cd2f-9368-4d83-95da-2c266781ace2", "name": "Pantry"},
    ]
    archived = {}

    def handle(request):
        path = request.url.path
        if path == "/api/app/about":
            return httpx.Response(200, json={"version": "v3.28.0"})
        if request.method == "GET" and path == "/api/organizers/tags":
            return httpx.Response(200, json={"items": stored_tags, "total_pages": 1})
        if request.method == "POST" and path == "/api/recipes/create/zip":
            archived.update(archive_payload(request))
            return httpx.Response(201, json="synthetic-recipe")
        if request.method == "GET" and path == "/api/recipes/synthetic-recipe":
            return httpx.Response(
                200,
                json={
                    "id": "ac49c559-a816-4a4e-95ca-bea4c21d71bc",
                    "slug": "synthetic-recipe",
                    "name": "Test",
                },
            )
        pytest.fail(f"Unexpected {request.method} {path}")

    recipe = RecipeWithImage(
        name="Test",
        tags=[RecipeTag(name=name) for name in ("zesty", "quick", "zesty", "pantry")],
    )
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        client = MealieApiClient("http://mealie.local/api", client=http)
        client.create_recipe(recipe)
    return archived["tags"]


def test_archive_states_missing_quantity_as_zero(minimal):
    # Mealie up to at least 3.0 fills an absent quantity with 1 ("1 Salz").
    salt = {
        "typ": "regular",
        "localizedTitle": {"de": "Salz"},
        "numberTitle": {"de": "Salz"},
        "category": "spices",
    }
    minimal["ingredients"] = [
        {"ingredient": salt},
        {"quantity": 0.0, "ingredient": salt},
        {
            "quantity": 2.0,
            "measure": "g",
            "ingredient": salt,
        },
    ]
    recipe = kptncook_to_mealie(KptnCookRecipe.model_validate(minimal), "synthetic")
    archived = {}

    def handle(request):
        if request.url.path == "/api/app/about":
            return httpx.Response(200, json={"version": "v2.8.0"})
        archived.update(archive_payload(request))
        return httpx.Response(500)

    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        client = MealieApiClient("http://mealie.local/api", client=http)
        with pytest.raises(httpx.HTTPStatusError):
            client._import_recipe_archive(recipe)

    quantities = [item["quantity"] for item in archived["recipe_ingredient"]]
    assert quantities == [0, 0, 4.0]


@pytest.mark.parametrize("portions", [None, 12])
def test_archive_states_the_servings_the_quantities_are_scaled_to(minimal, portions):
    # Mealie 2.3+ scales from the numeric servings; without them it assumes one.
    minimal["ingredients"] = [
        {
            "quantity": 2.0,
            "measure": "g",
            "ingredient": {
                "typ": "regular",
                "localizedTitle": {"de": "Salz"},
                "numberTitle": {"de": "Salz"},
                "category": "spices",
            },
        }
    ]
    minimal["fixedPortionCount"] = portions
    expected = portions if portions is not None else 2
    recipe = kptncook_to_mealie(KptnCookRecipe.model_validate(minimal), "synthetic")
    archived = {}

    def handle(request):
        if request.url.path == "/api/app/about":
            return httpx.Response(200, json={"version": "v3.33.0"})
        archived.update(archive_payload(request))
        return httpx.Response(500)

    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        client = MealieApiClient("http://mealie.local/api", client=http)
        with pytest.raises(httpx.HTTPStatusError):
            client._import_recipe_archive(recipe)

    assert archived["recipe_servings"] == expected
    assert archived["recipe_yield"] == f"{expected} Portionen"
    assert archived["recipe_ingredient"][0]["quantity"] == 2.0 * expected
    assert recipe.model_dump(by_alias=True)["recipeServings"] == expected


def test_archive_tag_substitution_preserves_first_source_order_across_hash_seeds():
    script = (
        "import json; from mealie_archive_test import _capture_archive_tags; "
        "print(json.dumps(_capture_archive_tags()))"
    )
    payloads = [
        json.loads(
            subprocess.check_output(
                [sys.executable, "-c", script],
                cwd=Path(__file__).parent,
                env=os.environ | {"PYTHONHASHSEED": seed},
                text=True,
            )
        )
        for seed in ("1", "2")
    ]
    assert payloads[0] == payloads[1]
    assert payloads[0] == [
        {"id": "5edb3a89-69e3-4c2d-96d9-18b72dc285de", "name": "Zesty"},
        {"id": "31748ce4-465f-48af-b222-a84a9d95573e", "name": "Quick"},
        {"id": "77a6cd2f-9368-4d83-95da-2c266781ace2", "name": "Pantry"},
    ]


@pytest.mark.parametrize(
    ("version", "endpoint"),
    [
        ("v1.12.0", "/api/recipes/create-from-zip"),
        ("1.12.0", "/api/recipes/create-from-zip"),
        ("v3.28.0", "/api/recipes/create/zip"),
        # Unrecognized versions fall back to the current import route.
        ("nightly", "/api/recipes/create/zip"),
    ],
)
def test_archive_import_has_identity_and_preserves_assigned_name(version, endpoint):
    calls = []
    stored = {}

    def handle(request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/app/about":
            return httpx.Response(200, json={"version": version})
        if request.method == "POST" and request.url.path == endpoint:
            stored.update(archive_payload(request))
            assert stored["extras"] == {
                "source": "kptncook",
                "kptncook_id": "second-id",
            }
            assert "id" not in stored
            assert "user_id" not in stored
            assert "group_id" not in stored
            assert "slug" not in stored
            assert "image_url" not in stored
            assert "image" not in stored["recipe_instructions"][0]
            return httpx.Response(201, json="same-title-1")
        if request.method == "GET" and request.url.path == "/api/recipes/same-title-1":
            return httpx.Response(
                200,
                json={
                    "id": "ac49c559-a816-4a4e-95ca-bea4c21d71bc",
                    "name": "Same title (1)",
                    "slug": "same-title-1",
                    "extras": stored["extras"] | {"group_id": "owner"},
                    "recipeInstructions": [{"text": "Mix", "ingredientReferences": []}],
                    "recipeIngredient": [],
                },
            )
        pytest.fail(f"Unexpected mutation/request: {request.method} {request.url}")

    recipe = RecipeWithImage(
        name="Same title",
        slug="stale-source-slug",
        id="657d0eb6-b70d-4f50-9c5b-fb9551b2cbef",
        recipe_instructions=[RecipeStep(text="Mix")],
        extras={"source": "kptncook", "kptncook_id": "second-id"},
    )
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        client = MealieApiClient("http://mealie.local/api", client=http)
        result = client.create_recipe(recipe)
    assert result.name == "Same title (1)"
    assert result.slug == "same-title-1"
    assert result.recipe_instructions[0].text == "Mix"
    assert result.extras.items() >= recipe.extras.items()
    assert len([call for call in calls if call[0] == "POST"]) == 1
    assert stored["recipe_instructions"][0]["text"] == "Mix"


@pytest.mark.parametrize("failure", ["timeout", "bad-json", "bad-recipe"])
def test_ambiguous_archive_outcome_never_retries_or_deletes(failure):
    calls = []

    def handle(request):
        calls.append(request.method)
        if request.url.path == "/api/app/about":
            return httpx.Response(200, json={"version": "v3.28.0"})
        if request.method == "POST":
            archive_payload(request)
            if failure == "timeout":
                raise httpx.ReadTimeout("committed before timeout", request=request)
            if failure == "bad-json":
                return httpx.Response(201, content=b"invalid json")
            return httpx.Response(201, json="created-slug")
        if request.method == "GET":
            return httpx.Response(200, json={"nutrition": "invalid"})
        pytest.fail("An ambiguous outcome must not delete or retry")

    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        client = MealieApiClient("http://mealie.local/api", client=http)
        with pytest.raises((httpx.ReadTimeout, ValueError)):
            client.create_recipe(
                RecipeWithImage(name="Test", extras={"kptncook_id": "id"})
            )
    assert calls.count("POST") == 1
    assert "DELETE" not in calls


@pytest.mark.parametrize(
    "failed_operation",
    ["cover", "unsupported-cover", "asset", "patch", "malformed-asset"],
)
def test_media_failures_leave_core_import_successful(failed_operation):
    calls = []
    instruction = {
        "id": "027cd7bf-7c36-44c1-a4d2-970e5e3fdabc",
        "text": "Mix",
        "title": "Preparation",
        "ingredientReferences": [],
    }

    def handle(request):
        calls.append((request.method, request.url.path))
        path = request.url.path
        if path == "/api/app/about":
            return httpx.Response(200, json={"version": "v3.28.0"})
        if path == "/api/recipes/create/zip":
            archive_payload(request)
            return httpx.Response(201, json="test-1")
        if request.method == "GET" and path == "/api/recipes/test-1":
            return httpx.Response(
                200,
                json={
                    "id": "ac49c559-a816-4a4e-95ca-bea4c21d71bc",
                    "name": "Test (1)",
                    "slug": "test-1",
                    "extras": {"source": "kptncook", "kptncook_id": "id"},
                    "recipeInstructions": [instruction],
                    "assets": [],
                },
            )
        if path.endswith("/image"):
            return httpx.Response(500 if failed_operation == "cover" else 200, json={})
        if path.endswith("/assets"):
            if failed_operation == "asset":
                return httpx.Response(500)
            if failed_operation == "malformed-asset":
                return httpx.Response(200, json={})
            return httpx.Response(
                200,
                json={"fileName": "step.jpg", "name": "step", "icon": "mdi-file-image"},
            )
        if request.method == "PATCH":
            payload = json.loads(request.content)
            assert set(payload) == {"recipeInstructions"}
            patched = payload["recipeInstructions"][0]
            assert patched["id"] == instruction["id"]
            assert patched["title"] == "Preparation"
            assert patched["text"].startswith("Mix <img")
            assert (
                "ac49c559-a816-4a4e-95ca-bea4c21d71bc/assets/step.jpg"
                in patched["text"]
            )
            return httpx.Response(
                500 if failed_operation == "patch" else 200,
                json={
                    "name": "Test (1)",
                    "slug": "test-1",
                    "recipeInstructions": [patched],
                    "extras": {"source": "kptncook", "kptncook_id": "id"},
                },
            )
        pytest.fail(f"Unexpected {request.method} {path}")

    recipe = RecipeWithImage(
        name="Test",
        image_url="https://images.example/cover.jpg",
        extras={"source": "kptncook", "kptncook_id": "id"},
        recipe_instructions=[
            RecipeStep(
                text="Mix",
                image=Image(name="step.jpg", url="https://images.example/step.jpg"),
            )
        ],
    )
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        client = MealieApiClient("http://mealie.local/api", client=http)
        # Only the external image download is replaced; Mealie HTTP remains real.
        with pytest.MonkeyPatch.context() as patch:
            cover = (
                b"<html>not an image</html>"
                if failed_operation == "unsupported-cover"
                else b"\xff\xd8\xff\xe0synthetic"
            )
            patch.setattr(
                "kptncook.mealie.download_image",
                lambda url, **kw: (
                    cover
                    if url.endswith("/cover.jpg")
                    else b"\xff\xd8\xff\xe0synthetic"
                ),
            )
            result = client.create_recipe(recipe)
    assert result.slug == "test-1"
    assert result.extras["kptncook_id"] == "id"
    assert not any(method == "DELETE" for method, _ in calls)
    # The only PUT is the cover upload; the recipe itself is never replaced.
    expected_puts = (
        [] if failed_operation == "unsupported-cover" else ["/api/recipes/test-1/image"]
    )
    assert [path for method, path in calls if method == "PUT"] == expected_puts
    if failed_operation in {"asset", "malformed-asset"}:
        assert not any(method == "PATCH" for method, _ in calls)


def test_media_warning_failure_keeps_receipt_and_processes_later_steps(mocker):
    stored = {
        "id": "ac49c559-a816-4a4e-95ca-bea4c21d71bc",
        "name": "Test",
        "slug": "test-1",
        "extras": {"source": "kptncook", "kptncook_id": "synthetic"},
        "recipeInstructions": [{"text": "Mix"}, {"text": "Serve"}],
    }
    recipe = RecipeWithImage(
        name="Test",
        extras=stored["extras"],
        recipe_instructions=[
            RecipeStep(
                text=text,
                image=Image(
                    name=f"{name}.jpg", url=f"https://images.example/{name}.jpg"
                ),
            )
            for text, name in [("Mix", "mix"), ("Serve", "serve")]
        ],
    )
    uploads = []

    def upload(slug, image):
        uploads.append((slug, image.name))
        if image.name == "step-01-mix.jpg":
            raise OSError("synthetic step failure")
        return {"fileName": "serve.jpg"}

    def handle(request):
        assert request.url.path == "/api/recipes/test-1"
        if request.method == "GET":
            return httpx.Response(200, json=stored)
        assert request.method == "PATCH"
        return httpx.Response(200, json=stored | json.loads(request.content))

    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        client = MealieApiClient("http://mealie.local/api", client=http)
        mocker.patch.object(client, "_get_archive_endpoint")
        mocker.patch.object(client, "_import_recipe_archive", return_value=stored)
        mocker.patch.object(
            client,
            "_scrape_image_for_recipe",
            side_effect=OSError("synthetic cover failure"),
        )
        mocker.patch.object(client, "upload_asset", side_effect=upload)
        warning = mocker.patch.object(
            logging.getLogger("kptncook.mealie"), "warning", side_effect=RuntimeError
        )
        organizer_index = {"synthetic": []}
        client._organizers._index["organizers/tags"] = organizer_index

        result = client.create_recipe(recipe)
        assert client._organizers._index["organizers/tags"] is organizer_index

    assert uploads == [("test-1", "step-01-mix.jpg"), ("test-1", "step-02-serve.jpg")]
    assert str(result.id) == stored["id"]
    assert result.slug == stored["slug"]
    assert result.extras == stored["extras"]
    assert result.recipe_instructions[0].text == "Mix"
    assert result.recipe_instructions[1].text.startswith("Serve <img")
    assert warning.call_args_list == [
        mocker.call("Skipping cover image for recipe %s (%s)", "test-1", "OSError"),
        mocker.call("Skipping step image for recipe %s (%s)", "test-1", "OSError"),
    ]


@pytest.mark.parametrize(
    "extras", [{}, {"source": "kptncook", "kptncook_id": "wrong-id"}]
)
def test_import_response_without_matching_identity_is_reported_not_deleted(extras):
    calls = []

    def handle(request):
        calls.append(request.method)
        if request.url.path == "/api/app/about":
            return httpx.Response(200, json={"version": "v3.28.0"})
        if request.method == "POST":
            archive_payload(request)
            return httpx.Response(201, json="test")
        if request.method == "GET":
            return httpx.Response(200, json={"slug": "test", "extras": extras})
        pytest.fail("Missing identity must not cause destructive rollback")

    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        client = MealieApiClient("http://mealie.local/api", client=http)
        with pytest.raises(ValueError, match="identity"):
            client.create_recipe(
                RecipeWithImage(
                    name="Test",
                    extras={"source": "kptncook", "kptncook_id": "expected-id"},
                )
            )
    assert calls.count("POST") == 1
    assert "DELETE" not in calls


def test_categorized_recipe_remains_in_identity_inventory():
    raw = {
        "id": "e7155bb5-968e-441d-98cd-cdc0bc2b336d",
        "name": "Categorized",
        "slug": "categorized",
        "recipeCategory": [
            {
                "id": "8ef9b0d1-1ee2-435a-8ad0-0e80e86a6325",
                "name": "Dinner",
                "slug": "dinner",
            }
        ],
        "extras": {"source": "kptncook", "kptncook_id": "stored-id"},
    }
    recipes = MealieApiClient.validate_recipes([raw])
    assert len(recipes) == 1
    recipe = recipes[0]
    assert recipe.extras["kptncook_id"] == "stored-id"
    assert isinstance(recipe.recipe_category[0], RecipeCategory)
    assert recipe.recipe_category[0].name == "Dinner"
    assert recipe.model_dump(mode="json")["recipe_category"][0]["slug"] == "dinner"
    assert (
        recipe.model_dump(mode="json", by_alias=True)["recipeCategory"][0]["slug"]
        == "dinner"
    )
    assert Recipe(recipe_category=["Dinner"]).recipe_category == ["Dinner"]


@pytest.mark.parametrize(
    "about_status, about", [(503, {"version": "v3.28.0"}), (200, {})]
)
def test_version_discovery_failure_does_not_mutate_entities(about_status, about):
    writes = []

    def handle(request):
        if request.method != "GET":
            writes.append((request.method, request.url.path))
            return httpx.Response(
                201,
                json={
                    "id": "ec426fd2-fc76-4870-b1ae-18e9afde1295",
                    "name": json.loads(request.content)["name"],
                },
            )
        if request.url.path == "/api/app/about":
            return httpx.Response(about_status, json=about)
        return httpx.Response(200, json={"items": [], "total_pages": 1})

    recipe = RecipeWithImage(
        name="Test",
        tags=[RecipeTag(name="new tag")],
        recipe_ingredient=[
            RecipeIngredient(
                unit=RecipeUnit(name="spoon"), food=RecipeFood(name="flour")
            )
        ],
    )
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        client = MealieApiClient("http://mealie.local/api", client=http)
        with pytest.raises((httpx.HTTPStatusError, KeyError)):
            client.create_recipe(recipe)
    assert writes == []


@pytest.mark.parametrize(
    "name, body, extension",
    [
        ("step.jpg", b"\x89PNG\r\n\x1a\nsynthetic", "png"),
        ("step", b"RIFF\x04\x00\x00\x00WEBP", "webp"),
        ("step.jpg", b"<html>synthetic</html>", None),
    ],
)
def test_step_asset_upload_uses_downloaded_format(
    monkeypatch, caplog, name, body, extension
):
    stored = {
        "id": "ac49c559-a816-4a4e-95ca-bea4c21d71bc",
        "slug": "synthetic",
        "recipeInstructions": [{"text": "Mix"}],
    }
    uploads = []

    def handle(request):
        if request.url.path.endswith("/assets"):
            uploads.append(request)
            return httpx.Response(200, json={"fileName": f"step.{extension}"})
        if request.method == "PATCH":
            return httpx.Response(200, json=stored | json.loads(request.content))
        return httpx.Response(200, json=stored)

    source = RecipeWithImage(
        recipe_instructions=[
            RecipeStep(
                text="Mix", image=Image(name=name, url="https://example.test/image")
            )
        ]
    )
    monkeypatch.setattr("kptncook.mealie.download_image", lambda *args, **kwargs: body)
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        client = MealieApiClient("https://example.test/api", client=http)
        monkeypatch.setattr(client, "_get_archive_endpoint", lambda: None)
        monkeypatch.setattr(client, "_import_recipe_archive", lambda recipe: stored)
        created = client.create_recipe(source)

    if extension is None:
        assert uploads == []
        assert "unsupported image format" in caplog.text
        assert created.recipe_instructions[0].text == "Mix"
        return

    (request,) = uploads
    message = BytesParser(policy=default).parsebytes(
        b"Content-Type: "
        + request.headers["content-type"].encode()
        + b"\r\n\r\n"
        + request.content
    )
    parts = {
        part.get_param("name", header="content-disposition"): part
        for part in message.iter_parts()
    }
    assert parts["extension"].get_payload(decode=True) == extension.encode()
    assert parts["name"].get_payload(decode=True) == b"step-01-step"
    assert parts["file"].get_filename() == f"step-01-step.{extension}"
    assert parts["file"].get_payload(decode=True) == body


def test_step_images_with_the_same_source_name_stay_separate(monkeypatch):
    # Mealie before 3.27 overwrites an asset when a later upload has its name.
    stored = {
        "id": "ac49c559-a816-4a4e-95ca-bea4c21d71bc",
        "slug": "synthetic",
        "recipeInstructions": [{"text": text} for text in ("Mix", "Bake", "Serve")],
    }
    assets = {}

    def handle(request):
        if request.url.path.endswith("/assets"):
            message = BytesParser(policy=default).parsebytes(
                b"Content-Type: "
                + request.headers["content-type"].encode()
                + b"\r\n\r\n"
                + request.content
            )
            parts = {
                part.get_param("name", header="content-disposition"): part
                for part in message.iter_parts()
            }
            filename = parts["file"].get_filename()
            assets[filename] = parts["file"].get_payload(decode=True)
            return httpx.Response(200, json={"fileName": filename})
        if request.method == "PATCH":
            return httpx.Response(200, json=stored | json.loads(request.content))
        return httpx.Response(200, json=stored)

    def image(number, name="REZ_18.jpg"):
        return Image(name=name, url=f"https://example.test/{number}")

    source = RecipeWithImage(
        recipe_instructions=[
            RecipeStep(text="Mix", image=image(1)),
            RecipeStep(text="Bake", image=image(2)),
            # Only the last path component of a source name is used.
            RecipeStep(text="Serve", image=image(3, "nested/REZ_18.jpg")),
        ]
    )
    monkeypatch.setattr(
        "kptncook.mealie.download_image",
        lambda url, **kwargs: b"\xff\xd8\xff" + url.encode(),
    )
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        client = MealieApiClient("https://example.test/api", client=http)
        monkeypatch.setattr(client, "_get_archive_endpoint", lambda: None)
        monkeypatch.setattr(client, "_import_recipe_archive", lambda recipe: stored)
        created = client.create_recipe(source)

    assert assets == {
        f"step-0{number}-REZ_18.jpg": b"\xff\xd8\xff"
        + f"https://example.test/{number}".encode()
        for number in (1, 2, 3)
    }
    for number, step in enumerate(created.recipe_instructions, start=1):
        assert f"/assets/step-0{number}-REZ_18.jpg" in step.text
    # The caller's recipe keeps the names from KptnCook.
    assert source.recipe_instructions[0].image.name == "REZ_18.jpg"
