from uuid import uuid4

import httpx
import pytest

import kptncook
from kptncook import _extract_mealie_detail_message
from kptncook.config import settings
from kptncook.http_errors import UserFacingError
from kptncook.mealie import (
    MealieApiClient,
    Recipe,
    RecipeTag,
    RecipeWithImage,
    kptncook_to_mealie,
)
from kptncook.mealie_organizers import TAGS
from kptncook.models import Image
from kptncook.models import Recipe as KptnCookRecipe
from kptncook.services import mealie_sync


def test_parse_empty_mealie_recipe_is_valid():
    mealie_recipe = {}
    assert Recipe.model_validate(mealie_recipe) == Recipe()


def test_parse_mealie_recipe_pydantic_update():
    """
    https://github.com/ephes/kptncook/issues/28
    This recipe raised a pydantic ValidationError after pydantic2 upgrade:
    ValidationError: 2 validation errors for Recipe
    recipe_yield
      Field required [type=missing, input_value={'id': '7fb151b5-7807-4c2... None,
    'lastMade': None}, input_type=dict]
        For further information visit https://errors.pydantic.dev/2.4/v/missing
    nutrition
      Field required [type=missing, input_value={'id': '7fb151b5-7807-4c2... None,
    'lastMade': None}, input_type=dict]
        For further information visit https://errors.pydantic.dev/2.4/v/missing
    """
    mealie_recipe = {
        "id": "9e1f19c2-a087-4834-8cbb-9722ac1e49f3",
        "userId": "fcd14f40-ecc8-4b78-9727-dc9597fc208c",
        "groupId": "c32d7dd5-75c7-4e33-9fb9-f31005b85865",
        "name": "Mediterrane Hühnchen-Quinoa-Bowl",
        "slug": "mediterrane-huhnchen-quinoa-bowl",
        "image": None,
        "recipeYield": "1 Portionen",
        "totalTime": None,
        "prepTime": "30",
        "cookTime": "0",
        "performTime": None,
        "description": "",
        "recipeCategory": [],
        "tags": [
            {
                "id": "d3709045-6618-4faf-bb2d-f9ea6435c64b",
                "name": "kptncook",
                "slug": "kptncook",
            }
        ],
        "tools": [],
        "rating": None,
        "orgURL": None,
        "dateAdded": None,
        "dateUpdated": "2022-12-13T18:21:22.189956",
        "createdAt": None,
        "updateAt": None,
        "lastMade": None,
    }
    recipe = Recipe.model_validate(mealie_recipe)
    assert recipe.name == mealie_recipe["name"]


def test_inventory_validation_errors_are_not_skipped():
    invalid_recipes = [
        {"id": "123", "nutrition": "not a nutrition dict"},
    ]
    with pytest.raises(ValueError, match="inventory.*position 1"):
        MealieApiClient.validate_recipes(invalid_recipes)


def test_upload_asset_follows_redirects(monkeypatch):
    client = MealieApiClient("http://mealie.local/api")
    image = Image(name="step.jpg", url="http://images.kptncook.com/step.jpg")
    seen = {}

    def fake_download(url, follow_redirects=False):
        seen["follow_redirects"] = follow_redirects
        return b"\xff\xd8\xff\xe0synthetic"

    def fake_post(path, data=None, files=None, **kwargs):
        request = httpx.Request("POST", f"http://mealie.local/api{path}")
        return httpx.Response(
            200,
            request=request,
            json={"fileName": "step.jpg", "name": "step", "icon": "mdi-file-image"},
        )

    monkeypatch.setattr("kptncook.mealie.download_image", fake_download)
    client.post = fake_post

    result = client.upload_asset("recipe-slug", image)

    assert seen["follow_redirects"] is True
    assert result["fileName"] == "step.jpg"


def test_mealie_client_reuses_injected_httpx_client():
    shared_client = httpx.Client()
    client = MealieApiClient("http://mealie.local/api", client=shared_client)

    assert client._client is shared_client

    shared_client.close()


def test_login_with_token_preserves_existing_headers():
    client = MealieApiClient("http://mealie.local/api")
    client.headers["Accept"] = "application/json"

    client.login_with_token("token-123")

    assert client.headers["Accept"] == "application/json"
    assert client.headers["authorization"] == "Bearer token-123"


@pytest.mark.parametrize(
    ("source_path", "image_bytes", "extension"),
    [
        ("/cover", b"\x89PNG\r\n\x1a\nsynthetic", "png"),
        ("/cover.jpg", b"RIFF\x10\x00\x00\x00WEBPVP8 synthetic", "webp"),
        ("/cover.png", b"\xff\xd8\xff\xe0synthetic", "jpg"),
    ],
)
def test_cover_image_is_downloaded_and_uploaded(
    monkeypatch, source_path, image_bytes, extension
):
    client = MealieApiClient("http://mealie.local/api")
    recipe = RecipeWithImage(
        name="Test recipe",
        image_url=f"https://images.example{source_path}?kptnkey=KEY",
    )
    downloads = []

    def image_response(request):
        downloads.append(str(request.url))
        if request.url.path == source_path:
            return httpx.Response(302, headers={"Location": "/download"})
        return httpx.Response(200, content=image_bytes)

    images = httpx.AsyncClient(transport=httpx.MockTransport(image_response))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: images)
    seen = {}

    def fake_put(path, **kwargs):
        seen["path"] = path
        seen["kwargs"] = kwargs
        request = httpx.Request("PUT", f"http://mealie.local/api{path}")
        return httpx.Response(200, request=request, json={})

    client.put = fake_put
    client.post = lambda *a, **kw: pytest.fail("Mealie must not scrape the URL")

    client._scrape_image_for_recipe(recipe, "recipe-slug")

    assert downloads == [recipe.image_url, "https://images.example/download"]
    assert seen["path"] == "/recipes/recipe-slug/image"
    assert seen["kwargs"]["files"] == {"image": (f"cover.{extension}", image_bytes)}
    assert seen["kwargs"]["data"] == {"extension": extension}


