"""Same-machine sync ownership with a real second process and file locks."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from kptncook.services import mealie_sync, workflows
from other_process import FakeClock, report_waiting


def hold_lock(peer, lock_dir):
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(mealie_sync, "SYNC_LOCK_DIR", Path(lock_dir))
        with mealie_sync._mealie_sync_lock():
            peer.send("held")
            peer.recv()


def test_sync_busy_timeout_closes_client_and_allows_retry(
    monkeypatch, tmp_path, other_process
):
    from kptncook.services.repository import RepositoryRecipesResult

    lock_dir = tmp_path / "locks"
    clock = FakeClock()
    calls = []
    client = SimpleNamespace(
        close=lambda: calls.append("close"),
        create_recipe=lambda recipe: pytest.fail("No remote writes"),
    )
    monkeypatch.setattr(mealie_sync.filelock, "time", clock)
    monkeypatch.setattr(mealie_sync, "SYNC_LOCK_DIR", lock_dir)
    monkeypatch.setattr(mealie_sync, "SYNC_LOCK_TIMEOUT_SECONDS", 0.1)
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
    other_process.start(hold_lock, str(lock_dir))
    assert other_process.message() == "held"
    with pytest.raises(workflows.UserFacingError, match="busy"):
        mealie_sync.sync_with_mealie_result()
    assert clock.now == pytest.approx(0.1)  # the whole budget and no more
    assert calls == ["close"]
    other_process.send("release")
    other_process.result()
    assert mealie_sync.sync_with_mealie_result().created_count == 0
    assert calls == ["close", "inventory", "local", "close"]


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


def sync(patch, lock_dir, remote, local, on_inventory):
    # Each process has independent Python state; only the synthetic server file
    # and the production advisory lock are shared.
    from kptncook.config import settings
    from kptncook.models import Recipe
    from kptncook.services.repository import RepositoryRecipesResult

    class Client:
        inventory_timeout = 120.0

        def close(self):
            pass

        def get_all_recipes(self, *, deadline):
            rows = [json.loads(line) for line in Path(remote).read_text().splitlines()]
            on_inventory()
            return [SimpleNamespace(slug=row) for row in rows]

        def get_inventory_detail(self, slug, *, deadline):
            return SimpleNamespace(
                slug=slug, extras={"source": "kptncook", "kptncook_id": slug}
            )

        def create_recipe(self, recipe):
            with Path(remote).open("a") as output:
                output.write(json.dumps(recipe.extras["kptncook_id"]) + "\n")

    patch.setattr(mealie_sync, "SYNC_LOCK_DIR", Path(lock_dir))
    patch.setattr(settings, "mealie_url", "https://MEALIE.example:443/api/")
    patch.setattr(mealie_sync, "get_mealie_client", Client)
    patch.setattr(
        mealie_sync,
        "load_repository_recipes",
        lambda: RepositoryRecipesResult([Recipe.model_validate(local)], []),
    )
    return mealie_sync.sync_with_mealie_result().created_count


def second_sync(peer, lock_dir, remote, local):
    with pytest.MonkeyPatch.context() as patch:
        report_waiting(peer, patch)
        return sync(patch, lock_dir, remote, local, lambda: peer.send("inventory"))


@pytest.mark.parametrize("first_fails", [False, True])
def test_sync_inventory_and_create_have_one_owner(
    tmp_path, minimal, monkeypatch, other_process, first_fails
):
    remote = tmp_path / "synthetic-server.jsonl"
    remote.write_text("")
    paths = str(tmp_path / "locks"), str(remote)

    def start_second():
        other_process.start(second_sync, *paths, minimal)
        assert other_process.message() == "blocked", (
            "Second process read inventory while the first owned sync"
        )
        if first_fails:
            raise RuntimeError("synthetic inventory failure")

    if first_fails:
        with pytest.raises(RuntimeError, match="synthetic inventory failure"):
            sync(monkeypatch, *paths, minimal, start_second)
    else:
        assert sync(monkeypatch, *paths, minimal, start_second) == 1
    # Next owner refreshed inventory, including after failure.
    assert other_process.message() == "inventory"
    assert other_process.result() == (1 if first_fails else 0)
    assert [json.loads(line) for line in remote.read_text().splitlines()] == [
        minimal["_id"]["$oid"]
    ]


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
