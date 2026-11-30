"""A mutation must back up the exact admitted primary generation."""

import multiprocessing
import os
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from threading import Event

import pytest

from kptncook.repositories import RecipeInDb, RecipeRepository, RepositoryError


def replacement_attempt(base_dir, kind, operation, result):
    repo = RecipeRepository(Path(base_dir))
    sentinel = repo.base_dir / "outside"
    sentinel.write_bytes(b"outside sentinel")
    original_write = repo._write_models
    replacement_info = None

    def swapped_write(*args, **kwargs):
        nonlocal replacement_info
        if kind == "inplace":
            repo.path.write_bytes(repo.path.read_bytes().replace(b"old", b"alt"))
        else:
            repo.path.unlink(missing_ok=True)
            if kind == "symlink":
                repo.path.symlink_to(sentinel)
            elif kind == "fifo":
                os.mkfifo(repo.path)
            elif kind == "directory":
                repo.path.mkdir()
            elif kind == "generation":
                repo.path.write_bytes(b"[]")
        replacement_info = repo.path.lstat() if repo.path.exists() else None
        return original_write(*args, **kwargs)

    repo._write_models = swapped_write
    try:
        new = RecipeInDb(date=date(2026, 1, 1), data={"_id": {"$oid": "new"}})
        if operation == "add":
            repo.add(new)
        elif operation == "add_list":
            repo.add_list([new])
        else:
            repo.delete_by_ids(["old"])
    except RepositoryError:
        refused = True
    else:
        refused = False
    current = repo.path.lstat() if repo.path.exists() else None
    result.put((refused, current == replacement_info, sentinel.read_bytes()))


@pytest.mark.parametrize("operation", ["add", "add_list", "delete"])
@pytest.mark.parametrize(
    "kind", ["symlink", "fifo", "directory", "generation", "inplace", "missing"]
)
def test_replaced_primary_never_publishes_backup_or_store(tmp_path, kind, operation):
    repo = RecipeRepository(tmp_path)
    repo.add(RecipeInDb(date=date(2026, 1, 1), data={"_id": {"$oid": "old"}}))
    repo.backup_path.write_bytes(b"previous recovery")
    context = multiprocessing.get_context("spawn")
    result = context.Queue()
    process = context.Process(
        target=replacement_attempt, args=(str(tmp_path), kind, operation, result)
    )
    process.start()
    process.join(5)
    if process.is_alive():
        process.terminate()
        process.join(5)
        pytest.fail("Backup source admission blocked on a substituted file")
    assert process.exitcode == 0
    assert result.get(timeout=2) == (True, True, b"outside sentinel")
    assert repo.backup_path.read_bytes() == b"previous recovery"
    assert list(tmp_path.glob(".*.tmp")) == []


def test_new_store_cannot_replace_a_concurrently_created_primary(tmp_path):
    context = multiprocessing.get_context("spawn")
    result = context.Queue()
    repo = RecipeRepository(tmp_path)
    repo.backup_path.write_bytes(b"previous recovery")
    process = context.Process(
        target=replacement_attempt, args=(str(tmp_path), "generation", "add", result)
    )
    process.start()
    process.join(5)
    if process.is_alive():
        process.terminate()
        process.join(5)
        pytest.fail("New-store mutation blocked")
    assert process.exitcode == 0
    assert result.get(timeout=2) == (True, True, b"outside sentinel")
    assert repo.path.read_bytes() == b"[]"
    assert repo.backup_path.read_bytes() == b"previous recovery"


def test_primary_replaced_while_staging_backup_preserves_recovery(
    tmp_path, monkeypatch
):
    from kptncook import repositories

    repo = RecipeRepository(tmp_path)
    repo.add(RecipeInDb(date=date(2026, 1, 1), data={"_id": {"$oid": "old"}}))
    repo.backup_path.write_bytes(b"previous recovery")
    temporary = repositories.tempfile.NamedTemporaryFile

    def replace_while_staging_backup(*args, **kwargs):
        stream = temporary(*args, **kwargs)
        if kwargs.get("prefix") == f".{repo.backup_path.name}.":
            write = stream.write

            def replace_then_write(data):
                staged = tmp_path / "new-primary"
                staged.write_bytes(b"[]")
                os.replace(staged, repo.path)
                return write(data)

            stream.write = replace_then_write
        return stream

    monkeypatch.setattr(
        repositories.tempfile, "NamedTemporaryFile", replace_while_staging_backup
    )
    with pytest.raises(RepositoryError, match="changed"):
        repo.add(RecipeInDb(date=date(2026, 1, 1), data={"_id": {"$oid": "new"}}))
    assert repo.path.read_bytes() == b"[]"
    assert repo.backup_path.read_bytes() == b"previous recovery"
    assert list(tmp_path.glob(".*.tmp")) == []


