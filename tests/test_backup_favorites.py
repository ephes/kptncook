import logging
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from typer.testing import CliRunner

import kptncook as cli_mod
from kptncook.cli import app
from kptncook.repositories import RecipeInDb, RecipeRepository
from kptncook.services import repository as repository_service, workflows


@pytest.mark.parametrize("fetch_fails", [False, True])
def test_backup_favorites_preserves_outcome_when_close_fails(
    monkeypatch, minimal, caplog, fetch_fails
):
    recipe = RecipeInDb(date=date.today(), data=minimal)
    client = SimpleNamespace(
        list_favorites=Mock(return_value=[{"_id": minimal["_id"]}]),
        resolve_recipe_summaries=Mock(return_value=[recipe]),
        close=Mock(side_effect=httpx.CloseError("private-cleanup-detail")),
    )
    if fetch_fails:
        client.list_favorites.side_effect = httpx.ReadTimeout("private-fetch-detail")
    save = Mock(return_value=1)
    monkeypatch.setattr(workflows, "_require_access_token", lambda: None)
    monkeypatch.setattr(workflows, "KptnCookClient", lambda: client)
    monkeypatch.setattr(workflows, "save_recipe_entries", save)

    result = CliRunner().invoke(app, ["backup-favorites"])

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    client.close.assert_called_once_with()
    if fetch_fails:
        save.assert_not_called()
        assert "Request failed: timeout" in result.output
        assert "Saved" not in result.output
    else:
        save.assert_called_once_with([recipe], expected={})
        assert "Found 1 favorites" in result.output
        assert "Saved 1 recipes to local repository" in result.output
        assert "KptnCook client cleanup failed." in result.output
    assert "KptnCook client cleanup failed." in caplog.text
    assert "private-" not in result.output + caplog.text


@pytest.mark.parametrize("fetch_fails", [False, True])
def test_backup_favorites_preserves_outcome_when_cleanup_logging_fails(
    monkeypatch, tmp_path, minimal, fetch_fails
):
    repository = RecipeRepository(tmp_path)
    monkeypatch.setattr(repository_service, "get_repository", lambda: repository)
    monkeypatch.setenv("KPTNCOOK_ACCESS_TOKEN", "synthetic-token")
    recipe = RecipeInDb(date=date.today(), data=minimal)
    client = SimpleNamespace(
        list_favorites=Mock(return_value=[{"_id": minimal["_id"]}]),
        resolve_recipe_summaries=Mock(return_value=[recipe]),
        close=Mock(side_effect=httpx.CloseError("private-cleanup-detail")),
    )
    if fetch_fails:
        client.list_favorites.side_effect = httpx.ReadTimeout("private-fetch-detail")
    monkeypatch.setattr(workflows, "KptnCookClient", lambda: client)
    emit = Mock(side_effect=OSError("private-log-sink-error"))
    handler = logging.Handler()
    handler.emit = emit

    workflows.logger.addHandler(handler)
    try:
        if fetch_fails:
            with pytest.raises(
                workflows.UserFacingError, match="^Request failed: timeout$"
            ):
                workflows.backup_kptncook_favorites()
            assert repository.list() == []
        else:
            assert (
                workflows.backup_kptncook_favorites()
                == workflows.FavoritesBackupResult(
                    favorite_count=1,
                    saved_count=1,
                    cleanup_warning="KptnCook client cleanup failed.",
                )
            )
            assert repository.list() == [recipe]
    finally:
        workflows.logger.removeHandler(handler)

    client.close.assert_called_once_with()
    emit.assert_called_once()
    assert emit.call_args.args[0].getMessage() == "KptnCook client cleanup failed."


def test_backup_favorites_redirect_error(monkeypatch, capsys):
    request = httpx.Request("GET", "https://mobile.kptncook.com/accounts/me/favorites")
    response = httpx.Response(301, request=request)

    def fake_list_favorites(*_args, **_kwargs):
        raise httpx.HTTPStatusError("redirect", request=request, response=response)

    monkeypatch.setattr(cli_mod.KptnCookClient, "list_favorites", fake_list_favorites)
    monkeypatch.setattr(workflows, "_require_access_token", lambda *a, **kw: None)

    with pytest.raises(SystemExit):
        cli_mod.backup_kptncook_favorites()

    out = capsys.readouterr().out
    assert "301" in out
    assert "no longer be available" in out


