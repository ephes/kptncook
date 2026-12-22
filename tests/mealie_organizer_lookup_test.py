"""Organizer lookups refuse ambiguity and read each inventory once per sync."""

import json
from collections import Counter
from email.parser import BytesParser
from email.policy import default
from io import BytesIO
from uuid import UUID, uuid4
from zipfile import ZipFile

import httpx
import pytest

import kptncook.mealie as mealie
from kptncook.mealie import (
    MealieApiClient,
    MealieOrganizerAmbiguityError,
    RecipeFood,
    RecipeIngredient,
    RecipeTag,
    RecipeUnit,
    RecipeWithImage,
)
from kptncook.mealie_organizers import TAGS, UNITS
from kptncook.models import Recipe
from kptncook.services import mealie_sync
from kptncook.services.repository import RepositoryRecipesResult

ORGANIZERS = ("units", "foods", "organizers/tags")


class FakeMealie:
    """A synthetic Mealie that counts requests and inventory rows served."""

    def __init__(self, organizers=None):
        self.organizers = {
            name: list((organizers or {}).get(name, [])) for name in ORGANIZERS
        }
        self.recipes = {}
        self.requests = Counter()
        self.rows_listed = Counter()
        self.writes = []
        self.imported = []

    def handle(self, request):
        path = request.url.path.removeprefix("/api")
        endpoint = path.lstrip("/")
        self.requests[(request.method, endpoint)] += 1
        if path == "/app/about":
            return httpx.Response(200, json={"version": "v3.28.0"})
        if request.method == "GET" and endpoint in ORGANIZERS + ("recipes",):
            rows = (
                list(self.recipes.values())
                if endpoint == "recipes"
                else self.organizers[endpoint]
            )
            self.rows_listed[endpoint] += len(rows)
            return httpx.Response(200, json={"items": rows, "total_pages": 1})
        if request.method == "POST" and endpoint in ORGANIZERS:
            self.writes.append(endpoint)
            item = json.loads(request.content)
            created = {"id": str(uuid4()), "name": item["name"]}
            self.organizers[endpoint].append(created)
            return httpx.Response(201, json=created)
        if request.method == "POST" and path == "/recipes/create/zip":
            self.writes.append("archive")
            message = BytesParser(policy=default).parsebytes(
                b"Content-Type: "
                + request.headers["Content-Type"].encode()
                + b"\r\n\r\n"
                + request.content
            )
            part = next(message.iter_parts())
            with ZipFile(BytesIO(part.get_payload(decode=True))) as archive:
                payload = json.loads(archive.read("recipe.json"))
            self.imported.append(payload)
            slug = f"recipe-{len(self.recipes) + 1}"
            self.recipes[slug] = {
                "id": str(uuid4()),
                "slug": slug,
                "name": payload["name"],
                "extras": payload["extras"],
            }
            return httpx.Response(201, json=slug)
        if request.method == "GET" and path.startswith("/recipes/"):
            return httpx.Response(200, json=self.recipes[path.rsplit("/", 1)[-1]])
        pytest.fail(f"Unexpected {request.method} {path}")


def _recipe(tags=(), foods=(), units=()):
    ingredients = [RecipeIngredient(food=RecipeFood(name=f), unit=None) for f in foods]
    ingredients += [RecipeIngredient(food=None, unit=RecipeUnit(name=u)) for u in units]
    return RecipeWithImage(
        name="Synthetic",
        tags=[RecipeTag(name=t) for t in tags],
        recipe_ingredient=ingredients,
        extras={"source": "kptncook", "kptncook_id": "synthetic"},
    )


def test_recipe_without_a_tag_list_is_imported():
    server = FakeMealie()
    with httpx.Client(transport=httpx.MockTransport(server.handle)) as http:
        client = MealieApiClient("https://mealie.example/api", client=http)
        recipe = _recipe(foods=["Salz"])
        recipe.tags = None
        client.create_recipe(recipe)
    assert server.writes == ["foods", "archive"]
    assert "tags" not in server.imported[0]


