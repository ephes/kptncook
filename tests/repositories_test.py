import json
from datetime import date
import errno
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import kptncook.durability as durability
import kptncook.repositories as repositories_module
from kptncook.repositories import RecipeInDb, RecipeRepository, RepositoryError


def test_no_repository_file_returns_empty_list(tmpdir):
    repo = RecipeRepository(tmpdir)
    assert repo.list() == []


def test_entries_from_json_show_up_in_list(tmpdir):
    today = date.today()
    repo = RecipeRepository(tmpdir)
    data = [
        {"date": str(today), "data": {"title": "test"}},
    ]
    with repo.path.open("w") as f:
        f.write(json.dumps(data))

    [recipe] = repo.list()
    assert recipe.date == today
    assert recipe.data == {"title": "test"}


def test_add_recipe_to_repository(tmpdir):
    repo = RecipeRepository(tmpdir)
    data = {"_id": {"$oid": "1", "title": "test"}}
    recipe = RecipeInDb(date=date.today(), data=data)
    repo.add(recipe)

    [recipe_from_repo] = repo.list()
    assert recipe_from_repo == recipe

    repo.add(recipe)
    assert len(repo.list()) == 1


def test_add_recipe_list_to_repository(tmpdir):
    repo = RecipeRepository(tmpdir)
    data1 = {"_id": {"$oid": "1", "title": "test"}}
    recipe1 = RecipeInDb(date=date.today(), data=data1)
    data2 = {"_id": {"$oid": "2", "title": "test"}}
    recipe2 = RecipeInDb(date=date.today(), data=data2)
    recipes = [recipe1, recipe2]
    repo.add_list(recipes)
    assert len(repo.list()) == 2


@pytest.mark.parametrize("with_expected", [False, True])
def test_identical_batch_preserves_store_and_recovery_generation(
    tmp_path, with_expected
):
    repo = RecipeRepository(tmp_path)
    previous = RecipeInDb(
        date=date(2026, 1, 1), data={"_id": {"$oid": "1"}, "title": "Previous"}
    )
    current = RecipeInDb(
        date=previous.date, data={"_id": {"$oid": "1"}, "title": "Current"}
    )
    repo.add_list([previous])
    stale = repo.list_by_id()
    previous_bytes = repo.path.read_bytes()
    repo.add_list([current])

    paths = (repo.path, repo.backup_path)
    contents = tuple(path.read_bytes() for path in paths)
    identities = tuple(path.stat().st_ino for path in paths)
    assert contents[1] == previous_bytes != contents[0]

    if with_expected:
        with pytest.raises(RepositoryError, match="refresh conflict"):
            repo.add_list([current], expected=stale)
    expected = repo.list_by_id() if with_expected else None
    repo.add_list([current], expected=expected)

    assert tuple(path.read_bytes() for path in paths) == contents
    assert tuple(path.stat().st_ino for path in paths) == identities


@pytest.mark.parametrize(
    ("stored", "incoming"), [(1, True), (0, False), (1, 1.0), ([1], [True])]
)
def test_json_distinct_batch_is_not_treated_as_identical(tmp_path, stored, incoming):
    repo = RecipeRepository(tmp_path)
    day = date(2026, 1, 1)
    repo.add_list([RecipeInDb(date=day, data={"_id": {"$oid": "1"}, "v": stored})])
    repo.add_list([RecipeInDb(date=day, data={"_id": {"$oid": "1"}, "v": incoming})])

    saved = repo.list_by_id()["1"].data["v"]
    assert saved == incoming
    assert type(saved) is type(incoming)
    if isinstance(incoming, list):
        assert type(saved[0]) is type(incoming[0])


def test_needs_to_be_synced(tmpdir):
    repo = RecipeRepository(tmpdir)
    today = date.today()
    assert repo.needs_to_be_synced(today)

    data = {"_id": {"$oid": "1", "title": "test"}}
    recipe = RecipeInDb(date=today, data=data)
    repo.add(recipe)
    assert not repo.needs_to_be_synced(today)


