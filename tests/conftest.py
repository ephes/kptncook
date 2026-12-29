import json
from pathlib import Path

import pytest

from kptncook.config import Settings, clear_settings_cache, settings
from other_process import OtherProcess


@pytest.fixture(autouse=True)
def reset_grouping_settings(monkeypatch, tmp_path):
    # Keep credential admission tests independent of the operator's real .env
    # and shell credentials. Individual tests can supply synthetic values.
    monkeypatch.setitem(Settings.model_config, "env_file", tmp_path / ".env")
    for name in (
        "KPTNCOOK_ACCESS_TOKEN",
        "MEALIE_API_TOKEN",
        "MEALIE_USERNAME",
        "MEALIE_PASSWORD",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("KPTNCOOK_API_KEY", "test-key")
    monkeypatch.setenv("KPTNCOOK_HOME", str(tmp_path / "kptncook-home"))
    # Synthetic image hosts used across the suite; origin refusals are tested
    # explicitly in image_origin_test.py.
    monkeypatch.setenv(
        "KPTNCOOK_IMAGE_HOSTS", "example.test,example.com,images.example"
    )
    clear_settings_cache()
    monkeypatch.setattr(
        "kptncook.services.mealie_sync.SYNC_LOCK_DIR", tmp_path / "sync-locks"
    )
    monkeypatch.setattr(settings, "kptncook_group_ingredients_by_typ", False)
    monkeypatch.setattr(settings, "kptncook_ingredient_group_labels", None)
    yield
    clear_settings_cache()


@pytest.fixture(scope="session")
def _shared_other_process():
    process = OtherProcess()
    yield process
    process.stop()


@pytest.fixture
def other_process(_shared_other_process):
    """A second interpreter that tests share; see ``other_process.py``."""
    yield _shared_other_process
    _shared_other_process.end_test()


@pytest.fixture
def full_recipe():
    example_path = Path(__file__).parent / "fixtures" / "kptncook_example.json"
    with example_path.open("r") as f:
        example = json.load(f)
    return example


@pytest.fixture
def minimal():
    return {
        "_id": {"$oid": "5e5390e2740000cdf1381c64"},
        "localizedTitle": {"de": "Minimal Recipe"},
        "country": "us/de/ww",
        "authorComment": {"de": "Dies ist ein Kommentar"},
        "preparationTime": 20,
        "recipeNutrition": {
            "calories": 100,
            "fat": 10,
            "carbohydrate": 20,
            "protein": 30,
        },
        "steps": [
            {
                "title": {"de": "Alles parat?"},
                "ingredients": [],
                "image": {
                    "name": "REZ_6666_11.jpg",
                    "url": "https://d2am1qai33sroc.cloudfront.net/image/63652er8d4b00007500b0c51d",
                    "type": "step",
                },
            }
        ],
        "imageList": [
            {
                "name": "REZ_1837_Cover.jpg",
                "type": "cover",
                "url": "https://d2am1qai33sroc.cloudfront.net/image/f6813160-68a5-420f-8c77-be9dcc2fa91b",
            },
        ],
        "ingredients": [],
    }
