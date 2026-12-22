"""Names that moved to other modules stay importable from their old module."""

from importlib import import_module

import pytest

MOVED = {
    ("kptncook.exporter_utils", "kptncook.export_publication"): """
        BatchExportError BudgetedWriter ExportBudget ExportLimitError
        ExportPublicationUncertain ZipContent bounded_export_filename
        move_to_free_target validate_export_batch_size validate_export_id write_zip
        MAX_ARCHIVE_ASSET_BYTES MAX_ARCHIVE_OUTPUT_BYTES MAX_EXPORT_FILENAME_BYTES
        MAX_RANDOM_EXPORT_ATTEMPTS MAX_RECIPES MAX_RECIPE_ASSET_BYTES
        MAX_RECIPE_OUTPUT_BYTES MAX_SEQUENTIAL_EXPORT_ATTEMPTS
    """,
    ("kptncook.mealie", "kptncook.mealie_conversion"): """
        kptncook_to_mealie kptncook_to_mealie_ingredients kptncook_to_mealie_steps
        kptncook_to_mealie_tags
    """,
    ("kptncook.mealie", "kptncook.mealie_models"): """
        IngredientReference MealieModel NameIsIdModel Nutrition Recipe RecipeAsset
        RecipeCategory RecipeFood RecipeIngredient RecipeNote RecipeSettings
        RecipeStep RecipeSummary RecipeTag RecipeTool RecipeUnit RecipeWithImage
        UnitFoodBase
    """,
    ("kptncook.mealie", "kptncook.mealie_organizers"): """
        MealieOrganizerAmbiguityError MealieOrganizerCreateError
    """,
    ("kptncook.services.workflows", "kptncook.services.mealie_sync"): """
        MealieSyncFailure MealieSyncProgress SyncWithMealieResult
        get_kptncook_recipes_from_mealie get_mealie_client sync_with_mealie
        sync_with_mealie_result SYNC_LOCK_TIMEOUT_SECONDS
    """,
}


@pytest.mark.parametrize(
    ("old", "new", "name"),
    [(old, new, name) for (old, new), names in MOVED.items() for name in names.split()],
)
def test_moved_name_is_the_same_object_in_the_old_module(old, new, name):
    assert getattr(import_module(old), name) is getattr(import_module(new), name)


def test_sync_lock_directory_stays_available():
    # conftest redirects the live value in mealie_sync, so only the name counts here.
    from kptncook.services.workflows import SYNC_LOCK_DIR

    assert SYNC_LOCK_DIR.name == "sync-locks"


def test_mealie_organizer_labels_stay_available():
    from kptncook.mealie import ORGANIZER_LABELS

    assert ORGANIZER_LABELS == {
        "units": "unit",
        "foods": "food",
        "organizers/tags": "tag",
    }