def test_delete_recipe_by_id(tmpdir):
    repo = RecipeRepository(tmpdir)
    data1 = {"_id": {"$oid": "1", "title": "test"}}
    recipe1 = RecipeInDb(date=date.today(), data=data1)
    data2 = {"_id": {"$oid": "2", "title": "test"}}
    recipe2 = RecipeInDb(date=date.today(), data=data2)
    repo.add_list([recipe1, recipe2])

    deleted, missing = repo.delete_by_ids(["1"])
    assert deleted == ["1"]
    assert missing == []
    remaining_ids = [str(recipe.id) for recipe in repo.list()]
    assert remaining_ids == ["2"]


def test_delete_multiple_recipes_by_id(tmpdir):
    repo = RecipeRepository(tmpdir)
    data1 = {"_id": {"$oid": "1", "title": "test"}}
    recipe1 = RecipeInDb(date=date.today(), data=data1)
    data2 = {"_id": {"$oid": "2", "title": "test"}}
    recipe2 = RecipeInDb(date=date.today(), data=data2)
    data3 = {"_id": {"$oid": "3", "title": "test"}}
    recipe3 = RecipeInDb(date=date.today(), data=data3)
    repo.add_list([recipe1, recipe2, recipe3])

    deleted, missing = repo.delete_by_ids(["1", "3"])
    assert deleted == ["1", "3"]
    assert missing == []
    remaining_ids = [str(recipe.id) for recipe in repo.list()]
    assert remaining_ids == ["2"]


def test_delete_recipe_by_id_reports_missing(tmpdir):
    repo = RecipeRepository(tmpdir)
    data = {"_id": {"$oid": "abc", "title": "test"}}
    recipe = RecipeInDb(date=date.today(), data=data)
    repo.add(recipe)

    deleted, missing = repo.delete_by_ids(["missing"])
    assert deleted == []
    assert missing == ["missing"]
    assert len(repo.list()) == 1


def test_add_recipe_uses_atomic_replace(tmpdir, monkeypatch):
    repo = RecipeRepository(tmpdir)
    data = {"_id": {"$oid": "1", "title": "test"}}
    recipe = RecipeInDb(date=date.today(), data=data)
    calls: list[tuple[str, str]] = []
    original_replace = repositories_module.os.replace

    def tracking_replace(src, dst):
        calls.append((str(src), str(dst)))
        return original_replace(src, dst)

    monkeypatch.setattr(repositories_module.os, "replace", tracking_replace)

    repo.add(recipe)

    assert len(calls) == 1
    src, dst = calls[0]
    assert src != str(repo.path)
    assert dst == str(repo.path)
    assert list(repo.path.parent.glob(f".{repo.path.name}.*.tmp")) == []


def test_failed_atomic_replace_keeps_existing_repository(tmpdir, monkeypatch):
    repo = RecipeRepository(tmpdir)
    recipe1 = RecipeInDb(
        date=date.today(), data={"_id": {"$oid": "1", "title": "first"}}
    )
    recipe2 = RecipeInDb(
        date=date.today(), data={"_id": {"$oid": "2", "title": "second"}}
    )
    repo.add(recipe1)
    original_content = repo.path.read_text(encoding="utf-8")
    original_replace = repositories_module.os.replace

    def failing_replace(src, dst):
        if str(dst) == str(repo.path):
            raise OSError("replace failed")
        return original_replace(src, dst)

    monkeypatch.setattr(repositories_module.os, "replace", failing_replace)

    with pytest.raises(repositories_module.RepositoryError, match="Could not write"):
        repo.add(recipe2)

    assert repo.path.read_text(encoding="utf-8") == original_content
    assert repo.backup_path.exists()
    assert repo.backup_path.read_text(encoding="utf-8") == original_content
    assert list(repo.path.parent.glob(f".{repo.path.name}.*.tmp")) == []


