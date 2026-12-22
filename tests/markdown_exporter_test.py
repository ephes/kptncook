from datetime import date
from pathlib import Path

import pytest
import yaml

from kptncook import export_publication
from kptncook.config import get_settings, settings
from kptncook.http_errors import UserFacingError
from kptncook.markdown_exporter import MarkdownExporter
from kptncook.models import Recipe


def build_recipe(**overrides) -> Recipe:
    """Build a minimal valid Recipe, applying top-level key overrides."""
    payload = {
        "_id": {"$oid": "1"},
        "uid": "abc123",
        "localizedTitle": {"de": "Test Rezept", "en": "Test Recipe"},
        "authorComment": "",
        "preparationTime": 5,
        "cookingTime": 10,
        "recipeNutrition": {
            "calories": 100,
            "protein": 0,
            "fat": 0,
            "carbohydrate": 0,
        },
        "activeTags": [],
        "steps": [
            {
                "title": {"de": "Alles parat?", "en": "All set?"},
                "image": {"name": "img0.jpg", "url": "http://img0", "type": "step"},
            },
            {
                "title": {"de": "Mehl abwiegen.", "en": "Weigh the flour."},
                "image": {"name": "img1.jpg", "url": "http://img1", "type": "step"},
            },
        ],
        "imageList": [],
        "ingredients": [],
    }
    payload.update(overrides)
    return Recipe.model_validate(payload)


def ingredient(quantity, measure, name_de):
    return {
        "quantity": quantity,
        "measure": measure,
        "ingredient": {
            "typ": "regular",
            "uncountableTitle": {"de": name_de},
            "category": "baking",
        },
    }


@pytest.fixture
def exporter():
    # conftest's autouse fixture sets KPTNCOOK_API_KEY / KPTNCOOK_HOME env vars;
    # loading settings here populates the cache the proxy reads from.
    get_settings()
    return MarkdownExporter()


def test_replace_timers_in_step(exporter):
    recipe = build_recipe(
        steps=[
            {
                "title": {"de": "Cook for <timer> then again for <timer>"},
                "image": {"name": "img.jpg", "url": "http://img", "type": "step"},
                "timers": [{"minOrExact": 5}, {"minOrExact": 10}],
            }
        ]
    )
    md = exporter.render_recipe(recipe)
    assert "Cook for 5m then again for 10m" in md


def test_prep_step_is_skipped(exporter):
    md = exporter.render_recipe(build_recipe())
    assert "Alles parat?" not in md
    assert "- Mehl abwiegen." in md


def test_quantities_are_scaled_to_default_servings(exporter):
    recipe = build_recipe(
        ingredients=[
            ingredient(40.0, "g", "Mehl"),
            ingredient(0.06, None, "Rotkohl"),
            ingredient(None, None, "Salz"),
        ],
    )
    md = exporter.render_recipe(recipe)
    # KptnCook quantities are per serving; the default is 2 servings
    assert "servings: 2" in md
    assert "- 80 g Mehl" in md
    assert "- 0.12 Rotkohl" in md
    assert "- Salz" in md


def test_quantities_are_scaled_to_requested_servings():
    get_settings()
    recipe = build_recipe(ingredients=[ingredient(40.0, "g", "Mehl")])
    md = MarkdownExporter(servings=4).render_recipe(recipe)
    assert "servings: 4" in md
    assert "- 160 g Mehl" in md


def test_fixed_portion_count_overrides_requested_servings():
    get_settings()
    recipe = build_recipe(
        fixedPortionCount=12,
        ingredients=[ingredient(0.25, None, "Ei")],
    )
    md = MarkdownExporter(servings=4).render_recipe(recipe)
    # batch recipes are scaled to their fixed portion count, not --servings
    assert "servings: 12" in md
    assert "- 3 Ei" in md


def test_servings_must_be_positive():
    with pytest.raises(ValueError):
        MarkdownExporter(servings=0)


def test_cooktime_omitted_when_missing(exporter):
    recipe = build_recipe()
    recipe.cooking_time = None
    md = exporter.render_recipe(recipe)
    assert 'prepTime: "5m"' in md
    assert "cookTime" not in md


def test_section_headers_follow_language(exporter, monkeypatch):
    monkeypatch.setattr(settings, "kptncook_lang", "de")
    assert "### Zutaten" in exporter.render_recipe(build_recipe())

    monkeypatch.setattr(settings, "kptncook_lang", "en")
    md_en = exporter.render_recipe(build_recipe())
    assert "### Ingredients" in md_en
    assert "### Instructions" in md_en

    # unknown language falls back to English
    monkeypatch.setattr(settings, "kptncook_lang", "xx")
    assert "### Ingredients" in exporter.render_recipe(build_recipe())