@pytest.mark.parametrize("order", [("Vegan", "vegan"), ("vegan", "Vegan")])
def test_ambiguous_existing_tags_refuse_before_any_write(order):
    server = FakeMealie(
        {"organizers/tags": [{"id": str(uuid4()), "name": name} for name in order]}
    )
    with httpx.Client(transport=httpx.MockTransport(server.handle)) as http:
        client = MealieApiClient("https://mealie.example/api", client=http)
        # Units and foods would need creating; the tag ambiguity must stop that.
        recipe = _recipe(tags=["vegan"], foods=["New food"], units=["New unit"])
        with pytest.raises(MealieOrganizerAmbiguityError, match="tag 'vegan'"):
            client.create_recipe(recipe)
    assert server.writes == []


def test_organizer_index_bounds_identity_comparisons_per_name(monkeypatch):
    ids = [str(UUID(int=i, version=4)) for i in range(512)]
    rows = [
        {"name": "VEGAN"},
        *[{"name": "Vegan", "id": organizer_id} for organizer_id in ids],
        {"name": "vegan", "id": ids[0]},
        {"name": "vegan"},
        {"name": "Dessert", "id": ids[0]},
        {"name": "Idless"},
    ]
    comparisons = 0
    original_eq = UUID.__eq__

    def count_comparison(left, right):
        nonlocal comparisons
        comparisons += 1
        return original_eq(left, right)

    monkeypatch.setattr(UUID, "__eq__", count_comparison)
    with httpx.Client(transport=httpx.MockTransport(FakeMealie().handle)) as http:
        client = MealieApiClient("https://mealie.example/api", client=http)
        monkeypatch.setattr(client, "_get_all_items", lambda endpoint: rows)
        index = client._organizers._lookup(TAGS)

        matches = index["vegan"]
        assert [str(tag.id) if tag.id is not None else None for tag in matches] == [
            None,
            *ids,
            None,
        ]
        assert matches[1].name == "Vegan"
        assert str(index["dessert"][0].id) == ids[0]
        with pytest.raises(MealieOrganizerAmbiguityError, match="514 entries"):
            client.create_recipe(_recipe(tags=["vegan"]))
        with pytest.raises(ValueError, match="has no organizer ID"):
            client._organizers._existing(TAGS, "Idless")

    assert comparisons <= len(rows)


def test_ambiguous_existing_foods_refuse_before_any_write():
    server = FakeMealie(
        {"foods": [{"id": str(uuid4()), "name": "Salt"} for _ in range(2)]}
    )
    with httpx.Client(transport=httpx.MockTransport(server.handle)) as http:
        client = MealieApiClient("https://mealie.example/api", client=http)
        with pytest.raises(MealieOrganizerAmbiguityError, match="food 'Salt'"):
            client.create_recipe(_recipe(foods=["Salt"], tags=["new-tag"]))
    assert server.writes == []


def test_unrelated_ambiguity_does_not_block_other_names():
    vegan_ids = [str(uuid4()), str(uuid4())]
    dessert_id = str(uuid4())
    server = FakeMealie(
        {
            "organizers/tags": [
                {"id": vegan_ids[0], "name": "Vegan"},
                {"id": vegan_ids[1], "name": "vegan"},
                {"id": dessert_id, "name": "Dessert"},
            ]
        }
    )
    with httpx.Client(transport=httpx.MockTransport(server.handle)) as http:
        client = MealieApiClient("https://mealie.example/api", client=http)
        client.create_recipe(_recipe(tags=["dessert"]))
    [payload] = server.imported
    assert [tag["id"] for tag in payload["tags"]] == [dessert_id]
    assert server.writes == ["archive"]


def test_exact_and_normalized_matches_keep_existing_ids():
    tag_id, food_id, other_food_id = str(uuid4()), str(uuid4()), str(uuid4())
    server = FakeMealie(
        {
            "organizers/tags": [{"id": tag_id, "name": "Dessert"}],
            # Foods match exactly, so different casing is a different food.
            "foods": [
                {"id": food_id, "name": "Salt"},
                {"id": other_food_id, "name": "salt"},
            ],
        }
    )
    with httpx.Client(transport=httpx.MockTransport(server.handle)) as http:
        client = MealieApiClient("https://mealie.example/api", client=http)
        client.create_recipe(_recipe(tags=["dessert", "DESSERT"], foods=["Salt"]))
    [payload] = server.imported
    assert {tag["id"] for tag in payload["tags"]} == {tag_id}
    assert payload["recipe_ingredient"][0]["food"]["id"] == food_id
    assert server.writes == ["archive"]