def test_backup_contains_previous_repository_state(tmpdir):
    repo = RecipeRepository(tmpdir)
    recipe1 = RecipeInDb(
        date=date.today(), data={"_id": {"$oid": "1", "title": "first"}}
    )
    recipe2 = RecipeInDb(
        date=date.today(), data={"_id": {"$oid": "2", "title": "second"}}
    )
    repo.add(recipe1)
    repo.add(recipe2)

    backup_data = json.loads(repo.backup_path.read_text(encoding="utf-8"))

    assert [entry["data"]["_id"]["$oid"] for entry in backup_data] == ["1"]


def test_add_recipe_uses_advisory_lock(tmpdir, monkeypatch):
    repo = RecipeRepository(tmpdir)
    recipe = RecipeInDb(date=date.today(), data={"_id": {"$oid": "1"}})
    calls: list[object] = []
    original_lock = repositories_module.portalocker.lock
    original_unlock = repositories_module.portalocker.unlock

    def tracking_lock(handle, operation):
        calls.append(operation)
        return original_lock(handle, operation)

    def tracking_unlock(handle):
        calls.append("unlock")
        return original_unlock(handle)

    monkeypatch.setattr(repositories_module.portalocker, "lock", tracking_lock)
    monkeypatch.setattr(repositories_module.portalocker, "unlock", tracking_unlock)

    repo.add(recipe)

    assert calls == [
        repositories_module.portalocker.LOCK_EX
        | repositories_module.portalocker.LOCK_NB,
        "unlock",
    ]


def test_short_store_stage_write_preserves_primary_and_backup(tmp_path, monkeypatch):
    repo = RecipeRepository(tmp_path)
    today = date.today()
    repo.add(RecipeInDb(date=today, data={"_id": {"$oid": "1"}}))
    repo.add(RecipeInDb(date=today, data={"_id": {"$oid": "2"}}))
    main_bytes = repo.path.read_bytes()
    backup_bytes = repo.backup_path.read_bytes()
    temporary = repositories_module.tempfile.NamedTemporaryFile

    def short_temporary(*args, **kwargs):
        stream = temporary(*args, **kwargs)
        if kwargs.get("prefix") == f".{repo.path.name}.":
            write = stream.write
            stream.write = lambda data: write(data[:-1])
        return stream

    monkeypatch.setattr(
        repositories_module.tempfile, "NamedTemporaryFile", short_temporary
    )
    with pytest.raises(RepositoryError, match="Could not write repository file"):
        repo.add(RecipeInDb(date=today, data={"_id": {"$oid": "3"}}))

    assert repo.path.read_bytes() == main_bytes
    assert repo.backup_path.read_bytes() == backup_bytes
    assert list(tmp_path.glob(".*.tmp")) == []


@pytest.mark.parametrize("failure", ["write", "fsync", "replace"])
def test_backup_failure_preserves_both_files(tmp_path, monkeypatch, failure):
    repo = RecipeRepository(tmp_path)
    recipe = RecipeInDb(date=date.today(), data={"_id": {"$oid": "1"}})
    repo.add(recipe)
    main_bytes = repo.path.read_bytes()
    repo.backup_path.write_bytes(b"previous recovery snapshot")
    backup_bytes = repo.backup_path.read_bytes()

    temporary = repositories_module.tempfile.NamedTemporaryFile

    def failing_backup_stage(*args, **kwargs):
        stream = temporary(*args, **kwargs)
        if kwargs.get("prefix") == f".{repo.backup_path.name}.":
            write = stream.write

            def failing_write(data):
                write(data[:1])
                raise OSError("backup stage write failed")

            stream.write = failing_write
        return stream

    original_fsync = repositories_module.os.fsync
    synced_files = 0

    def failing_fsync(fd):
        nonlocal synced_files
        synced_files += 1
        if synced_files == 2:  # Complete staging is synced before the backup.
            raise OSError("fsync failed")
        return original_fsync(fd)

    original_replace = repositories_module.os.replace

    def failing_replace(source, target):
        if target == repo.backup_path:
            raise OSError("replace failed")
        return original_replace(source, target)

    if failure == "write":
        monkeypatch.setattr(
            repositories_module.tempfile, "NamedTemporaryFile", failing_backup_stage
        )
    elif failure == "fsync":
        monkeypatch.setattr(repositories_module.os, "fsync", failing_fsync)
    else:
        monkeypatch.setattr(repositories_module.os, "replace", failing_replace)

    with pytest.raises(repositories_module.RepositoryError, match="backup"):
        repo.add(recipe)
    assert repo.path.read_bytes() == main_bytes
    assert repo.backup_path.read_bytes() == backup_bytes
    assert list(tmp_path.glob(".*.tmp")) == []