def test_create_item_uses_json_content_type():
    client = MealieApiClient("http://mealie.local/api")
    tag = RecipeTag(name="quick")
    seen = {}

    def fake_post(path, **kwargs):
        seen["path"] = path
        seen["kwargs"] = kwargs
        request = httpx.Request("POST", f"http://mealie.local/api{path}")
        return httpx.Response(200, request=request, json={"name": "quick"})

    client.post = fake_post

    created = client._create_item(TAGS, tag)

    assert created == {"name": "quick"}
    assert seen["path"] == "/organizers/tags"
    assert seen["kwargs"]["content"] == tag.model_dump_json()
    assert seen["kwargs"]["headers"]["Content-Type"] == "application/json"
    assert "data" not in seen["kwargs"]


def test_update_tag_ids_reuses_existing_tags_case_insensitively(monkeypatch):
    client = MealieApiClient("http://mealie.local/api")
    existing_tag_id = uuid4()
    recipe = Recipe(tags=[RecipeTag(name="dessert")])
    create_calls = []

    def fake_get_all_items(endpoint_name):
        assert endpoint_name == "organizers/tags"
        return [
            {
                "id": str(existing_tag_id),
                "name": "Dessert",
                "slug": "dessert",
            }
        ]

    def fake_create_item(kind, item):
        create_calls.append((kind.endpoint, item.name))
        return {"id": str(uuid4()), "name": item.name, "slug": item.name}

    monkeypatch.setattr(client, "_get_all_items", fake_get_all_items)
    monkeypatch.setattr(client, "_create_item", fake_create_item)

    client._organizers.assign_ids(recipe)

    assert create_calls == []
    assert len(recipe.tags) == 1
    assert recipe.tags[0].id == existing_tag_id
    assert recipe.tags[0].name == "Dessert"


def test_get_mealie_client_uses_token(monkeypatch):
    called = {}

    class FakeClient:
        def __init__(self, base_url, **kwargs):
            self.base_url = base_url

        def login_with_token(self, token):
            called["token"] = token

        def login(self, username, password):
            called["login"] = (username, password)

    monkeypatch.setattr(mealie_sync, "MealieApiClient", FakeClient)
    monkeypatch.setattr(settings, "mealie_api_token", "token-123")
    monkeypatch.setattr(settings, "mealie_username", "user")
    monkeypatch.setattr(settings, "mealie_password", "pass")

    client = kptncook.get_mealie_client()

    assert isinstance(client, FakeClient)
    assert called == {"token": "token-123"}


def test_get_mealie_client_uses_username_password(monkeypatch):
    called = {}

    class FakeClient:
        def __init__(self, base_url, **kwargs):
            self.base_url = base_url

        def login_with_token(self, token):
            called["token"] = token

        def login(self, username, password):
            called["login"] = (username, password)

    monkeypatch.setattr(mealie_sync, "MealieApiClient", FakeClient)
    monkeypatch.setattr(settings, "mealie_api_token", None)
    monkeypatch.setattr(settings, "mealie_username", "user")
    monkeypatch.setattr(settings, "mealie_password", "pass")

    client = kptncook.get_mealie_client()

    assert isinstance(client, FakeClient)
    assert called == {"login": ("user", "pass")}


def test_get_mealie_client_exits_without_credentials(monkeypatch):
    monkeypatch.setattr(settings, "mealie_api_token", None)
    monkeypatch.setattr(settings, "mealie_username", None)
    monkeypatch.setattr(settings, "mealie_password", None)

    with pytest.raises(UserFacingError):
        kptncook.get_mealie_client()


def test_extract_mealie_detail_message_handles_list_response():
    request = httpx.Request("PUT", "http://mealie.local/api/recipes/slug")
    response = httpx.Response(
        422,
        request=request,
        json=[{"loc": ["body", "image_url"], "msg": "missing", "type": "value_error"}],
        headers={"content-type": "application/json"},
    )

    assert _extract_mealie_detail_message(response) is None


def test_extract_mealie_detail_message_reads_detail_message():
    request = httpx.Request("PUT", "http://mealie.local/api/recipes/slug")
    response = httpx.Response(
        409,
        request=request,
        json={"detail": {"message": "Recipe already exists"}},
        headers={"content-type": "application/json"},
    )

    assert _extract_mealie_detail_message(response) == "Recipe already exists"


def test_kptncook_to_mealie_allows_missing_image_url(minimal):
    minimal["imageList"] = []
    recipe = KptnCookRecipe.model_validate(minimal)

    mealie_recipe = kptncook_to_mealie(recipe, api_key="test")

    assert mealie_recipe.image_url is None


def test_delete_via_slug_accepts_empty_response():
    def handle(request):
        assert request.method == "DELETE"
        assert request.url.path == "/api/recipes/test"
        return httpx.Response(204)

    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        client = MealieApiClient("http://mealie.local/api", client=http)
        assert client.delete_via_slug("test") is None
