import base64
import hashlib
import json
import re
import uuid
import zipfile

import httpx
import pytest

from kptncook.models import Recipe
from kptncook.paprika import GeneratedData, PaprikaExporter, paprika_uid


def test_asciify_string():
    p = PaprikaExporter()
    assert (
        p.asciify_string("Süßkartoffeln mit Taboulé & Dip")
        == "Susskartoffeln_mit_Taboule___Dip"
    )
    assert p.asciify_string("Ölige_Ähren") == "Olige_Ahren"


def test_get_cover_img_as_base64_string(full_recipe, mocker):
    p = PaprikaExporter()
    recipe = Recipe.model_validate(full_recipe)
    mocker.patch(
        "kptncook.paprika.download_image",
        return_value=b"foobar",
    )
    cover_info = p.get_cover_img_as_base64_string(recipe=recipe)
    assert isinstance(cover_info, tuple) is True
    assert len(cover_info) == 2

    # no images available for some reason
    recipe.image_list = list()
    assert p.get_cover_img_as_base64_string(recipe=recipe) == (None, None)


def test_get_cover_img_as_base64_string_can_handle_404(full_recipe, mocker):
    p = PaprikaExporter()
    recipe = Recipe.model_validate(full_recipe)
    request = httpx.Request("GET", "https://images.example/missing.jpg")
    response = httpx.Response(404, request=request)
    mocker.patch(
        "kptncook.paprika.download_image",
        side_effect=httpx.HTTPStatusError(
            "Not found", request=request, response=response
        ),
    )
    assert p.get_cover_img_as_base64_string(recipe=recipe) == (None, None)


def test_export_single_recipe(full_recipe, mocker, tmp_path, monkeypatch):
    p = PaprikaExporter()
    recipe = Recipe.model_validate(full_recipe)
    monkeypatch.chdir(tmp_path)
    mocker.patch(
        "kptncook.paprika.download_image",
        return_value=b"foobar",
    )
    p.export(recipes=[recipe])
    expected_file = (
        "Uberbackene_Muschelnudeln_mit_Lachs___Senf_Dill_Sauce.paprikarecipes"
    )
    expected_path = tmp_path / expected_file
    assert expected_path.is_file() is True


def test_export_all_recipes(full_recipe, minimal, mocker, tmp_path, monkeypatch):
    p = PaprikaExporter()
    recipe1 = Recipe.model_validate(full_recipe)
    recipe2 = Recipe.model_validate(minimal)
    monkeypatch.chdir(tmp_path)
    mocker.patch(
        "kptncook.paprika.download_image",
        return_value=b"foobar",
    )
    p.export(recipes=[recipe1, recipe2])
    expected_file = "allrecipes.paprikarecipes"
    expected_path = tmp_path / expected_file
    assert expected_path.is_file() is True


def test_get_cover(minimal):
    p = PaprikaExporter()
    recipe = Recipe.model_validate(minimal)
    assert p.get_cover(image_list=list()) is None

    cover = p.get_cover(image_list=recipe.image_list)
    assert cover.name == "REZ_1837_Cover.jpg"

    with pytest.raises(ValueError):
        p.get_cover(image_list=None)

    with pytest.raises(ValueError):
        p.get_cover(image_list=dict())


def test_render(minimal, mocker):
    # happy path
    recipe = Recipe.model_validate(minimal)
    paprika_exporter = PaprikaExporter()
    generated = GeneratedData("", "", "")
    mocker.patch.object(
        paprika_exporter, "get_generated_data", return_value=generated, autospec=True
    )
    export_data = paprika_exporter.get_export_data(recipes=[recipe])
    [actual] = list(export_data.values())
    print("actual: ", actual)
    expected = {
        "uid": paprika_uid("5e5390e2740000cdf1381c64"),
        "name": "Minimal Recipe",
        "directions": "Alles parat?\n",
        "servings": "2",
        "rating": 0,
        "difficulty": "",
        "ingredients": "",
        "notes": "",
        "description": "",
        "created": "",
        "image_url": "",
        "total_time": "",
        "cook_time": "",
        "prep_time": "20",
        "source": "Kptncook",
        "source_url": "",
        "photo_hash": "",
        "photos": [],
        "photo": "",
        "nutritional_info": "calories: 100\nprotein: 30\nfat: 10\ncarbohydrate: 20\n",
        "photo_data": "",
        "photo_large": None,
        "categories": ["Kptncook"],
    }
    actual_data = json.loads(actual)
    assert re.fullmatch(r"[0-9A-F]{64}", actual_data.pop("hash"))
    assert actual_data == expected