def test_tag_filtering_and_transforms(exporter):
    recipe = build_recipe(
        rtype="Vegan",
        activeTags=[
            "spring",
            "comfort_foot",
            "vegan",
            "comfort_food",
            "vegan",
            "diet_vegetarian",
            "main_ingredient_pasta",
            "cooking_time_under_20",
            "kid_friendly",
        ],
    )
    md = exporter.render_recipe(recipe)
    front_matter = yaml.safe_load(md.split("---", 2)[1])
    assert front_matter["tags"] == ["vegan", "season/spring", "comfort_food"]
    assert front_matter["simple"] is True


@pytest.mark.parametrize(
    ("active_tags", "recipe_type", "expected_tags", "expected_simple"),
    [
        ([], None, [], None),
        (None, None, [], None),
        (["under_five_ingredient"], None, [], True),
        (None, "Vegan", ["vegan"], None),
    ],
)
def test_tags_are_a_yaml_list(
    exporter, active_tags, recipe_type, expected_tags, expected_simple
):
    recipe = build_recipe(activeTags=active_tags, rtype=recipe_type)
    md = exporter.render_recipe(recipe)
    front_matter = yaml.safe_load(md.split("---", 2)[1])
    assert front_matter["tags"] == expected_tags
    assert front_matter.get("simple") is expected_simple


def test_link_falls_back_to_recipe_id_when_uid_missing(exporter):
    recipe = build_recipe(uid=None, _id={"$oid": "deadbeef"})
    md = exporter.render_recipe(recipe)
    assert 'link: "https://mobile.kptncook.com/recipe/pinterest/deadbeef"' in md
    assert "/None" not in md


def test_export_writes_one_file_per_recipe():
    get_settings()
    recipe = build_recipe()

    written = MarkdownExporter().export([recipe])

    assert len(written) == 1
    out_path = written[0]
    assert out_path.parent == settings.root / "export_md"
    assert out_path.suffix == ".md"
    assert out_path.exists()
    assert "### Zutaten" in out_path.read_text(encoding="utf-8")


def test_export_reuses_utf8_bytes_at_output_limit(exporter, monkeypatch):
    title = "Crème 日本語 🍋"
    recipe = build_recipe(localizedTitle={"de": title}, steps=[])
    note = exporter.render_recipe(recipe)
    expected = note.encode("utf-8")
    encodings = []

    class RecordedNote(str):
        def encode(self, encoding="utf-8"):
            encoded = super().encode(encoding)
            encodings.append(encoded)
            return encoded

    staged_writes = []
    write_bytes = Path.write_bytes

    def record_write(path, content):
        staged_writes.append(content)
        return write_bytes(path, content)

    monkeypatch.setattr(
        exporter, "render_recipe", lambda *args, **kwargs: RecordedNote(note)
    )
    monkeypatch.setattr(Path, "write_bytes", record_write)
    # The budget includes both the original note and its copy for publication.
    monkeypatch.setattr(
        export_publication, "MAX_RECIPE_OUTPUT_BYTES", 2 * len(expected) - 1
    )
    with pytest.raises(
        export_publication.BatchExportError, match="output byte allowance"
    ):
        exporter.export([recipe])
    assert not list((settings.root / "export_md").glob("*.md"))

    monkeypatch.setattr(
        export_publication, "MAX_RECIPE_OUTPUT_BYTES", 2 * len(expected) + 1
    )
    (path,) = exporter.export([recipe])
    assert title.encode("utf-8") in path.read_bytes()
    assert path.read_bytes() == expected
    assert len(encodings) == len(staged_writes) == 2
    assert all(encoded is staged for encoded, staged in zip(encodings, staged_writes))


def test_export_keeps_batch_start_date_across_midnight(exporter, monkeypatch):
    batch_day = date(2026, 1, 31)
    next_day = date(2026, 2, 1)
    current_day = batch_day

    class Calendar:
        @staticmethod
        def today():
            return current_day

    def download_image(recipe, *, budget):
        nonlocal current_day
        if recipe.id.oid == "2":
            current_day = next_day

    monkeypatch.setattr("kptncook.markdown_exporter.date", Calendar)
    monkeypatch.setattr(exporter, "_download_recipe_image", download_image)
    first = build_recipe(_id={"$oid": "1"})
    second = build_recipe(_id={"$oid": "2"})

    paths = exporter.export([first, second])

    assert [path.read_text(encoding="utf-8").splitlines()[2] for path in paths] == [
        f"date: {batch_day}",
        f"date: {batch_day}",
    ]
    assert exporter.render_recipe(second).splitlines()[2] == f"date: {next_day}"


def test_export_disambiguates_duplicate_titles():
    get_settings()
    # same title, different ids -> must not overwrite each other
    first = build_recipe(_id={"$oid": "1"})
    second = build_recipe(_id={"$oid": "2"})

    written = MarkdownExporter().export([first, second])

    assert len(written) == 2
    assert written[0] != written[1]
    assert all(path.exists() for path in written)