@pytest.mark.parametrize(
    ("existing", "requested"),
    [
        ("Main Dish", "main_dish"),
        ("main-dish", "main_dish"),
        ("Crème Brûlée", "creme_brulee"),
    ],
)
def test_tag_with_the_same_mealie_slug_is_reused(existing, requested):
    # Mealie derives a slug from the tag name and allows each slug only once.
    tag_id = str(uuid4())
    server = FakeMealie({"organizers/tags": [{"id": tag_id, "name": existing}]})
    with httpx.Client(transport=httpx.MockTransport(server.handle)) as http:
        client = MealieApiClient("https://mealie.example/api", client=http)
        client.create_recipe(_recipe(tags=[requested, requested.replace("_", "-")]))
    [payload] = server.imported
    assert [(tag["id"], tag["name"]) for tag in payload["tags"]] == [(tag_id, existing)]
    assert server.writes == ["archive"]


def test_tags_without_a_slug_match_only_by_name():
    pasta_id, pizza_id = str(uuid4()), str(uuid4())
    server = FakeMealie(
        {
            "organizers/tags": [
                {"id": pasta_id, "name": "🍝"},
                {"id": pizza_id, "name": "🍕"},
            ]
        }
    )
    with httpx.Client(transport=httpx.MockTransport(server.handle)) as http:
        client = MealieApiClient("https://mealie.example/api", client=http)
        client.create_recipe(_recipe(tags=["🍕"]))
    [payload] = server.imported
    assert [tag["id"] for tag in payload["tags"]] == [pizza_id]


@pytest.mark.parametrize("status", [409, 500])
def test_refused_tag_creation_names_the_tag(status):
    server = FakeMealie()

    def refuse_tag(request):
        if request.method == "POST" and request.url.path.endswith("/organizers/tags"):
            return httpx.Response(
                status, json={"detail": {"message": "This item already exists."}}
            )
        return server.handle(request)

    with httpx.Client(transport=httpx.MockTransport(refuse_tag)) as http:
        client = MealieApiClient("https://mealie.example/api", client=http)
        with pytest.raises(httpx.HTTPStatusError) as caught:
            client.create_recipe(_recipe(tags=["main_dish"]))
    assert caught.value.response.status_code == status
    reason = mealie_sync._describe_mealie_failure(caught.value)
    assert f"HTTP {status} while creating tag 'main_dish' in Mealie" in reason
    assert server.writes == []


def _local_recipes(minimal, count):
    recipes = []
    for number in range(count):
        data = json.loads(json.dumps(minimal))
        data["_id"]["$oid"] = f"{number:024x}"
        data["localizedTitle"]["de"] = f"Recipe {number}"
        recipes.append(Recipe.model_validate(data))
    return recipes


def _converted(recipe):
    number = int(recipe.id.oid, 16)
    # Every recipe adds a new food and reuses all earlier ones.
    return _recipe(
        tags=["kptncook", f"tag-{number % 3}"],
        foods=[f"Food {n}" for n in range(number + 1)],
        units=["g"],
    ).model_copy(
        update={
            "name": f"Recipe {number}",
            "extras": {"source": "kptncook", "kptncook_id": recipe.id.oid},
        }
    )


def _sync(monkeypatch, server, recipes):
    http = httpx.Client(transport=httpx.MockTransport(server.handle))
    monkeypatch.setattr(
        mealie_sync,
        "get_mealie_client",
        lambda: MealieApiClient("https://mealie.example/api", client=http),
    )
    monkeypatch.setattr(
        mealie_sync,
        "load_repository_recipes",
        lambda: RepositoryRecipesResult(recipes, []),
    )
    monkeypatch.setattr(mealie_sync, "kptncook_to_mealie", _converted)
    return mealie_sync.sync_with_mealie_result()


