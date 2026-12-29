import subprocess
import sys
from datetime import date
from pathlib import Path
from importlib import import_module

import httpx
import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

import kptncook
from kptncook.config import Settings, SettingsError
from kptncook.models import Recipe
from kptncook.repositories import RecipeInDb
from kptncook.services.repository import InvalidStoredRecipe, RepositoryRecipesResult
from kptncook.services.workflows import MealieSyncFailure, SyncWithMealieResult


runner = CliRunner()


def test_help_command_outputs_usage(capsys):
    kptncook.help_command(command=None, all_commands=False)

    output = capsys.readouterr().out
    assert "Usage:" in output


def test_help_command_all_outputs_usage(capsys):
    kptncook.help_command(command=None, all_commands=True)

    output = capsys.readouterr().out
    assert "Usage:" in output


def test_help_command_unknown_command_exits():
    with pytest.raises(SystemExit, match="1"):
        kptncook.help_command(command="not-a-command", all_commands=False)


def test_help_command_shows_only_the_selected_command(capsys):
    kptncook.help_command(command="setup", all_commands=False)

    output = capsys.readouterr().out
    assert "Interactive setup for kptncook configuration." in output
    assert "Commands" not in output


def test_help_command_all_shows_every_command(capsys):
    kptncook.help_command(command=None, all_commands=True)

    output = capsys.readouterr().out
    assert output.count("Usage:") == len(kptncook.cli.registered_commands)


@pytest.mark.parametrize("command", ["list-recipes", "ls"])
def test_local_title_filter(command, minimal, monkeypatch):
    recipes = [
        Recipe.model_validate(
            dict(
                minimal,
                _id={"$oid": "first"},
                localizedTitle={"de": "Suppe", "en": "Straße"},
            )
        ),
        Recipe.model_validate(
            dict(
                minimal,
                _id={"$oid": "second"},
                localizedTitle={"en": "Die [rote] Straße"},
            )
        ),
    ]
    cli = import_module("kptncook.cli")
    monkeypatch.setattr(cli.get_settings(), "kptncook_lang", "de")
    monkeypatch.setattr(
        cli,
        "load_kptncook_recipes_from_repository",
        lambda: RepositoryRecipesResult(
            recipes=recipes,
            invalid_entries=[
                InvalidStoredRecipe(position=2, recipe_id="broken", reason="invalid")
            ],
        ),
    )
    for args, rows in [
        ([], ["0 Suppe first", "1 Die [rote] Straße second"]),
        (["--title", "RASS"], ["1 Die [rote] Straße second"]),
        (["--title", "absent"], ["No matching recipes."]),
    ]:
        result = runner.invoke(cli.app, [command, *args])
        assert result.exit_code == 0
        assert "- broken: invalid" in result.output
        assert result.output.splitlines()[-len(rows) :] == rows
        if args:
            assert "first" not in result.output


def test_local_title_filter_matches_displayed_text(minimal, monkeypatch):
    recipe = Recipe.model_validate(
        dict(minimal, _id={"$oid": "tab"}, localizedTitle={"de": "A\tB"})
    )
    cli = import_module("kptncook.cli")
    monkeypatch.setattr(cli.get_settings(), "kptncook_lang", "de")
    loaded = {"recipes": [recipe]}
    monkeypatch.setattr(
        cli,
        "load_kptncook_recipes_from_repository",
        lambda: RepositoryRecipesResult(recipes=loaded["recipes"], invalid_entries=[]),
    )

    result = runner.invoke(cli.app, ["ls", "--title", "a\\x09b"])
    assert result.exit_code == 0
    assert result.output.splitlines() == ["0 A\\x09B tab"]

    loaded["recipes"] = []
    empty = runner.invoke(cli.app, ["list-recipes", "--title", ""])
    assert empty.exit_code == 0
    assert empty.output.splitlines() == ["No matching recipes."]
    unfiltered = runner.invoke(cli.app, ["list-recipes"])
    assert unfiltered.exit_code == 0
    assert unfiltered.output.splitlines() == ["No saved recipes."]


def test_search_by_id_share_url_handles_http_error(monkeypatch):
    def fake_get(*_args, **_kwargs):
        raise httpx.HTTPError("boom")

    monkeypatch.setattr(kptncook.httpx, "stream", fake_get)

    with pytest.raises(SystemExit):
        kptncook.search_kptncook_recipe_by_id(
            "https://share.kptncook.com/Dh4a/351k4802"
        )