def test_render_expands_timer_placeholders(minimal, mocker):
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
    paprika_exporter = PaprikaExporter()
    generated = GeneratedData("", "", "")
    mocker.patch.object(
        paprika_exporter, "get_generated_data", return_value=generated, autospec=True
    )
    export_data = paprika_exporter.get_export_data(recipes=[recipe])
    [actual] = list(export_data.values())
    data = json.loads(actual)
    assert "15 Min." in data["directions"]
    assert "<timer>" not in data["directions"]


@pytest.mark.usefixtures("offline_generated_data")
def test_preserve_newline(minimal):
    recipe = Recipe.model_validate(minimal)
    recipe.steps[0].title.de = "Alles parat?\n"
    data = json.loads(PaprikaExporter().get_recipe_as_json_string(recipe))
    assert data["directions"] == "Alles parat?\n\n"


def _synthetic_recipe(minimal, oid: str, title: str) -> Recipe:
    data = dict(minimal)
    data["_id"] = {"$oid": oid}
    data["localizedTitle"] = {"de": title}
    return Recipe.model_validate(data)


@pytest.fixture
def offline_generated_data(mocker):
    return mocker.patch.object(
        PaprikaExporter,
        "get_generated_data",
        return_value=GeneratedData(None, None, "2026-01-01 00:00:00"),
    )


@pytest.mark.usefixtures("offline_generated_data")
def test_export_same_titled_recipes_produce_distinct_files(
    minimal, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    p = PaprikaExporter()
    first = _synthetic_recipe(minimal, "aaaaaaaaaaaaaaaaaaaaaaaa", "Synthetic Stew")
    second = _synthetic_recipe(minimal, "bbbbbbbbbbbbbbbbbbbbbbbb", "Synthetic Stew")

    first_name = p.export(recipes=[first])
    second_name = p.export(recipes=[second])

    assert first_name == "Synthetic_Stew.paprikarecipes"
    assert second_name == "Synthetic_Stew-bbbbbbbbbbbbbbbbbbbbbbbb.paprikarecipes"
    assert (tmp_path / first_name).is_file()
    assert (tmp_path / second_name).is_file()


@pytest.mark.usefixtures("offline_generated_data")
def test_export_does_not_clobber_existing_file(minimal, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "Synthetic_Stew.paprikarecipes").write_bytes(b"keep single")
    (tmp_path / "allrecipes.paprikarecipes").write_bytes(b"keep all")
    p = PaprikaExporter()
    first = _synthetic_recipe(minimal, "aaaaaaaaaaaaaaaaaaaaaaaa", "Synthetic Stew")
    second = _synthetic_recipe(minimal, "bbbbbbbbbbbbbbbbbbbbbbbb", "Other Stew")

    single = p.export(recipes=[first])
    combined = p.export(recipes=[first, second])

    assert single == "Synthetic_Stew-aaaaaaaaaaaaaaaaaaaaaaaa.paprikarecipes"
    assert combined == "allrecipes-2.paprikarecipes"
    assert (tmp_path / "Synthetic_Stew.paprikarecipes").read_bytes() == b"keep single"
    assert (tmp_path / "allrecipes.paprikarecipes").read_bytes() == b"keep all"
    assert zipfile.is_zipfile(tmp_path / single)
    assert zipfile.is_zipfile(tmp_path / combined)


@pytest.mark.usefixtures("offline_generated_data")
def test_export_text_roundtrip(full_recipe, minimal, tmp_path, monkeypatch):
    import gzip

    monkeypatch.chdir(tmp_path)
    text = 'Quoted "food" \\folder\t日本語\nnext'
    recipe = Recipe.model_validate(full_recipe)
    recipe.localized_title.de = text
    recipe.steps[0].title.de = text
    recipe.ingredients[0].ingredient.uncountable_title.de = text
    exporter = PaprikaExporter()
    filename = exporter.export([recipe, Recipe.model_validate(minimal)])
    with zipfile.ZipFile(tmp_path / filename) as archive:
        assert len(archive.namelist()) == 2
        data = json.loads(
            gzip.decompress(archive.read(f"recipe_{recipe.id.oid}.paprikarecipe"))
        )
    assert data["name"] == text
    assert data["directions"].startswith(text + "\n")
    assert text in data["ingredients"]


@pytest.mark.usefixtures("offline_generated_data")
@pytest.mark.parametrize("failure", [None, "zip", "move"])
def test_export_cleans_workdir(minimal, tmp_path, monkeypatch, mocker, failure):
    workdir = tmp_path / "temporary"
    workdir.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(workdir))
    monkeypatch.chdir(tmp_path)
    if failure:
        name = "write_zip" if failure == "zip" else "move_to_free_target"
        mocker.patch(f"kptncook.paprika.{name}", side_effect=OSError("injected"))
        with pytest.raises(OSError, match="injected"):
            PaprikaExporter().export([Recipe.model_validate(minimal)])
    else:
        filename = PaprikaExporter().export([Recipe.model_validate(minimal)])
        assert (tmp_path / filename).is_file()
    assert list(workdir.iterdir()) == []