@pytest.mark.parametrize("count", [10, 100])
def test_sync_reads_each_organizer_inventory_once(monkeypatch, minimal, count):
    server = FakeMealie()
    result = _sync(monkeypatch, server, _local_recipes(minimal, count))

    assert result.created_count == count
    assert result.failed_recipes == []
    for endpoint in ORGANIZERS:
        assert server.requests[("GET", endpoint)] == 1
    # Only required creates: one per distinct food, tag and unit.
    assert server.requests[("POST", "foods")] == count
    assert server.requests[("POST", "organizers/tags")] == 1 + min(count, 3)
    assert server.requests[("POST", "units")] == 1
    # Imported recipes reference the IDs Mealie assigned.
    food_ids = {food["name"]: food["id"] for food in server.organizers["foods"]}
    last = server.imported[-1]
    assert [i["food"]["id"] for i in last["recipe_ingredient"] if i.get("food")] == [
        food_ids[f"Food {n}"] for n in range(count)
    ]


def test_next_sync_rereads_remote_organizers(monkeypatch, minimal):
    server = FakeMealie()
    recipes = _local_recipes(minimal, 3)
    _sync(monkeypatch, server, recipes[:2])
    # Someone renames a food in Mealie between syncs.
    renamed = server.organizers["foods"][0]
    renamed_id = renamed["id"]
    server.organizers["foods"][0] = {"id": str(uuid4()), "name": "Food 0"}
    _sync(monkeypatch, server, recipes)

    assert server.requests[("GET", "foods")] == 2
    last = server.imported[-1]
    first_food = last["recipe_ingredient"][0]["food"]
    assert first_food["name"] == "Food 0"
    assert first_food["id"] != renamed_id
    assert first_food["id"] == server.organizers["foods"][0]["id"]


def test_login_and_close_clear_cached_organizers():
    server = FakeMealie({"units": [{"id": str(uuid4()), "name": "g"}]})
    with httpx.Client(transport=httpx.MockTransport(server.handle)) as http:
        client = MealieApiClient("https://mealie.example/api", client=http)
        lookup = {RecipeUnit(name="g")}
        client._organizers.resolve(UNITS, lookup)
        client._organizers.resolve(UNITS, lookup)
        assert server.requests[("GET", "units")] == 1
        client.login_with_token("other-account")
        client._organizers.resolve(UNITS, lookup)
        assert server.requests[("GET", "units")] == 2
        client.close()
        assert client._organizers._index == {}


def test_incomplete_inventory_is_never_cached(monkeypatch):
    calls = []

    def flaky(endpoint_name):
        calls.append(endpoint_name)
        if len(calls) == 1:
            raise mealie.MealieInventoryError("Incomplete Mealie inventory: synthetic")
        return []

    client = MealieApiClient("https://mealie.example/api")
    monkeypatch.setattr(client, "_get_all_items", flaky)
    monkeypatch.setattr(
        client,
        "_create_item",
        lambda kind, item: {"id": str(uuid4()), "name": item.name},
    )
    with pytest.raises(mealie.MealieInventoryError):
        client._organizers.resolve(UNITS, {RecipeUnit(name="g")})
    client._organizers.resolve(UNITS, {RecipeUnit(name="g")})
    assert calls == ["units", "units"]


def test_create_response_for_other_name_stops_before_import():
    server = FakeMealie()
    original = server.handle

    def wrong_name(request):
        if request.method == "POST" and request.url.path == "/api/foods":
            server.writes.append("foods")
            return httpx.Response(201, json={"id": str(uuid4()), "name": "Sugar"})
        return original(request)

    with httpx.Client(transport=httpx.MockTransport(wrong_name)) as http:
        client = MealieApiClient("https://mealie.example/api", client=http)
        with pytest.raises(ValueError, match="different name"):
            client.create_recipe(_recipe(foods=["Salt"]))
        assert "foods" not in client._organizers._index
    assert "archive" not in server.writes