def test_command_renders_config_errors_at_cli_boundary(monkeypatch, capsys):
    cli_module = import_module("kptncook.cli")

    with pytest.raises(ValidationError) as exc_info:
        Settings(kptncook_api_key="   ")

    def fail_with_config_error():
        raise SettingsError(
            exc_info.value,
            missing_fields={"kptncook_api_key"},
            env_path=Path("/tmp/.kptncook/.env"),
            scaffolded=False,
        )

    monkeypatch.setattr(cli_module, "get_today_recipes", fail_with_config_error)

    with pytest.raises(SystemExit):
        cli_module.list_kptncook_today()

    output = capsys.readouterr().out
    assert "Missing required configuration." in output
    assert "KPTNCOOK_API_KEY=your-api-key-here" in output


def test_list_recipes_renders_invalid_repository_warning(monkeypatch, capsys, minimal):
    cli_module = import_module("kptncook.cli")
    recipe = Recipe.model_validate(minimal)

    monkeypatch.setattr(
        cli_module,
        "load_kptncook_recipes_from_repository",
        lambda: RepositoryRecipesResult(
            recipes=[recipe],
            invalid_entries=[
                InvalidStoredRecipe(
                    position=2,
                    recipe_id="[bold]broken[/bold]",
                    reason="steps: [/oops]",
                )
            ],
        ),
    )

    cli_module.list_recipes()

    output = capsys.readouterr().out
    assert "Warning:" in output
    assert "skipped 1 invalid stored recipe" in output
    assert "- [bold]broken[/bold]: steps: [/oops]" in output
    assert "Minimal Recipe" in output


def test_sync_with_mealie_command_smoke_renders_warning_summary(monkeypatch):
    cli_module = import_module("kptncook.cli")

    monkeypatch.setattr(
        cli_module,
        "sync_with_mealie_workflow",
        lambda: SyncWithMealieResult(
            created_count=2,
            invalid_repository_entries=[
                InvalidStoredRecipe(
                    position=2,
                    recipe_id="broken",
                    reason="steps: Field required",
                )
            ],
        ),
    )

    result = runner.invoke(cli_module.app, ["sync-with-mealie"])

    assert result.exit_code == 0
    assert "Warning:" in result.output
    assert "skipped 1 invalid stored recipe" in result.output
    assert "- broken: steps: Field required" in result.output
    assert "Created 2 recipes" in result.output


def test_save_todays_recipes_reports_saved_count(monkeypatch):
    cli_module = import_module("kptncook.cli")
    monkeypatch.setattr(cli_module, "save_todays_recipes_workflow", lambda: 3)

    result = runner.invoke(cli_module.app, ["save-todays-recipes"])

    assert result.exit_code == 0
    assert result.output == "Saved 3 recipes to local repository\n"


@pytest.mark.parametrize("command", ["sync-with-mealie", "sync"])
def test_sync_commands_report_failures_after_created_count(monkeypatch, command):
    cli_module = import_module("kptncook.cli")
    monkeypatch.setattr(cli_module, "save_todays_recipes_workflow", lambda: 0)
    monkeypatch.setattr(
        cli_module,
        "sync_with_mealie_workflow",
        lambda: SyncWithMealieResult(
            created_count=1,
            invalid_repository_entries=[
                InvalidStoredRecipe(2, "broken", "steps: Field required")
            ],
            failed_recipes=[
                MealieSyncFailure(
                    recipe_id="recipe-1",
                    recipe_name="Soup [red]",
                    reason="HTTP 409: Recipe already exists",
                ),
                MealieSyncFailure(
                    recipe_id="recipe-2",
                    recipe_name="Salad",
                    reason="ReadTimeout: outcome unknown. The next sync checks stored identity.",
                ),
            ],
        ),
    )

    result = runner.invoke(cli_module.app, [command])

    assert result.exit_code == 1
    output = " ".join(result.output.split())
    assert "Created 1 recipes" in output
    assert "Warning:" in output
    assert "broken: steps: Field required" in output
    assert "Failed to sync 2 recipes" in output
    assert "Soup [red]" in output
    assert "recipe-1" in output
    assert "Recipe already exists" in output
    assert "Salad" in output
    assert "recipe-2" in output
    assert "next sync checks stored identity" in output
    assert output.index("Created 1 recipes") < output.index("Failed to sync")