def test_backup_favorites_http_error(monkeypatch, capsys):
    request = httpx.Request("GET", "https://mobile.kptncook.com/accounts/me/favorites")
    response = httpx.Response(500, request=request)

    def fake_list_favorites(*_args, **_kwargs):
        raise httpx.HTTPStatusError("server error", request=request, response=response)

    monkeypatch.setattr(cli_mod.KptnCookClient, "list_favorites", fake_list_favorites)
    monkeypatch.setattr(workflows, "_require_access_token", lambda *a, **kw: None)

    with pytest.raises(SystemExit):
        cli_mod.backup_kptncook_favorites()

    out = capsys.readouterr().out
    assert "500" in out
    assert "no longer be available" not in out


def test_backup_favorites_transport_error(monkeypatch, capsys):
    request = httpx.Request("GET", "https://mobile.kptncook.com/accounts/me/favorites")

    def fake_list_favorites(*_args, **_kwargs):
        raise httpx.ConnectError("connection refused", request=request)

    monkeypatch.setattr(cli_mod.KptnCookClient, "list_favorites", fake_list_favorites)
    monkeypatch.setattr(workflows, "_require_access_token", lambda *a, **kw: None)

    with pytest.raises(SystemExit):
        cli_mod.backup_kptncook_favorites()

    out = capsys.readouterr().out
    assert "Request failed" in out


def test_backup_favorites_resolve_http_error(monkeypatch, capsys):
    """get_by_ids (now _resolve_recipe_summaries) errors are also caught."""
    request = httpx.Request("GET", "https://mobile.kptncook.com/recipes")
    response = httpx.Response(502, request=request)

    monkeypatch.setattr(
        cli_mod.KptnCookClient, "list_favorites", lambda *a, **kw: [{"id": "abc"}]
    )
    monkeypatch.setattr(workflows, "_require_access_token", lambda *a, **kw: None)
    monkeypatch.setattr(
        workflows, "_collect_recipe_identifiers", lambda items: [("apiId", "abc")]
    )

    def fake_resolve(*_args, **_kwargs):
        raise httpx.HTTPStatusError("bad gateway", request=request, response=response)

    monkeypatch.setattr(
        cli_mod.KptnCookClient, "resolve_recipe_summaries", fake_resolve
    )

    with pytest.raises(SystemExit):
        cli_mod.backup_kptncook_favorites()

    out = capsys.readouterr().out
    assert "502" in out
    assert "resolving recipes" in out


OID_A, OID_B, OID_C = "a" * 24, "b" * 24, "c" * 24


def _favorite_recipe(oid, uid):
    return {"_id": {"$oid": oid}, "uid": uid}


def _run_favorites_backup(monkeypatch, tmp_path, *, favorites, found, stored=()):
    """Run the command against a synthetic API; return its result and the store."""
    repository = RecipeRepository(tmp_path)
    for data in stored:
        repository.add(RecipeInDb(date=date.today(), data=data))

    def respond(request):
        if request.url.path.endswith("/accounts/me/favorites"):
            return httpx.Response(200, json={"favorites": favorites})
        assert request.url.path.endswith("/recipes/search")
        return httpx.Response(200, json=found)

    monkeypatch.setattr(repository_service, "get_repository", lambda: repository)
    monkeypatch.setattr(workflows, "_require_access_token", lambda: None)
    with httpx.Client(transport=httpx.MockTransport(respond)) as http_client:
        monkeypatch.setattr(
            workflows,
            "KptnCookClient",
            lambda: cli_mod.KptnCookClient(
                "https://example.test", "synthetic-key", client=http_client
            ),
        )
        result = CliRunner(env={"COLUMNS": "120"}).invoke(app, ["backup-favorites"])
    return result, set(repository.list_by_id())


@pytest.mark.parametrize("extra", [[], [_favorite_recipe(OID_C, "ccccccc3")]])
def test_backup_favorites_reports_favorites_missing_from_the_response(
    monkeypatch, tmp_path, extra
):
    found = [_favorite_recipe(OID_A, "aaaaaaa1"), *extra]
    result, stored = _run_favorites_backup(
        monkeypatch,
        tmp_path,
        favorites=[{"identifier": OID_A}, {"identifier": OID_B}, {"uid": "ddddddd4"}],
        found=found,
    )

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "Found 3 favorites" in result.output
    assert f"Saved {len(found)} recipes to local repository" in result.output
    assert "Backup incomplete" in result.output
    assert f"- {OID_B}\n- ddddddd4\n" in result.output
    assert OID_A not in result.output
    assert stored == {recipe["_id"]["$oid"] for recipe in found}