@pytest.mark.parametrize("kind", ["symlink", "oversized"])
def test_direct_backup_uses_bounded_regular_source(tmp_path, monkeypatch, kind):
    from kptncook import repositories

    repo = RecipeRepository(tmp_path)
    repo.backup_path.write_bytes(b"previous recovery")
    if kind == "symlink":
        outside = tmp_path / "outside"
        outside.write_bytes(b"outside sentinel")
        repo.path.symlink_to(outside)
    else:
        monkeypatch.setattr(repositories, "MAX_STORE_BYTES", 2)
        repo.path.write_bytes(b"[] ")
    with pytest.raises(RepositoryError):
        repo.create_backup()
    assert repo.backup_path.read_bytes() == b"previous recovery"
    assert list(tmp_path.glob(".*.tmp")) == []


def test_direct_backup_serializes_publication_with_writers(tmp_path, monkeypatch):
    from kptncook import repositories

    def entry(oid):
        return RecipeInDb(date=date(2026, 1, 1), data={"_id": {"$oid": oid}})

    repo = RecipeRepository(tmp_path)
    direct = RecipeRepository(tmp_path)
    repo.add(entry("first"))

    backup_ready = Event()
    writer_progress = Event()
    replace = os.replace
    lock = repositories.portalocker.lock

    def pause_first_backup(source, target):
        if target == repo.backup_path and not backup_ready.is_set():
            backup_ready.set()
            assert writer_progress.wait(5)
        return replace(source, target)

    def observe_lock_contention(*args, **kwargs):
        try:
            return lock(*args, **kwargs)
        except repositories.portalocker.exceptions.AlreadyLocked:
            writer_progress.set()
            raise

    def write_twice():
        try:
            repo.add(entry("second"))
            predecessor = repo.path.read_bytes()
            repo.add(entry("third"))
            return predecessor
        finally:
            writer_progress.set()

    monkeypatch.setattr(repositories.os, "replace", pause_first_backup)
    monkeypatch.setattr(repositories.portalocker, "lock", observe_lock_contention)

    with ThreadPoolExecutor(max_workers=2) as pool:
        backup = pool.submit(direct.create_backup)
        assert backup_ready.wait(5)
        writer = pool.submit(write_twice)
        predecessor = writer.result(timeout=5)
        backup.result(timeout=5)

    assert list(repo.list_by_id()) == ["first", "second", "third"]
    assert repo.backup_path.read_bytes() == predecessor


def _replace_after_open(repo, monkeypatch):
    from kptncook import repositories

    real_fstat = repositories.os.fstat
    replaced = False

    def fstat_then_replace(fd):
        nonlocal replaced
        info = real_fstat(fd)
        if not replaced and info.st_ino == repo.path.stat().st_ino:
            replaced = True
            staged = repo.base_dir / "staged.json"
            staged.write_bytes(b"[]")
            os.replace(staged, repo.path)
        return info

    monkeypatch.setattr(repositories.os, "fstat", fstat_then_replace)


def test_reader_keeps_opened_generation_during_atomic_replace(tmp_path, monkeypatch):
    repo = RecipeRepository(tmp_path)
    repo.add(RecipeInDb(date=date(2026, 1, 1), data={"_id": {"$oid": "old"}}))
    _replace_after_open(repo, monkeypatch)
    assert [recipe.data["_id"]["$oid"] for recipe in repo.list()] == ["old"]
    assert repo.path.read_bytes() == b"[]"


