"""Common mistakes and failures end in a message that says what to do next."""

import errno
import os
from datetime import date
from importlib import import_module
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from kptncook import export_publication
from kptncook.config import Settings, clear_settings_cache
from kptncook.repositories import RecipeInDb, RecipeRepository
from kptncook.services import mealie_sync

cli_module = import_module("kptncook.cli")
OID = "5e5390e2740000cdf1381c64"


def _run(*args: str):
    result = CliRunner().invoke(cli_module.app, list(args))
    assert result.exception is None or isinstance(result.exception, SystemExit)
    return result.exit_code, result.output


def _reply(monkeypatch, reply) -> None:
    """Answer every request with ``reply(request)`` instead of the network."""

    def handle(self, request):
        response = reply(request)
        response.request = request
        return response

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)


def _use_settings(monkeypatch, **values: str) -> None:
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    clear_settings_cache()


@pytest.fixture
def home() -> Path:
    path = Path(os.environ["KPTNCOOK_HOME"])
    path.mkdir()
    return path


@pytest.fixture
def saved_recipe(home, minimal):
    data = {**minimal, "steps": [], "imageList": []}
    RecipeRepository(home).add(RecipeInDb(date=date(2000, 1, 1), data=data))


@pytest.mark.parametrize("command", ["ls", "list-recipes"])
def test_listing_an_empty_store_says_so(command):
    assert _run(command) == (0, "No saved recipes.\n")


def test_today_without_recipes_says_so(monkeypatch):
    _reply(monkeypatch, lambda request: httpx.Response(200, json=[]))
    assert _run("kptncook-today") == (0, "No recipes found.\n")


def test_help_shows_the_program_name_and_the_id_argument():
    assert "Usage: kptncook ls" in _run("help", "ls")[1]
    assert "Usage: kptncook [OPTIONS]" in _run("help")[1]
    export_help = _run("export-recipes-to-paprika", "--help")[1]
    assert "[OPTIONS] [ID]" in export_help
    assert "Omit it to export all" in export_help
    assert "[OPTIONS] ID" in _run("search-by-id", "--help")[1]


@pytest.mark.parametrize("text", [f" {OID}\n", f" https://share.kptncook.com/{OID} "])
def test_recipe_id_may_have_surrounding_whitespace(
    monkeypatch, tmp_path, saved_recipe, minimal, text
):
    requested = []

    def reply(request):
        requested.append(str(request.url).partition("?")[0])
        if request.url.host == "share.kptncook.com":
            target = f"https://app.kptncook.com/de/recipes/x/{OID}"
            return httpx.Response(302, headers={"location": target})
        return httpx.Response(200, json=[minimal])

    _reply(monkeypatch, reply)
    monkeypatch.chdir(tmp_path)
    code, output = _run("search-by-id", text)
    assert (code, f"Saved recipe oid {OID}" in output) == (0, True)
    # The link is still resolved, not just searched for an ID.
    assert len(requested) == (2 if "share" in text else 1)
    assert _run("export-recipes-to-tandoor", text)[0] == 0


def test_unparsable_id_names_what_is_expected():
    code, output = _run("search-by-id", "Pfannkuchen")
    assert code == 1
    assert "expected a recipe ID or a KptnCook recipe link" in output


@pytest.mark.parametrize(
    "command",
    [
        ["backup-favorites"],
        ["ingredients-popular"],
        ["recipes-with-ingredients", "-i", "1"],
    ],
)
def test_token_commands_say_how_to_get_a_token(monkeypatch, command):
    hint = "run `kptncook kptncook-access-token`"
    code, output = _run(*command)
    assert code == 1
    assert hint in output.lower()

    _use_settings(monkeypatch, KPTNCOOK_ACCESS_TOKEN="expired")
    _reply(monkeypatch, lambda request: httpx.Response(401))
    code, output = _run(*command)
    assert code == 1
    assert "HTTP 401" in output
    assert "may have expired" in output
    assert hint in output


def test_unauthorized_command_without_token_does_not_blame_the_token(monkeypatch):
    _reply(monkeypatch, lambda request: httpx.Response(401))
    assert _run("kptncook-today") == (1, "HTTP 401 while fetching today's recipes\n")


def _refuse_connection(request):
    raise httpx.ConnectError("refused", request=request)


TOKEN = {"MEALIE_API_TOKEN": "synthetic-token"}
PASSWORD = {"MEALIE_USERNAME": "synthetic-user", "MEALIE_PASSWORD": "synthetic-word"}


@pytest.mark.parametrize(
    "credentials, action, setting",
    [
        (TOKEN, "reading the recipes from Mealie", "MEALIE_API_TOKEN"),
        (PASSWORD, "logging in to Mealie", "MEALIE_USERNAME and MEALIE_PASSWORD"),
    ],
)
@pytest.mark.parametrize(
    "reply, expected",
    [
        (lambda r: httpx.Response(401), "Check {setting}."),
        (lambda r: httpx.Response(308, headers={"location": "/"}), "MEALIE_URL red"),
        (lambda r: httpx.Response(404), "Check that MEALIE_URL ends in /api."),
        (lambda r: httpx.Response(405), "Check that MEALIE_URL ends in /api."),
        (_refuse_connection, "Check MEALIE_URL and that Mealie is running."),
    ],
)
def test_failed_mealie_request_names_the_setting_to_check(
    monkeypatch, credentials, action, setting, reply, expected
):
    _use_settings(monkeypatch, MEALIE_URL="http://mealie.example/x", **credentials)
    _reply(monkeypatch, reply)
    code, output = _run("sync-with-mealie")
    assert code == 1
    assert f"while {action}" in output
    assert expected.format(setting=setting) in output
    assert not any(secret in output for secret in credentials.values())