def test_access_token_command_saves_token_without_printing_it(monkeypatch, tmp_path):
    cli_module = import_module("kptncook.cli")
    env_path = tmp_path / ".env"
    captured = {}

    monkeypatch.setattr(
        cli_module,
        "get_kptncook_access_token_workflow",
        lambda: "secret-token-123",
    )

    def fake_upsert_env_value(path, key, value):
        captured["path"] = path
        captured["key"] = key
        captured["value"] = value

    monkeypatch.setattr(cli_module, "ENV_PATH", env_path)
    monkeypatch.setattr(cli_module, "upsert_env_value", fake_upsert_env_value)

    result = runner.invoke(cli_module.app, ["kptncook-access-token"])

    assert result.exit_code == 0
    assert captured == {
        "path": env_path,
        "key": "KPTNCOOK_ACCESS_TOKEN",
        "value": "secret-token-123",
    }
    assert "Access token retrieved successfully" in result.output
    assert "Saved KPTNCOOK_ACCESS_TOKEN to" in result.output
    assert str(env_path) in result.output.replace("\n", "")
    assert "secret-token-123" not in result.output


def test_setup_is_registered_as_subcommand():
    cli_module = import_module("kptncook.cli")

    result = runner.invoke(cli_module.app, ["setup", "--help"])

    assert result.exit_code == 0
    assert "Interactive setup for kptncook configuration." in result.output


def test_kptncook_setup_entrypoint_imports_without_cycle():
    # The standalone `kptncook-setup` console script imports `kptncook_setup`
    # before `kptncook`, which previously triggered a circular import. Use a
    # fresh interpreter so the import order matches the entry point (in-process
    # tests already have `kptncook` imported and cannot reproduce it).
    result = subprocess.run(
        [sys.executable, "-c", "import kptncook_setup; assert kptncook_setup.setup"],
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr


def test_discovery_list_save_command_smoke_uses_service_result(monkeypatch, minimal):
    cli_module = import_module("kptncook.cli")
    recipe = RecipeInDb(date=date.today(), data=minimal)
    captured = {}

    monkeypatch.setattr(
        cli_module,
        "get_discovery_list_recipes",
        lambda *, list_type, list_id: [recipe],
    )

    def fake_save_recipe_entries(recipes, *, expected):
        assert expected == {}
        captured["recipes"] = recipes
        return len(recipes)

    monkeypatch.setattr(cli_module, "save_recipe_entries", fake_save_recipe_entries)

    result = runner.invoke(
        cli_module.app,
        ["discovery-list", "--list-type", "latest", "--save"],
    )

    assert result.exit_code == 0
    assert captured["recipes"] == [recipe]
    assert "Saved 1 recipes to local repository" in result.output


def test_delete_malformed_identifier_reports_controlled_error(tmp_path, monkeypatch):
    import json
    from kptncook.repositories import RecipeRepository
    from kptncook.services import repository

    repo = RecipeRepository(tmp_path)
    original = json.dumps(
        [{"date": "2026-10-12", "data": {"_id": {"$oid": []}}}]
    ).encode()
    repo.path.write_bytes(original)
    repo.backup_path.write_bytes(b"recovery")
    monkeypatch.setattr(repository, "get_repository", lambda: repo)
    result = runner.invoke(
        import_module("kptncook.cli").app,
        ["delete-recipes", "--oid", "valid", "--force"],
    )
    assert result.exit_code == 1
    assert "record 1" in result.output
    assert "invalid identifier" in result.output
    assert "Traceback" not in result.output
    assert repo.path.read_bytes() == original
    assert repo.backup_path.read_bytes() == b"recovery"


@pytest.mark.parametrize(
    "route",
    [
        "https://mobile.kptncook.com/recipe/pinterest/Pancake",
        "https://share.kptncook.com/Pancake",
    ],
)
def test_search_by_id_refuses_malformed_known_share_url(monkeypatch, route):
    from kptncook.services import workflows

    def unexpected(*args, **kwargs):
        pytest.fail(
            "Malformed share URL must be refused before network or store access"
        )

    monkeypatch.setattr(workflows.httpx, "stream", unexpected)
    monkeypatch.setattr(workflows, "list_repository_ids", unexpected)
    result = runner.invoke(
        import_module("kptncook.cli").app,
        ["search-by-id", f"{route}/bad-leaf?Ab12Cd34"],
    )

    assert result.exit_code == 1
    assert "Malformed recipe share URL" in result.output
    assert "Ab12Cd34" not in result.output


def test_public_functions_have_python_defaults():
    import inspect

    import kptncook
    from typer.models import ParameterInfo

    for name in kptncook.__all__:
        function = getattr(kptncook, name)
        if inspect.isfunction(function):
            for parameter in inspect.signature(function).parameters.values():
                assert not isinstance(parameter.default, ParameterInfo), (
                    name,
                    parameter,
                )


def test_readme_help_lists_registered_commands():
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text()
    help_block = readme.split("```text\nUsage: kptncook", 1)[1].split("```", 1)[0]
    commands = help_block.split("Commands:\n", 1)[1].splitlines()
    assert [row.split()[0] for row in commands] == [
        cmd.name for cmd in kptncook.cli.registered_commands
    ]