def test_mutation_refuses_generation_replaced_after_open(tmp_path, monkeypatch):
    repo = RecipeRepository(tmp_path)
    repo.add(RecipeInDb(date=date(2026, 1, 1), data={"_id": {"$oid": "old"}}))
    repo.backup_path.write_bytes(b"previous recovery")
    _replace_after_open(repo, monkeypatch)
    with pytest.raises(RepositoryError, match="changed"):
        repo.add(RecipeInDb(date=date(2026, 1, 1), data={"_id": {"$oid": "new"}}))
    assert repo.path.read_bytes() == b"[]"
    assert repo.backup_path.read_bytes() == b"previous recovery"
    assert list(tmp_path.glob(".*.tmp")) == []


@pytest.mark.parametrize("operation", ["mutation", "backup"])
def test_short_backup_stage_write_preserves_both_generations(
    tmp_path, monkeypatch, operation
):
    from kptncook import repositories

    repo = RecipeRepository(tmp_path)
    repo.add(RecipeInDb(date=date(2026, 1, 1), data={"_id": {"$oid": "first"}}))
    repo.add(RecipeInDb(date=date(2026, 1, 1), data={"_id": {"$oid": "second"}}))
    primary_bytes = repo.path.read_bytes()
    backup_bytes = repo.backup_path.read_bytes()
    third = RecipeInDb(date=date(2026, 1, 1), data={"_id": {"$oid": "third"}})
    write = repo.create_backup if operation == "backup" else lambda: repo.add(third)
    temporary = repositories.tempfile.NamedTemporaryFile

    def short_backup(*args, **kwargs):
        stream = temporary(*args, **kwargs)
        if kwargs.get("prefix") == f".{repo.backup_path.name}.":
            write_bytes = stream.write
            stream.write = lambda data: write_bytes(data[:-1])
        return stream

    with monkeypatch.context() as patch:
        patch.setattr(repositories.tempfile, "NamedTemporaryFile", short_backup)
        with pytest.raises(
            RepositoryError, match="Incomplete repository backup staging write"
        ):
            write()

    assert repo.path.read_bytes() == primary_bytes
    assert repo.backup_path.read_bytes() == backup_bytes
    assert list(tmp_path.glob(".*.tmp")) == []

    write()
    assert repo.backup_path.read_bytes() == primary_bytes
    if operation == "mutation":
        assert repo.list_by_id()["third"] == third
    else:
        assert repo.path.read_bytes() == primary_bytes


@pytest.mark.parametrize("operation", ["primary", "mutation_backup", "direct_backup"])
@pytest.mark.parametrize("close_fails", [False, True])
def test_replaced_stage_preserves_generations_and_replacement(
    tmp_path, monkeypatch, operation, close_fails
):
    from kptncook import repositories

    repo = RecipeRepository(tmp_path)
    repo.add(RecipeInDb(date=date(2026, 1, 1), data={"_id": {"$oid": "first"}}))
    repo.add(RecipeInDb(date=date(2026, 1, 1), data={"_id": {"$oid": "second"}}))
    primary_bytes = repo.path.read_bytes()
    backup_bytes = repo.backup_path.read_bytes()

    destination = repo.path if operation == "primary" else repo.backup_path
    replacement_bytes = b'[{"synthetic": "replacement"}]'
    replacement = tmp_path / "replacement"
    replacement.write_bytes(replacement_bytes)
    temporary = repositories.tempfile.NamedTemporaryFile

    @contextmanager
    def replace_on_close(*args, **kwargs):
        with temporary(*args, **kwargs) as stage:
            yield stage
        if kwargs.get("prefix") == f".{destination.name}.":
            replacement.replace(stage.name)
            if close_fails:
                raise OSError("synthetic close failure")

    monkeypatch.setattr(repositories.tempfile, "NamedTemporaryFile", replace_on_close)
    match = "synthetic close failure" if close_fails else "staging file changed"
    with pytest.raises(RepositoryError, match=match):
        if operation == "direct_backup":
            repo.create_backup()
        else:
            repo.add(RecipeInDb(date=date(2026, 1, 1), data={"_id": {"$oid": "third"}}))

    assert repo.path.read_bytes() == primary_bytes
    assert repo.backup_path.read_bytes() == backup_bytes
    (remaining_stage,) = tmp_path.glob(".*.tmp")
    assert remaining_stage.name.startswith(f".{destination.name}.")
    assert remaining_stage.read_bytes() == replacement_bytes