@pytest.mark.parametrize(
    ("body", "suffix"),
    [
        (b"\xff\xd8\xffsynthetic JPEG", ".jpg"),
        (b"\x89PNG\r\n\x1a\nsynthetic PNG", ".png"),
        (b"RIFF\x00\x00\x00\x00WEBPsynthetic WebP", ".webp"),
        (b"<html>Not an image</html>", None),
    ],
)
def test_export_uses_downloaded_image_signature(
    exporter, minimal, monkeypatch, body, suffix
):
    monkeypatch.setattr(
        "kptncook.markdown_exporter.download_image", lambda *a, **kw: body
    )

    [note] = exporter.export([Recipe.model_validate(minimal)])
    text = note.read_text(encoding="utf-8")
    assets = note.parent / "assets"
    if suffix is None:
        assert not assets.exists()
        assert "image:" not in text
        assert "![" not in text
    else:
        [asset] = assets.iterdir()
        assert asset.suffix == suffix
        assert asset.read_bytes() == body
        relative_path = asset.relative_to(note.parent).as_posix()
        assert f'image: "{relative_path}"' in text
        assert f"]({relative_path})" in text


def test_export_handles_secondary_filename_collisions():
    get_settings()
    # "Title" + id "2" would naively become "Title-2", colliding with the first
    # recipe's own title stem -> allocation must keep going until unique
    r1 = build_recipe(localizedTitle={"de": "Title-2"}, _id={"$oid": "1"})
    r2 = build_recipe(localizedTitle={"de": "Title"}, _id={"$oid": "9"})
    r3 = build_recipe(localizedTitle={"de": "Title"}, _id={"$oid": "2"})

    written = MarkdownExporter().export([r1, r2, r3])

    assert len({str(path) for path in written}) == 3
    assert all(path.exists() for path in written)


def test_export_preserves_previous_exports_and_manual_notes(exporter):
    first = build_recipe(_id={"$oid": "1"})
    second = build_recipe(_id={"$oid": "2"})
    [original] = exporter.export([first])
    original.write_text("My handwritten notes", encoding="utf-8")
    [other] = exporter.export([second])
    other_bytes = other.read_bytes()
    [repeated] = exporter.export([second])

    assert original.read_text(encoding="utf-8") == "My handwritten notes"
    assert other.read_bytes() == other_bytes
    assert other.name == "Test Rezept-2.md"
    assert repeated.name == "Test Rezept-2-2.md"
    assert repeated.read_text(encoding="utf-8") == exporter.render_recipe(second)


def test_export_retries_when_another_writer_claims_name(exporter, monkeypatch):
    import os

    original_link = os.link
    claimed = []

    def racing_link(source, target, **kwargs):
        path = get_settings().root / "export_md" / target
        if path.suffix == ".md" and not claimed:
            claimed.append(path)
            path.write_text("Other writer", encoding="utf-8")
        return original_link(source, target, **kwargs)

    monkeypatch.setattr(os, "link", racing_link)
    [written] = exporter.export([build_recipe()])
    assert claimed[0].read_text(encoding="utf-8") == "Other writer"
    assert written.name == "Test Rezept-1.md"


@pytest.fixture(autouse=True)
def offline_images(monkeypatch):
    import httpx

    def unavailable(*args, **kwargs):
        raise httpx.ConnectError("Synthetic unavailable image")

    monkeypatch.setattr("kptncook.markdown_exporter.download_image", unavailable)


def test_export_bounds_recipe_iterables(exporter, monkeypatch):
    monkeypatch.setattr(export_publication, "MAX_RECIPES", 2)
    downloads = []

    def record_download(recipe, **kwargs):
        downloads.append(recipe.id.oid)

    monkeypatch.setattr(exporter, "_download_recipe_image", record_download)
    yielded = []

    def produce(count):
        for index in range(count):
            yielded.append(index)
            yield build_recipe(
                _id={"$oid": str(index)}, localizedTitle={"de": f"Recipe {index}"}
            )

    with pytest.raises(UserFacingError, match="Export batch exceeds 2 recipes"):
        exporter.export(produce(5))
    assert yielded == [0, 1, 2]
    assert downloads == []
    assert not (get_settings().root / "export_md").exists()

    paths = exporter.export(produce(2))
    assert [path.name for path in paths] == ["Recipe 0.md", "Recipe 1.md"]
    assert downloads == ["0", "1"]


@pytest.mark.parametrize("servings", [2, 4])
def test_front_matter_retains_nutrition_per_serving(servings):
    nutrients = {"calories": 100, "protein": 3, "fat": 0, "carbohydrate": 22}
    recipe = build_recipe(recipeNutrition=nutrients)
    note = MarkdownExporter(servings=servings).render_recipe(recipe)
    metadata = yaml.safe_load(note.split("---", 2)[1])
    assert metadata["nutritionPerServing"] == nutrients
    assert metadata["servings"] == servings