@pytest.mark.usefixtures("offline_generated_data")
def test_missing_cover_is_empty(minimal):
    data = json.loads(
        PaprikaExporter().get_recipe_as_json_string(Recipe.model_validate(minimal))
    )
    assert data["photo"] == ""
    assert data["photo_data"] == ""


def test_uid_is_stable_uppercase_uuid(minimal):
    # Paprika 4 rejects recipes whose uid is not a UUID (e.g. a 24-hex OID).
    recipe = Recipe.model_validate(minimal)
    uid = paprika_uid(recipe.id.oid)
    assert uid == str(uuid.UUID(uid)).upper()
    assert uid == paprika_uid(recipe.id.oid)
    assert uid != paprika_uid(recipe.id.oid, "cover")


def test_uid_namespace_is_pinned():
    # Paprika matches re-imports by uid, so changing the namespace would
    # silently turn every re-import into a duplicate.
    oid = "5e5390e2740000cdf1381c64"
    assert paprika_uid(oid) == "02062649-C4A5-54F4-A593-B3B4D2730C99"
    assert paprika_uid(oid, "cover") == "222A8B37-6314-5878-89D5-C51CA42393B8"


def test_photo_hash_is_sha256_of_image_bytes(minimal, mocker):
    # Paprika 4 rejects a photo unless photo_hash is the uppercase SHA-256
    # of the decoded image bytes.
    image = b"\xff\xd8\xff\xe0 not really a jpeg"
    exporter = PaprikaExporter()
    mocker.patch.object(
        exporter,
        "get_generated_data",
        return_value=GeneratedData(
            "REZ_1_Cover.jpg", base64.b64encode(image).decode(), ""
        ),
        autospec=True,
    )
    recipe = Recipe.model_validate(minimal)
    data = json.loads(exporter.get_recipe_as_json_string(recipe))
    assert data["photo_hash"] == hashlib.sha256(image).hexdigest().upper()
    assert data["photo"] == f"{paprika_uid(recipe.id.oid, 'cover')}.jpg"
    assert base64.b64decode(data["photo_data"]) == image
    assert data["photos"] == []
    assert data["photo_large"] is None


