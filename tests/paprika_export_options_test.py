"""Paprika export options --per-recipe and --only-new (synthetic recipes only)."""

import gzip
import json
import os
import zipfile
from datetime import date
from importlib import import_module

import httpx
import pytest
from typer.testing import CliRunner

from kptncook import paprika_history
from kptncook.config import get_settings
from kptncook.export_publication import BatchExportError
from kptncook.http_errors import UserFacingError
from kptncook.models import Recipe
from kptncook.paprika import PaprikaExporter
from kptncook.paprika_history import (
    HISTORY_FILENAME,
    PaprikaHistoryError,
    PaprikaHistoryPublishedError,
    open_export_history,
)
from kptncook.repositories import RecipeInDb
from kptncook.services import repository as repository_service
from kptncook.services import workflows
from kptncook.services.workflows import PaprikaExportResult

# kptncook re-exports the Typer app as ``cli``; import the module itself.
cli = import_module("kptncook.cli")
runner = CliRunner()


def _recipe_data(minimal, index, title=None):
    return dict(
        minimal,
        _id={"$oid": f"{index:024x}"},
        localizedTitle={"de": title or f"Synthetic {index}"},
        # No cover: the exports stay offline and deterministic.
        imageList=[],
    )


def _recipes(minimal, count, title=None):
    return [
        Recipe.model_validate(_recipe_data(minimal, i, title)) for i in range(count)
    ]


def _members(path):
    with zipfile.ZipFile(path) as archive:
        return {
            name: json.loads(gzip.decompress(archive.read(name)))
            for name in archive.namelist()
        }


@pytest.fixture
def home():
    root = get_settings().root
    root.mkdir(parents=True, exist_ok=True)
    return root


@pytest.fixture
def store(monkeypatch, minimal):
    entries = [
        RecipeInDb(date=date.today(), data=_recipe_data(minimal, i)) for i in range(3)
    ]
    monkeypatch.setattr(repository_service, "list_repository_entries", lambda: entries)
    return entries


# --per-recipe