def test_backup_favorites_reports_favorites_without_a_usable_id(monkeypatch, tmp_path):
    result, stored = _run_favorites_backup(
        monkeypatch,
        tmp_path,
        favorites=[{"identifier": OID_A}, {"title": "Synthetic"}],
        found=[_favorite_recipe(OID_A, "aaaaaaa1")],
    )

    assert result.exit_code == 1
    assert "Backup incomplete" in result.output
    assert "- 1 without a usable recipe ID" in result.output
    assert stored == {OID_A}


def test_backup_favorites_accepts_every_favorite_in_any_order(monkeypatch, tmp_path):
    """IDs match by OID or UID; repeated favorites are one recipe."""
    result, stored = _run_favorites_backup(
        monkeypatch,
        tmp_path,
        favorites=[
            {"identifier": OID_A.upper()},
            {"uid": "bbbbbbb2"},
            {"identifier": OID_B},
        ],
        found=[
            _favorite_recipe(OID_B, "bbbbbbb2"),
            _favorite_recipe(OID_A, "aaaaaaa1"),
        ],
    )

    assert result.exit_code == 0
    assert "Backup incomplete" not in result.output
    assert stored == {OID_A, OID_B}


def test_backup_favorites_accepts_missing_favorites_saved_earlier(
    monkeypatch, tmp_path
):
    """A recipe KptnCook no longer returns stays backed up from an earlier run."""
    result, stored = _run_favorites_backup(
        monkeypatch,
        tmp_path,
        favorites=[{"identifier": OID_A}, {"identifier": OID_B}],
        found=[_favorite_recipe(OID_A, "aaaaaaa1")],
        stored=[_favorite_recipe(OID_B, "bbbbbbb2")],
    )

    assert result.exit_code == 0
    assert "Backup incomplete" not in result.output
    assert stored == {OID_A, OID_B}


@pytest.mark.parametrize("fetch_fails", [False, True])
@pytest.mark.parametrize("log_sink_fails", [False, True])
def test_search_by_id_preserves_outcome_when_close_fails(
    monkeypatch, tmp_path, minimal, fetch_fails, log_sink_fails
):
    repository = RecipeRepository(tmp_path)
    monkeypatch.setattr(repository_service, "get_repository", lambda: repository)
    recipe = RecipeInDb(date=date.today(), data=minimal)
    request = httpx.Request("GET", "https://example.test/?kptnkey=private-key")
    response = httpx.Response(503, request=request, json={"message": "private"})
    client = SimpleNamespace(
        get_by_ids=Mock(return_value=[recipe]),
        close=Mock(side_effect=OSError("private-cleanup-detail")),
    )
    if fetch_fails:
        client.get_by_ids.side_effect = httpx.HTTPStatusError(
            str(request.url), request=request, response=response
        )
    monkeypatch.setattr(workflows, "KptnCookClient", lambda: client)
    emit = Mock(
        side_effect=OSError("private-log-sink-error") if log_sink_fails else None
    )
    handler = logging.Handler()
    handler.emit = emit

    workflows.logger.addHandler(handler)
    try:
        result = CliRunner(env={"COLUMNS": "120"}).invoke(
            app, ["search-by-id", "0123456789abcdef01234567"]
        )
    finally:
        workflows.logger.removeHandler(handler)

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    client.close.assert_called_once_with()
    emit.assert_called_once()
    assert emit.call_args.args[0].getMessage() == "KptnCook client cleanup failed."
    assert "private" not in result.output
    if fetch_fails:
        assert result.output.strip() == "HTTP 503 while fetching recipe"
        assert repository.list() == []
    else:
        assert result.output.count("0123456789abcdef01234567") == 1
        assert "Saved recipe oid 0123456789abcdef01234567" in result.output
        assert result.output.strip().endswith("KptnCook client cleanup failed.")
        assert repository.list() == [recipe]