@pytest.mark.parametrize("credentials", [TOKEN, PASSWORD])
def test_mealie_url_without_api_path_is_named(monkeypatch, credentials):
    # Mealie answers unknown paths with its web page.
    _use_settings(monkeypatch, MEALIE_URL="http://mealie.example", **credentials)
    _reply(monkeypatch, lambda request: httpx.Response(200, html="<html></html>"))
    code, output = _run("sync-with-mealie")
    assert code == 1
    assert "check that MEALIE_URL ends in /api" in output


def test_library_sync_keeps_the_request_error(monkeypatch):
    _use_settings(monkeypatch, MEALIE_URL="http://mealie.example/api", **TOKEN)
    _reply(monkeypatch, _refuse_connection)
    with pytest.raises(httpx.ConnectError):
        mealie_sync.sync_with_mealie_result()


@pytest.mark.parametrize(
    "command, name, credentials",
    [
        ("kptncook-today", "KPTNCOOK_API_URL", {}),
        ("backup-favorites", "KPTNCOOK_API_URL", {"KPTNCOOK_ACCESS_TOKEN": "token"}),
        ("sync-with-mealie", "MEALIE_URL", TOKEN),
        ("sync-with-mealie", "MEALIE_URL", PASSWORD),
    ],
)
def test_api_url_with_query_is_a_short_error(monkeypatch, command, name, credentials):
    url = "https://api.example/x?synthetic=secret"
    _use_settings(monkeypatch, **{name: url}, **credentials)
    code, output = _run(command)
    assert code == 1
    assert name in output
    assert "synthetic" not in output
    assert "secret" not in output


def test_unusable_home_directory_is_a_short_error(monkeypatch, tmp_path):
    (tmp_path / "file").touch()
    _use_settings(monkeypatch, KPTNCOOK_HOME=str(tmp_path / "file" / "home"))
    code, output = _run("ls")
    assert code == 1
    assert "KPTNCOOK_HOME: Could not create or open the directory" in output

    # Without a key as well, the directory comes first: the .env belongs there.
    monkeypatch.delenv("KPTNCOOK_API_KEY")
    clear_settings_cache()
    monkeypatch.setattr("kptncook.config.scaffold_env_file", lambda path: False)
    code, output = _run("ls")
    assert code == 1
    assert "KPTNCOOK_HOME: Could not create or open the directory" in output


def test_unreadable_configuration_names_the_directory_setting(monkeypatch, tmp_path):
    # As with KPTNCOOK_HOME set to a file: the .env below it cannot be opened.
    (tmp_path / "file").touch()
    env_path = tmp_path / "file" / ".env"
    monkeypatch.setitem(Settings.model_config, "env_file", env_path)
    clear_settings_cache()
    code, output = _run("ls")
    assert code == 1
    assert "Check the .env file in KPTNCOOK_HOME" in output


EXPORTS = [
    ["export-recipes-to-paprika"],
    ["export-recipes-to-paprika", "--per-recipe"],
    ["export-recipes-to-tandoor"],
    ["export-recipes-to-markdown"],
]


@pytest.mark.parametrize("command", EXPORTS)
def test_export_into_an_unwritable_directory_names_it(
    monkeypatch, tmp_path, home, saved_recipe, command
):
    def refuse(name, directory, directory_fd):
        raise PermissionError(errno.EACCES, "synthetic detail", name)

    monkeypatch.setattr(export_publication, "_open_export_stage", refuse)
    monkeypatch.chdir(tmp_path)
    code, output = _run(*command)
    assert code == 1
    target = home / "export_md" if "markdown" in command[0] else tmp_path
    assert f"Could not write to {target}: {os.strerror(errno.EACCES)}" in output


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="needs enforced folder permissions"
)
def test_read_only_markdown_directory_is_named(home, saved_recipe):
    directory = home / "export_md"
    directory.mkdir()
    directory.chmod(0o555)
    try:
        code, output = _run("export-recipes-to-markdown")
    finally:
        directory.chmod(0o755)
    assert code == 1
    assert f"Could not write to {directory}: {os.strerror(errno.EACCES)}" in output


@pytest.mark.parametrize("command", EXPORTS[:3])
def test_export_with_a_full_disk_gives_the_reason(
    monkeypatch, tmp_path, saved_recipe, command
):
    def fail(*args, **kwargs):
        raise OSError(errno.ENOSPC, "synthetic detail")

    monkeypatch.setattr("kptncook.paprika.write_zip", fail)
    monkeypatch.setattr("kptncook.tandoor.write_zip", fail)
    monkeypatch.chdir(tmp_path)
    code, output = _run(*command)
    assert code == 1
    assert os.strerror(errno.ENOSPC) in output
    assert "synthetic detail" not in output


def test_markdown_export_directory_blocked_by_a_file(home, saved_recipe):
    (home / "export_md").touch()
    code, output = _run("export-recipes-to-markdown")
    assert code == 1
    assert f"{os.strerror(errno.EEXIST)}: {home / 'export_md'}" in output
