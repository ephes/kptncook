"""Same-machine sync ownership with real spawned processes and file locks."""

import json
import multiprocessing
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from kptncook.services import mealie_sync, workflows


def hold_lock(lock_dir, entered, release):
    mealie_sync.SYNC_LOCK_DIR = Path(lock_dir)
    with mealie_sync._mealie_sync_lock():
        entered.set()
        release.wait(2)


def test_sync_busy_timeout_closes_client_and_allows_retry(monkeypatch, tmp_path):
    from kptncook.services.repository import RepositoryRecipesResult

    context = multiprocessing.get_context("spawn")
    entered, release = context.Event(), context.Event()
    lock_dir = tmp_path / "locks"
    process = context.Process(target=hold_lock, args=(str(lock_dir), entered, release))
    calls = []
    client = SimpleNamespace(
        close=lambda: calls.append("close"),
        create_recipe=lambda recipe: pytest.fail("No remote writes"),
    )
    monkeypatch.setattr(mealie_sync, "SYNC_LOCK_DIR", lock_dir)
    monkeypatch.setattr(mealie_sync, "SYNC_LOCK_TIMEOUT_SECONDS", 0.1, raising=False)
    monkeypatch.setattr(mealie_sync, "get_mealie_client", lambda: client)
    monkeypatch.setattr(
        mealie_sync,
        "get_kptncook_recipes_from_mealie",
        lambda client: calls.append("inventory") or [],
    )
    monkeypatch.setattr(
        mealie_sync,
        "load_repository_recipes",
        lambda: calls.append("local") or RepositoryRecipesResult([], []),
    )
    try:
        process.start()
        assert entered.wait(15)
        start = time.monotonic()
        with pytest.raises(workflows.UserFacingError, match="busy"):
            mealie_sync.sync_with_mealie_result()
        assert time.monotonic() - start < 1.5
        assert calls == ["close"]
        release.set()
        process.join(5)
        assert process.exitcode == 0
        assert mealie_sync.sync_with_mealie_result().created_count == 0
        assert calls == ["close", "inventory", "local", "close"]
    finally:
        release.set()
        if process.is_alive():
            process.terminate()
        process.join(5)


def test_interrupted_lock_wait_closes_client(monkeypatch):
    calls = []

    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(
        mealie_sync,
        "get_mealie_client",
        lambda: SimpleNamespace(close=lambda: calls.append("close")),
    )
    monkeypatch.setattr(mealie_sync.filelock.Lock, "acquire", interrupt)
    with pytest.raises(KeyboardInterrupt):
        mealie_sync.sync_with_mealie_result()
    assert calls == ["close"]


def sync_process(
    lock_dir, remote, local, started, inventory_entered, release, results, fail
):
    # Each process has independent Python state; only the synthetic server file
    # and the production advisory lock are shared.
    from kptncook.config import settings
    from kptncook.models import Recipe
    from kptncook.services.repository import RepositoryRecipesResult

    mealie_sync.SYNC_LOCK_DIR = Path(lock_dir)
    settings.mealie_url = "https://MEALIE.example:443/api/"

    class Client:
        inventory_timeout = 120.0

        def close(self):
            pass

        def get_all_recipes(self, *, deadline):
            inventory_entered.set()
            rows = [json.loads(line) for line in Path(remote).read_text().splitlines()]
            if release is not None:
                assert release.wait(15)
            if fail:
                raise RuntimeError("synthetic inventory failure")
            return [SimpleNamespace(slug=row) for row in rows]

        def get_inventory_detail(self, slug, *, deadline):
            return SimpleNamespace(
                slug=slug, extras={"source": "kptncook", "kptncook_id": slug}
            )

        def create_recipe(self, recipe):
            with Path(remote).open("a") as output:
                output.write(json.dumps(recipe.extras["kptncook_id"]) + "\n")

    mealie_sync.get_mealie_client = Client
    mealie_sync.load_repository_recipes = lambda: RepositoryRecipesResult(
        [Recipe.model_validate(local)], []
    )
    started.set()
    try:
        result = mealie_sync.sync_with_mealie_result()
        results.put(("ok", result.created_count))
    except RuntimeError:
        results.put(("failure", 0))