@pytest.mark.parametrize(
    ("cover_name", "suffix"),
    [
        ("REZ_1_Cover.png", ".png"),
        ("REZ_1_Cover.JPEG", ".jpeg"),
        ("cover", ".jpg"),
        # PurePath.suffix is "." for a trailing dot from Python 3.14 on.
        ("cover.", ".jpg"),
        ("cover.exe", ".jpg"),
    ],
)
def test_photo_suffix_follows_cover_name(minimal, mocker, cover_name, suffix):
    exporter = PaprikaExporter()
    mocker.patch.object(
        exporter,
        "get_generated_data",
        return_value=GeneratedData(cover_name, base64.b64encode(b"img").decode(), ""),
        autospec=True,
    )
    recipe = Recipe.model_validate(minimal)
    data = json.loads(exporter.get_recipe_as_json_string(recipe))
    assert data["photo"] == f"{paprika_uid(recipe.id.oid, 'cover')}{suffix}"


def test_content_hash_ignores_export_time(minimal, mocker):
    # created is the export time, so it must not change the content hash.
    exporter = PaprikaExporter()
    mocker.patch.object(
        exporter,
        "get_generated_data",
        side_effect=[
            GeneratedData("", "", "2026-12-04 00:00:00"),
            GeneratedData("", "", "2026-12-05 12:34:56"),
        ],
        autospec=True,
    )
    recipe = Recipe.model_validate(minimal)
    first = json.loads(exporter.get_recipe_as_json_string(recipe))
    second = json.loads(exporter.get_recipe_as_json_string(recipe))
    assert first["created"] != second["created"]
    assert first["hash"] == second["hash"]


def _hash_for(exporter, recipe, cover_bytes):
    generated = GeneratedData(
        "cover.jpg", base64.b64encode(cover_bytes).decode(), "2026-12-07 00:00:00"
    )
    exporter.get_generated_data = lambda **kwargs: generated
    data = json.loads(exporter.get_recipe_as_json_string(recipe))
    return data["uid"], data["hash"]


def test_content_hash_changes_with_recipe_text_and_cover(minimal):
    # Same uid, different content: the hash must not stay the same.
    exporter = PaprikaExporter()
    recipe = Recipe.model_validate(minimal)
    uid, base = _hash_for(exporter, recipe, b"cover one")
    _, other_cover = _hash_for(exporter, recipe, b"cover two")
    changed = Recipe.model_validate(
        dict(minimal, localizedTitle={"de": "Changed title"})
    )
    changed_uid, other_text = _hash_for(exporter, changed, b"cover one")
    assert changed_uid == uid
    assert len({base, other_cover, other_text}) == 3


def test_full_size_photos_are_opt_in(minimal, mocker):
    # Paprika keeps full resolution only for images in photos/photo_large.
    image = b"\xff\xd8\xff\xe0 full size"
    generated = GeneratedData("REZ_1_Cover.jpg", base64.b64encode(image).decode(), "")
    recipe = Recipe.model_validate(minimal)

    default = PaprikaExporter()
    mocker.patch.object(default, "get_generated_data", return_value=generated)
    data = json.loads(default.get_recipe_as_json_string(recipe))
    assert data["photos"] == []
    assert data["photo_large"] is None

    full = PaprikaExporter(full_size_photos=True)
    mocker.patch.object(full, "get_generated_data", return_value=generated)
    data = json.loads(full.get_recipe_as_json_string(recipe))
    large_name = f"{paprika_uid(recipe.id.oid, 'large')}.jpg"
    assert data["photo_large"] == large_name
    assert data["photos"] == [
        {
            "name": "1",
            "filename": large_name,
            "hash": hashlib.sha256(image).hexdigest().upper(),
            "data": data["photo_data"],
        }
    ]


def test_full_size_photos_without_cover_stay_empty(minimal, mocker):
    exporter = PaprikaExporter(full_size_photos=True)
    mocker.patch.object(
        exporter, "get_generated_data", return_value=GeneratedData(None, None, "")
    )
    data = json.loads(
        exporter.get_recipe_as_json_string(Recipe.model_validate(minimal))
    )
    assert data["photos"] == []
    assert data["photo_large"] is None