@pytest.mark.parametrize("inventory", ["unique", "missing", "idless", "ambiguous"])
def test_idless_create_requires_one_proven_inventory_match(inventory):
    endpoint = "organizers/tags"
    tag_id = str(uuid4())
    rows = {
        "unique": [{"name": "Vegan", "id": tag_id}],
        "missing": [{"name": "Unrelated", "id": tag_id}],
        "idless": [{"name": "Vegan"}],
        "ambiguous": [
            {"name": "Vegan", "id": tag_id},
            {"name": "vegan", "id": str(uuid4())},
        ],
    }
    server = FakeMealie()

    def handle(request):
        if request.method == "POST" and request.url.path == f"/api/{endpoint}":
            server.writes.append(endpoint)
            server.organizers[endpoint] = rows[inventory]
            return httpx.Response(201, json={"name": "vegan"})
        return server.handle(request)

    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        client = MealieApiClient("https://mealie.example/api", client=http)
        if inventory == "unique":
            client.create_recipe(_recipe(tags=["vegan"]))
            assert server.writes == [endpoint, "archive"]
            assert server.imported[0]["tags"][0]["id"] == tag_id
        else:
            with pytest.raises(ValueError, match="organizer ID"):
                client.create_recipe(_recipe(tags=["vegan"]))
            assert server.writes == [endpoint]
        assert server.requests[("GET", endpoint)] == 2

        if inventory == "idless":
            with pytest.raises(ValueError, match="tag 'vegan' has no organizer ID"):
                client.create_recipe(_recipe(tags=["vegan"]))
            assert server.writes == [endpoint]


def test_failed_conflict_refresh_still_replaces_cached_inventory():
    dessert_id = str(uuid4())
    server = FakeMealie({"organizers/tags": [{"id": dessert_id, "name": "Dessert"}]})
    original = server.handle

    def conflict(request):
        if request.method == "POST" and request.url.path == "/api/organizers/tags":
            server.writes.append("organizers/tags")
            # Someone else added a second Dessert meanwhile; "vegan" stays absent.
            server.organizers["organizers/tags"].append(
                {"id": str(uuid4()), "name": "DESSERT"}
            )
            return httpx.Response(
                409, json={"detail": {"message": "This item already exists."}}
            )
        return original(request)

    with httpx.Client(transport=httpx.MockTransport(conflict)) as http:
        client = MealieApiClient("https://mealie.example/api", client=http)
        with pytest.raises(httpx.HTTPStatusError):
            client.create_recipe(_recipe(tags=["vegan"]))
        # The next recipe must see the ambiguity the refresh revealed.
        with pytest.raises(MealieOrganizerAmbiguityError, match="dessert"):
            client.create_recipe(_recipe(tags=["dessert"]))
    assert "archive" not in server.writes


@pytest.mark.parametrize("failure", ["stale-id", "timeout"])
def test_failed_recipe_retires_organizers_without_replay(failure):
    old_id, new_id = str(uuid4()), str(uuid4())
    server = FakeMealie({"foods": [{"id": old_id, "name": "Salt"}]})
    original = server.handle
    archive_calls = []

    def handle(request):
        if request.method == "POST" and request.url.path.endswith("/create/zip"):
            archive_calls.append(request)
            if len(archive_calls) == 2:
                if failure == "timeout":
                    original(
                        request
                    )  # The server committed before the receipt was lost.
                    raise httpx.ReadTimeout("synthetic lost receipt", request=request)
                return httpx.Response(422, json={"detail": "stale organizer"})
        return original(request)

    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        client = MealieApiClient("https://mealie.example/api", client=http)

        def recipe(number):
            return _recipe(foods=["Salt"]).model_copy(
                update={
                    "extras": {
                        "source": "kptncook",
                        "kptncook_id": f"synthetic-{number}",
                    }
                }
            )

        client.create_recipe(recipe(1))
        server.organizers["foods"] = [{"id": new_id, "name": "Salt"}]
        with pytest.raises((httpx.HTTPStatusError, httpx.ReadTimeout)):
            client.create_recipe(recipe(2))
        assert len(archive_calls) == 2
        client.create_recipe(recipe(3))
    assert len(archive_calls) == 3
    assert server.requests[("GET", "foods")] == 2
    assert server.imported[0]["recipe_ingredient"][0]["food"]["id"] == old_id
    assert server.imported[-1]["recipe_ingredient"][0]["food"]["id"] == new_id
    assert [item["extras"]["kptncook_id"] for item in server.imported] == (
        ["synthetic-1", "synthetic-2", "synthetic-3"]
        if failure == "timeout"
        else ["synthetic-1", "synthetic-3"]
    )