def test_per_recipe_writes_one_single_recipe_archive_each(
    minimal, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    recipes = _recipes(minimal, 2)
    names = PaprikaExporter().export_per_recipe(recipes)
    assert names == ["Synthetic_0.paprikarecipes", "Synthetic_1.paprikarecipes"]
    for recipe, name in zip(recipes, names):
        members = _members(tmp_path / name)
        assert list(members) == [f"recipe_{recipe.id.oid}.paprikarecipe"]
        assert members[f"recipe_{recipe.id.oid}.paprikarecipe"]["name"] == (
            recipe.localized_title.de
        )


def test_per_recipe_same_titles_use_single_recipe_collision_names(
    minimal, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    recipes = _recipes(minimal, 2, title="Same")
    names = PaprikaExporter().export_per_recipe(recipes)
    assert names == [
        "Same.paprikarecipes",
        f"Same-{recipes[1].id.oid}.paprikarecipes",
    ]


def test_per_recipe_failure_keeps_earlier_archives_as_receipts(
    minimal, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    recipes = _recipes(minimal, 3)
    original = PaprikaExporter.get_recipe_as_json_string

    def serialize(self, recipe, **kwargs):
        if recipe.id.oid == recipes[1].id.oid:
            raise OSError("synthetic failure")
        return original(self, recipe, **kwargs)

    monkeypatch.setattr(PaprikaExporter, "get_recipe_as_json_string", serialize)
    with pytest.raises(BatchExportError) as caught:
        PaprikaExporter().export_per_recipe(recipes)
    error = caught.value
    assert error.completed_paths == (tmp_path / "Synthetic_0.paprikarecipes",)
    assert error.failed_recipe_id == recipes[1].id.oid
    assert error.remaining_count == 1
    assert error.unpublished_count == 2
    assert [path.name for path in tmp_path.iterdir() if path.is_file()] == [
        "Synthetic_0.paprikarecipes"
    ]


def test_per_recipe_callback_failure_stops_after_published_archive(
    minimal, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    recipes = _recipes(minimal, 3)
    seen = []

    def on_published(identifier):
        seen.append(identifier)
        if len(seen) == 2:
            raise UserFacingError("synthetic history failure")

    with pytest.raises(BatchExportError) as caught:
        PaprikaExporter().export_per_recipe(recipes, on_published=on_published)
    error = caught.value
    assert seen == [recipes[0].id.oid, recipes[1].id.oid]
    assert [path.name for path in error.completed_paths] == [
        "Synthetic_0.paprikarecipes",
        "Synthetic_1.paprikarecipes",
    ]
    assert error.unpublished_count == 1
    assert "synthetic history failure" in str(error)


# history file


def test_history_records_and_reloads(home):
    with open_export_history(home) as history:
        assert len(history) == 0
        history.record(["a" * 24, "b" * 24])
    document = json.loads((home / HISTORY_FILENAME).read_text())
    assert document["version"] == 1
    assert set(document["recipes"]) == {"a" * 24, "b" * 24}
    with open_export_history(home) as history:
        assert "a" * 24 in history
        assert "c" * 24 not in history
    assert not [p for p in home.iterdir() if p.name.endswith(".tmp")]


@pytest.mark.parametrize(
    "content",
    [
        b"not json",
        b"\xff",
        b'{"version": 1, "recipes": {}, "version": 1}',
        b'{"version": 2, "recipes": {}}',
        b'{"version": true, "recipes": {}}',
        b'{"version": 1, "recipes": []}',
        b'{"version": 1, "recipes": {"abc": 5}}',
        b'{"version": 1, "recipes": {"abc": "not a time"}}',
        b'{"version": 1, "recipes": {"abc": "2026-12-15T09:40:00"}}',
        b'{"version": 1, "recipes": {"abc": "2026-12-15T09:40:00+05:00"}}',
        b'{"version": 1, "recipes": {"abc": "2026-12-15T09:40:00+00:00:00.0000001"}}',
        b'{"version": 1, "recipes": {"abc": "2026-13-15T09:40:00+00:00"}}',
        b'{"version": 1, "recipes": {"": "2026-01-01"}}',
        b'{"version": 1, "recipes": {"\\ud800": "2026-01-01"}}',
        b"[]",
    ],
)
def test_invalid_history_is_refused_and_kept(home, content):
    path = home / HISTORY_FILENAME
    path.write_bytes(content)
    with pytest.raises(PaprikaHistoryError, match="Delete it to start over"):
        with open_export_history(home):
            pass
    assert path.read_bytes() == content


def test_oversized_history_is_refused(home, monkeypatch):
    monkeypatch.setattr(paprika_history, "MAX_HISTORY_BYTES", 10)
    (home / HISTORY_FILENAME).write_text('{"version": 1, "recipes": {}}')
    with pytest.raises(PaprikaHistoryError, match="larger than"):
        with open_export_history(home):
            pass


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_symlinked_history_is_refused(home, tmp_path):
    target = tmp_path / "elsewhere.json"
    target.write_text('{"version": 1, "recipes": {}}')
    (home / HISTORY_FILENAME).symlink_to(target)
    with pytest.raises(PaprikaHistoryError, match="symlink"):
        with open_export_history(home):
            pass


def test_symlink_is_refused_without_o_nofollow(home, tmp_path, monkeypatch):
    # Windows has no O_NOFOLLOW; the name check must refuse the link itself.
    if os.name == "nt":
        pytest.skip("symlinks need privileges on Windows")
    monkeypatch.delattr(paprika_history.os, "O_NOFOLLOW", raising=False)
    target = tmp_path / "elsewhere.json"
    target.write_text('{"version": 1, "recipes": {}}')
    (home / HISTORY_FILENAME).symlink_to(target)
    with pytest.raises(PaprikaHistoryError, match="symlink"):
        with open_export_history(home):
            pass


def test_staging_failure_is_a_history_error(home, monkeypatch):
    def fail_mkstemp(**kwargs):
        raise OSError("synthetic disk full")

    monkeypatch.setattr(paprika_history.tempfile, "mkstemp", fail_mkstemp)
    with open_export_history(home) as history:
        with pytest.raises(PaprikaHistoryError, match="Could not update"):
            history.record(["a" * 24])
    assert not (home / HISTORY_FILENAME).exists()


def test_concurrent_only_new_run_is_refused(home, monkeypatch):
    monkeypatch.setattr(paprika_history, "HISTORY_LOCK_TIMEOUT_SECONDS", 0)
    with open_export_history(home):
        with pytest.raises(PaprikaHistoryError, match="Another"):
            with open_export_history(home):
                pass


def test_failed_replace_keeps_previous_history(home, monkeypatch):
    with open_export_history(home) as history:
        history.record(["a" * 24])
    before = (home / HISTORY_FILENAME).read_bytes()

    def fail_replace(*args):
        raise OSError("synthetic replace failure")

    monkeypatch.setattr(paprika_history.os, "replace", fail_replace)
    with open_export_history(home) as history:
        with pytest.raises(PaprikaHistoryError) as caught:
            history.record(["b" * 24])
        assert "b" * 24 not in history
    assert not isinstance(caught.value, PaprikaHistoryPublishedError)
    assert (home / HISTORY_FILENAME).read_bytes() == before
    assert not [p for p in home.iterdir() if p.name.endswith(".tmp")]


def test_failed_directory_sync_reports_published_history(home, monkeypatch):
    def fail_sync(directory, **kwargs):
        raise OSError("synthetic sync failure")

    monkeypatch.setattr(paprika_history, "fsync_directory", fail_sync)
    with open_export_history(home) as history:
        with pytest.raises(PaprikaHistoryPublishedError, match="uncertain"):
            history.record(["a" * 24])
    document = json.loads((home / HISTORY_FILENAME).read_text())
    assert list(document["recipes"]) == ["a" * 24]


# workflow


def test_default_export_does_not_touch_history(home, store, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = workflows.export_recipes_to_paprika_result(None)
    assert result.filenames == [result.filename] == ["allrecipes.paprikarecipes"]
    assert result.skipped_count == 0
    assert not (home / HISTORY_FILENAME).exists()


def test_only_new_exports_unrecorded_recipes_once(home, store, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    first_id = store[0].id
    with open_export_history(home) as history:
        history.record([first_id])

    result = workflows.export_recipes_to_paprika_result(None, only_new=True)
    assert result.skipped_count == 1
    assert set(_members(tmp_path / result.filename)) == {
        f"recipe_{entry.id}.paprikarecipe" for entry in store[1:]
    }
    with open_export_history(home) as history:
        assert all(entry.id in history for entry in store)

    again = workflows.export_recipes_to_paprika_result(None, only_new=True)
    assert again.filenames == [] and again.filename == ""
    assert again.skipped_count == 3
    assert [p.name for p in tmp_path.iterdir() if p.is_file()] == [result.filename]


def test_only_new_per_recipe_records_each_published_archive(
    home, store, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    recorded = []
    original = paprika_history.PaprikaExportHistory.record

    def record(self, recipe_ids):
        recipe_ids = list(recipe_ids)
        recorded.append(recipe_ids)
        if len(recorded) == 2:
            raise PaprikaHistoryError("synthetic history failure")
        original(self, recipe_ids)

    monkeypatch.setattr(paprika_history.PaprikaExportHistory, "record", record)
    with pytest.raises(BatchExportError) as caught:
        workflows.export_recipes_to_paprika_result(None, per_recipe=True, only_new=True)
    assert recorded == [[store[0].id], [store[1].id]]
    assert len(caught.value.completed_paths) == 2
    monkeypatch.setattr(paprika_history.PaprikaExportHistory, "record", original)
    with open_export_history(home) as history:
        assert store[0].id in history
        assert store[1].id not in history

    result = workflows.export_recipes_to_paprika_result(
        None, per_recipe=True, only_new=True
    )
    assert result.skipped_count == 1
    assert result.filenames == [
        "Synthetic_1-000000000000000000000001.paprikarecipes",
        "Synthetic_2.paprikarecipes",
    ]


def test_only_new_combined_history_failure_names_the_export(
    home, store, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)

    def fail(self, recipe_ids):
        raise PaprikaHistoryError("synthetic history failure.")

    monkeypatch.setattr(paprika_history.PaprikaExportHistory, "record", fail)
    with pytest.raises(UserFacingError) as caught:
        workflows.export_recipes_to_paprika_result(None, only_new=True)
    message = str(caught.value)
    assert "Exported to 'allrecipes.paprikarecipes'." in message
    assert "exports these recipes again" in message
    assert (tmp_path / "allrecipes.paprikarecipes").exists()


def test_only_new_with_selected_recipe_is_refused(home, store):
    with pytest.raises(UserFacingError, match="--only-new applies"):
        workflows.export_recipes_to_paprika_result(store[0].id, only_new=True)
    assert not (home / HISTORY_FILENAME).exists()


# CLI


def test_cli_passes_new_options_to_workflow(mocker):
    workflow = mocker.patch.object(
        cli,
        "export_recipes_to_paprika_workflow",
        return_value=PaprikaExportResult(
            "a.paprikarecipes", [], ["a.paprikarecipes", "b.paprikarecipes"], 4
        ),
    )
    result = runner.invoke(
        cli.app, ["export-recipes-to-paprika", "--per-recipe", "--only-new"]
    )
    assert result.exit_code == 0, result.output
    workflow.assert_called_once_with(None, False, per_recipe=True, only_new=True)
    assert "Skipped 4 recipe(s) already exported to Paprika." in result.output
    assert "2 recipe(s) were exported to:\n a.paprikarecipes\n b.paprikarecipes" in (
        result.output
    )


def test_cli_reports_nothing_new(mocker):
    mocker.patch.object(
        cli,
        "export_recipes_to_paprika_workflow",
        return_value=PaprikaExportResult("", [], [], 3),
    )
    result = runner.invoke(cli.app, ["export-recipes-to-paprika", "--only-new"])
    assert result.exit_code == 0, result.output
    assert "Skipped 3 recipe(s)" in result.output
    assert "No new recipes to export; no file was written." in result.output
    assert "were exported" not in result.output
    assert "The data was exported" not in result.output


def test_cli_end_to_end_only_new(home, store, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    first = runner.invoke(cli.app, ["export-recipes-to-paprika", "--only-new"])
    assert first.exit_code == 0, first.output
    assert "allrecipes.paprikarecipes" in first.output
    second = runner.invoke(cli.app, ["export-recipes-to-paprika", "--only-new"])
    assert second.exit_code == 0, second.output
    assert "Skipped 3 recipe(s)" in second.output
    assert [p.name for p in tmp_path.iterdir() if p.is_file()] == [
        "allrecipes.paprikarecipes"
    ]


# --only-new after a failed cover download


def _status_error(status):
    request = httpx.Request("GET", "https://example.test/cover")
    return httpx.HTTPStatusError(
        "synthetic", request=request, response=httpx.Response(status, request=request)
    )


@pytest.fixture
def cover_store(store, minimal):
    for index, entry in enumerate(store):
        entry.data["imageList"] = [
            {
                "name": "cover.jpg",
                "type": "cover",
                "url": f"https://example.test/cover-{index}",
            }
        ]
    return store


@pytest.mark.parametrize("per_recipe", [False, True])
@pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectError("synthetic"),
        httpx.ReadTimeout("synthetic"),
        _status_error(503),
        _status_error(429),
    ],
    ids=["connect", "timeout", "503", "429"],
)
def test_only_new_retries_recipe_after_temporary_cover_failure(
    home, cover_store, tmp_path, monkeypatch, caplog, per_recipe, failure
):
    monkeypatch.chdir(tmp_path)
    offline = True

    def download(url, **kwargs):
        if offline and "cover-1" in url:
            raise failure
        return b"\xff\xd8\xffsynthetic"

    monkeypatch.setattr("kptncook.paprika.download_image", download)

    def export():
        return workflows.export_recipes_to_paprika_result(
            None, per_recipe=per_recipe, only_new=True
        )

    first = export()
    documents = {
        name: document
        for filename in first.filenames
        for name, document in _members(tmp_path / filename).items()
    }
    failed = f"recipe_{cover_store[1].id}.paprikarecipe"
    assert len(documents) == 3
    assert [name for name, doc in documents.items() if not doc["photo_data"]] == [
        failed
    ]
    assert first.retry_count == 1
    assert '"Synthetic 1"' in caplog.text
    assert "test-key" not in caplog.text
    with open_export_history(home) as history:
        assert [entry.id in history for entry in cover_store] == [True, False, True]

    offline = False
    second = export()
    assert second.skipped_count == 2
    assert second.retry_count == 0
    [filename] = second.filenames
    members = _members(tmp_path / filename)
    assert list(members) == [failed]
    assert members[failed]["photo_data"]
    assert export().filenames == []


@pytest.mark.parametrize(
    "failure",
    [_status_error(404), httpx.RequestError("Image exceeds download size limit")],
    ids=["404", "oversized"],
)
def test_only_new_records_recipe_after_permanent_cover_failure(
    home, cover_store, tmp_path, monkeypatch, failure
):
    monkeypatch.chdir(tmp_path)

    def download(url, **kwargs):
        raise failure

    monkeypatch.setattr("kptncook.paprika.download_image", download)
    result = workflows.export_recipes_to_paprika_result(None, only_new=True)
    assert result.retry_count == 0
    with open_export_history(home) as history:
        assert all(entry.id in history for entry in cover_store)


@pytest.mark.parametrize(
    "failure",
    [httpx.ConnectError("synthetic"), _status_error(404), _status_error(503)],
    ids=["connect", "404", "503"],
)
def test_cover_warning_escapes_control_characters(
    minimal, monkeypatch, caplog, failure
):
    def download(url, **kwargs):
        raise failure

    monkeypatch.setattr("kptncook.paprika.download_image", download)
    data = _recipe_data(minimal, 1, "Soup\r\x1b[2K")
    data["imageList"] = [
        {"name": "c.jpg", "type": "cover", "url": "https://example.test/cover"}
    ]
    PaprikaExporter().get_recipe_as_json_string(Recipe.model_validate(data))
    assert r'"Soup\x0d\x1b[2K"' in caplog.text


def test_cli_reports_covers_to_retry(mocker):
    mocker.patch.object(
        cli,
        "export_recipes_to_paprika_workflow",
        return_value=PaprikaExportResult(
            "a.paprikarecipes", [], ["a.paprikarecipes"], retry_count=2
        ),
    )
    result = runner.invoke(cli.app, ["export-recipes-to-paprika", "--only-new"])
    assert result.exit_code == 0, result.output
    assert (
        "2 recipe(s) were exported without a cover because the download failed. "
        "The next --only-new run exports them again." in result.output
    )