def test_backup_is_synced_and_replaced_before_main(tmp_path, monkeypatch):
    repo = RecipeRepository(tmp_path)
    recipe = RecipeInDb(date=date.today(), data={"_id": {"$oid": "1"}})
    repo.add(recipe)
    previous = repo.path.read_bytes()
    events = []
    original_fsync = repositories_module.os.fsync
    original_replace = repositories_module.os.replace

    def tracking_fsync(fd):
        events.append("fsync")
        return original_fsync(fd)

    def tracking_replace(source, target):
        events.append(target)
        if target == repo.path:
            assert repo.backup_path.read_bytes() == previous
        return original_replace(source, target)

    monkeypatch.setattr(repositories_module.os, "fsync", tracking_fsync)
    monkeypatch.setattr(repositories_module.os, "replace", tracking_replace)
    repo.add(recipe)
    assert events[0] == "fsync"
    assert events[1] == "fsync"  # Backup is synced after complete staging.
    assert events[2] == repo.backup_path
    assert events.index(repo.backup_path) < events.index(repo.path)


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"_id": None},
        {"_id": []},
        {"_id": "secret"},
        {"_id": {}},
        {"_id": {"$oid": []}},
        {"_id": {"$oid": {}}},
        {"_id": {"$oid": None}},
        {"_id": {"$oid": ""}},
        {"_id": {"$oid": 1}},
    ],
)
@pytest.mark.parametrize("operation", ["list_by_id", "add", "add_list", "delete"])
def test_malformed_id_preserves_repository(tmp_path, data, operation):
    repo = RecipeRepository(tmp_path)
    original = json.dumps([{"date": "2026-10-12", "data": data}]).encode()
    repo.path.write_bytes(original)
    repo.backup_path.write_bytes(b"recovery")
    valid = RecipeInDb(date=date.today(), data={"_id": {"$oid": "valid"}})
    with pytest.raises(
        repositories_module.RepositoryError, match="record 1.*identifier"
    ) as error:
        if operation == "list_by_id":
            repo.list_by_id()
        elif operation == "add":
            repo.add(valid)
        elif operation == "add_list":
            repo.add_list([valid])
        else:
            repo.delete_by_ids(["valid"])
    assert "secret" not in str(error.value)
    assert repo.path.read_bytes() == original
    assert repo.backup_path.read_bytes() == b"recovery"


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"_id": None},
        {"_id": {"$oid": []}},
        {"_id": {"$oid": 123}},
        {"_id": {"$oid": ""}},
    ],
)
@pytest.mark.parametrize("operation", ["add", "add_list"])
def test_malformed_incoming_id_preserves_repository(tmp_path, data, operation):
    repo = RecipeRepository(tmp_path)
    repo.path.write_bytes(b"[]")
    repo.backup_path.write_bytes(b"recovery")
    invalid = RecipeInDb(date=date.today(), data=data)
    with pytest.raises(repositories_module.RepositoryError, match="invalid identifier"):
        if operation == "add":
            repo.add(invalid)
        else:
            repo.add_list(
                [
                    RecipeInDb(date=date.today(), data={"_id": {"$oid": "valid"}}),
                    invalid,
                ]
            )
    assert repo.path.read_bytes() == b"[]"
    assert repo.backup_path.read_bytes() == b"recovery"
    assert not repo.lock_path.exists()