@pytest.mark.parametrize("first_fails", [False, True])
def test_sync_inventory_and_create_have_one_owner(tmp_path, minimal, first_fails):
    context = multiprocessing.get_context("spawn")
    remote = tmp_path / "synthetic-server.jsonl"
    remote.write_text("")
    release = context.Event()
    entered = [context.Event(), context.Event()]
    started = [context.Event(), context.Event()]
    results = context.Queue()
    processes = [
        context.Process(
            target=sync_process,
            args=(
                str(tmp_path / "locks"),
                str(remote),
                minimal,
                started[i],
                entered[i],
                release if i == 0 else None,
                results,
                first_fails if i == 0 else False,
            ),
        )
        for i in range(2)
    ]
    try:
        processes[0].start()
        assert entered[0].wait(15)
        processes[1].start()
        assert started[1].wait(15)
        assert not entered[1].wait(0.5), (
            "Second process read inventory while the first owned sync"
        )
        release.set()
        for process in processes:
            process.join(15)
            assert process.exitcode == 0
        assert sorted(results.get(timeout=3) for _ in processes) == (
            [("failure", 0), ("ok", 1)] if first_fails else [("ok", 0), ("ok", 1)]
        )
        assert [json.loads(line) for line in remote.read_text().splitlines()] == [
            minimal["_id"]["$oid"]
        ]
        assert entered[
            1
        ].is_set()  # Next owner refreshed inventory, including after failure.
    finally:
        release.set()
        for process in processes:
            if process.pid is not None and process.is_alive():
                process.terminate()
                process.join(5)
        results.close()
        results.join_thread()


def test_sync_lock_canonical_target_and_credential_rotation(monkeypatch, tmp_path):
    from kptncook.config import settings

    monkeypatch.setattr(mealie_sync, "SYNC_LOCK_DIR", tmp_path / "locks")
    for url, token in [
        ("https://MEALIE.example:443/api/", "first"),
        ("https://mealie.example/api", "rotated"),
    ]:
        monkeypatch.setattr(settings, "mealie_url", url)
        monkeypatch.setattr(settings, "mealie_api_token", token)
        with mealie_sync._mealie_sync_lock():
            pass
    assert len(list((tmp_path / "locks").iterdir())) == 1
    monkeypatch.setattr(settings, "mealie_url", "https://other.example/api")
    with mealie_sync._mealie_sync_lock():
        pass
    assert len(list((tmp_path / "locks").iterdir())) == 2


def test_sync_lock_failure_prevents_inventory_and_closes_client(monkeypatch):
    calls = []

    class Client:
        def close(self):
            calls.append("close")

        def get_all_recipes(self):
            pytest.fail("Inventory must not start without ownership")

    def fail(*args):
        raise mealie_sync.filelock.LockException("synthetic")

    monkeypatch.setattr(mealie_sync, "get_mealie_client", Client)
    monkeypatch.setattr(mealie_sync.filelock.Lock, "acquire", fail)
    with pytest.raises(workflows.UserFacingError, match="sync lock"):
        mealie_sync.sync_with_mealie_result()
    assert calls == ["close"]


def test_sync_lock_non_contention_failure_is_not_reported_busy(monkeypatch, tmp_path):
    def fail(*args, **kwargs):
        raise mealie_sync.filelock.LockException("no locking support")

    monkeypatch.setattr(mealie_sync, "SYNC_LOCK_DIR", tmp_path / "locks")
    monkeypatch.setattr(mealie_sync.filelock.Lock, "acquire", fail)
    with pytest.raises(workflows.UserFacingError) as exc_info:
        with mealie_sync._mealie_sync_lock():
            pytest.fail("Lock body must not run without ownership")
    assert "busy" not in str(exc_info.value)
    assert "Could not acquire the local Mealie sync lock" in str(exc_info.value)


def test_sync_lock_release_failure_reaches_cleanup_warnings(monkeypatch, tmp_path):
    from kptncook import filelock
    from kptncook.config import settings

    monkeypatch.setattr(mealie_sync, "SYNC_LOCK_DIR", tmp_path / "locks")
    monkeypatch.setattr(settings, "mealie_url", "https://mealie.example/api")
    monkeypatch.setattr(settings, "mealie_api_token", "synthetic")

    def fail(fd):
        raise OSError("synthetic unlock failure")

    with mealie_sync._mealie_sync_lock() as cleanup_warnings:
        monkeypatch.setattr(filelock, "_unlock", fail)
    assert len(cleanup_warnings) == 1
    assert "lock release failed" in cleanup_warnings[0]
    monkeypatch.undo()
    monkeypatch.setattr(mealie_sync, "SYNC_LOCK_DIR", tmp_path / "locks")
    monkeypatch.setattr(settings, "mealie_url", "https://mealie.example/api")
    monkeypatch.setattr(settings, "mealie_api_token", "synthetic")
    with mealie_sync._mealie_sync_lock() as cleanup_warnings:
        pass
    assert cleanup_warnings == []