def test_first_publication_syncs_parent_chain_before_replacing(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    store_dir = root / "new" / "nested" / "store"
    repo = RecipeRepository(store_dir)
    recipe = RecipeInDb(date=date.today(), data={"_id": {"$oid": "1"}})
    sync_calls = []
    ancestor_error = OSError("synthetic ancestor sync failure")
    fail = True

    def sync(directory, **kwargs):
        sync_calls.append((directory, repo.path.exists()))
        if directory == root and fail:
            raise ancestor_error

    monkeypatch.setattr(repositories_module, "fsync_directory", sync)

    with pytest.raises(
        RepositoryError, match="Could not write repository file"
    ) as caught:
        repo.add(recipe)
    assert caught.value.__cause__ is ancestor_error
    assert store_dir.is_dir()
    assert not repo.path.exists()
    assert not repo.backup_path.exists()
    assert not list(store_dir.glob("*.tmp"))

    # A fresh instance must sync the links even though mkdir already ran.
    repo = RecipeRepository(store_dir)
    fail = False
    sync_calls.clear()
    repo.add(recipe)
    assert sync_calls == [
        *((directory, False) for directory in store_dir.parents),
        (store_dir, True),
    ]
    assert repo.list() == [recipe]

    # Once published, updating keeps the usual backup and primary barriers.
    previous = repo.path.read_bytes()
    sync_calls.clear()
    repo.add(RecipeInDb(date=date.today(), data={"_id": {"$oid": "2"}}))
    assert sync_calls == [(store_dir, True), (store_dir, True)]
    assert repo.backup_path.read_bytes() == previous


@pytest.mark.parametrize("open_errno", [errno.EACCES, errno.EPERM])
def test_first_publication_skips_unreadable_preexisting_ancestor(
    tmp_path, monkeypatch, open_errno
):
    root = tmp_path.resolve()
    store_dir = root / "new" / "store"
    repo = RecipeRepository(store_dir)
    recipe = RecipeInDb(date=date.today(), data={"_id": {"$oid": "1"}})
    real_open = os.open
    opened = []

    def open_dir(path, flags, *args, **kwargs):
        if Path(path) == root:
            raise OSError(open_errno, "synthetic traverse-only directory")
        opened.append(Path(path))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(repositories_module.os, "open", open_dir)

    repo.add(recipe)

    assert repo.list() == [recipe]
    assert root not in opened
    assert root.parent in opened
    assert root / "new" in opened


@pytest.mark.parametrize(
    ("platform", "fail_at_root"),
    [("nt", True), ("posix", True), ("nt", False)],
)
def test_first_save_with_missing_ancestor_on_open(
    tmp_path, monkeypatch, platform, fail_at_root
):
    parent = tmp_path.resolve()
    repo = RecipeRepository(parent / "store")
    recipe = RecipeInDb(date=date.today(), data={"_id": {"$oid": "1"}})
    failed_path = Path(parent.anchor) if fail_at_root else parent
    missing = FileNotFoundError(errno.ENOENT, "directory open failed", str(failed_path))

    def open_directory(path, flags):
        if path == failed_path:
            raise missing
        return os.open(path, flags)

    open_call = Mock(side_effect=open_directory)
    monkeypatch.setattr(
        durability,
        "os",
        SimpleNamespace(**(vars(os) | {"name": platform, "open": open_call})),
    )

    if platform == "nt" and fail_at_root:
        repo.add(recipe)
        assert repo.list() == [recipe]
    else:
        with pytest.raises(RepositoryError) as caught:
            repo.add(recipe)
        assert caught.value.__cause__ is missing
        assert not repo.path.exists()
    open_call.assert_any_call(failed_path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))


def test_first_publication_still_fails_on_ancestor_sync_error(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    store_dir = root / "new" / "store"
    repo = RecipeRepository(store_dir)
    recipe = RecipeInDb(date=date.today(), data={"_id": {"$oid": "1"}})
    real_fsync = os.fsync
    sync_error = OSError(errno.EIO, "synthetic ancestor sync failure")

    def fsync(fd):
        if os.path.samestat(os.fstat(fd), os.stat(root)):
            raise sync_error
        real_fsync(fd)

    monkeypatch.setattr(repositories_module.os, "fsync", fsync)

    with pytest.raises(
        RepositoryError, match="Could not write repository file"
    ) as caught:
        repo.add(recipe)
    assert caught.value.__cause__ is sync_error
    assert not repo.path.exists()
