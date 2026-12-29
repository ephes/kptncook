from __future__ import annotations

import sys
from collections.abc import Callable
from typing import Annotated, NoReturn, Optional, ParamSpec, TypeVar

import httpx
import typer
from rich import print as rprint
from rich.pretty import pprint
from typer.main import get_command

from kptncook.api import ResponseShapeError
from kptncook.config import SettingsError, get_settings, render_settings_error
from kptncook.env import ENV_PATH, ConfigurationPublishedError, upsert_env_value
from kptncook.http_client import ApiUrlError
from kptncook.http_errors import (
    format_http_status_error,
    format_os_error,
    format_request_error,
)
from kptncook.markdown_exporter import DEFAULT_SERVINGS as DEFAULT_MARKDOWN_SERVINGS
from kptncook.models import localized_fallback
from kptncook.repositories import RecipeInDb
from kptncook.services.discovery import (
    DISCOVERY_LIST_TYPES_REQUIRE_ID,
    _extract_ingredient_id,
    _extract_ingredient_name,
    normalize_discovery_list_id,
    normalize_discovery_list_type,
    normalize_ingredient_ids,
    normalize_tags,
)
from kptncook.services.mealie_sync import (
    MealieSyncProgress,
    SyncWithMealieResult,
    describe_inventory_request_error,
    sync_with_mealie_result as sync_with_mealie_workflow,
)
from kptncook.services.repository import (
    InvalidStoredRecipe,
    list_repository_ids,
    save_recipe_entries,
)
from kptncook.services.workflows import (
    UserFacingError,
    backup_kptncook_favorites as backup_kptncook_favorites_workflow,
    delete_recipes_by_selection,
    delete_repository_recipes,
    export_recipes_to_markdown_result as export_recipes_to_markdown_workflow,
    export_recipes_to_paprika_result as export_recipes_to_paprika_workflow,
    export_recipes_to_tandoor_result as export_recipes_to_tandoor_workflow,
    get_discovery_list_recipes,
    get_discovery_screen,
    get_kptncook_access_token as get_kptncook_access_token_workflow,
    get_onboarding_recipes,
    get_recipes_with_ingredients,
    get_today_recipes,
    load_kptncook_recipes_from_repository,
    list_dailies as list_dailies_workflow,
    list_popular_ingredients as list_popular_ingredients_workflow,
    save_todays_recipes as save_todays_recipes_workflow,
    search_recipe_by_id as search_recipe_by_id_workflow,
)
from kptncook.setup import setup as setup_command
from kptncook.terminal_output import escape_controls, print_literal

# Typer releases up to at least 0.16 render frame locals in tracebacks by
# default; locals can hold credentials, tokens and keyed URLs.
app = typer.Typer(pretty_exceptions_show_locals=False)

# Expose the standalone `kptncook-setup` entry point as a subcommand so guided
# setup is reachable through the Docker entrypoint (`docker run ... kptncook
# setup`), where only `kptncook` subcommands can be invoked.
app.command(name="setup")(setup_command)
P = ParamSpec("P")
T = TypeVar("T")


def _exit_with_error(message: str) -> NoReturn:
    print_literal(message, style="red")
    sys.exit(1)


def _run_or_exit(func: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    try:
        return func(*args, **kwargs)
    except SettingsError as exc:
        render_settings_error(exc)
        sys.exit(1)
    except ConfigurationPublishedError as exc:
        _exit_with_error(str(exc))
    except (UserFacingError, ResponseShapeError, ApiUrlError) as exc:
        _exit_with_error(str(exc))
    except httpx.HTTPStatusError as exc:
        # Last line of defense: httpx names the request URL (with the kptnkey)
        # in its exception text, so report only the status.
        _exit_with_error(
            format_http_status_error(exc.response, action="contacting the server")
        )
    except httpx.HTTPError as exc:
        _exit_with_error(format_request_error(exc))
    except OSError as exc:
        where = f": {exc.filename}" if isinstance(exc.filename, str) else ""
        _exit_with_error(f"File error: {format_os_error(exc)}{where}")


def _print_repository_warnings(invalid_entries: list[InvalidStoredRecipe]) -> None:
    if not invalid_entries:
        return
    noun = "recipe" if len(invalid_entries) == 1 else "recipes"
    rprint(
        "[yellow]Warning:[/yellow] skipped "
        f"{len(invalid_entries)} invalid stored {noun} from the local repository."
    )
    for entry in invalid_entries:
        label = entry.recipe_id or f"entry #{entry.position}"
        print_literal(f"- {label}: {entry.reason}", style="yellow")


def _show_or_save_recipes(
    fetch: Callable[[], list[RecipeInDb]],
    *,
    save: bool,
    empty_message: str = "No recipes found.",
) -> None:
    """Print the fetched recipes, or save them to the local repository."""
    # Read the stored records before fetching: saving refuses a fetched recipe
    # that changed locally in the meantime.
    expected = _run_or_exit(list_repository_ids) if save else None
    recipes = _run_or_exit(fetch)
    if not recipes:
        rprint(empty_message)
        return
    if save:
        _run_or_exit(save_recipe_entries, recipes, expected=expected)
        rprint(f"Saved {len(recipes)} recipes to local repository")
        return
    for recipe in recipes:
        pprint(recipe)


@app.command(name="help")
def help_command(
    command: Annotated[
        str | None, typer.Argument(help="Command to show help for (optional).")
    ] = None,
    all_commands: Annotated[
        bool, typer.Option("--all", "-a", help="Show help for all commands.")
    ] = False,
):
    """
    Show help for the CLI or a specific command.
    """
    root_command = get_command(app)
    # Use the command's own context class and duck-type the group: newer Typer
    # releases ship their own Click, whose classes differ from ``click``'s.
    root_ctx = root_command.context_class(root_command, info_name="kptncook")
    commands = getattr(root_command, "commands", None)
    if not isinstance(commands, dict):
        typer.echo(root_command.get_help(root_ctx))
        return

    if all_commands:
        for name, cmd in commands.items():
            typer.echo(
                cmd.get_help(cmd.context_class(cmd, info_name=name, parent=root_ctx))
            )
            typer.echo("")
        return

    if command is None:
        typer.echo(root_command.get_help(root_ctx))
        typer.echo(
            "\nTip: run `kptncook help <command>` or `kptncook <command> --help` "
            "for command-specific options."
        )
        return

    selected_command = commands.get(command)
    if selected_command is None:
        _exit_with_error(f"Unknown command: {command}")
        return
    typer.echo(
        selected_command.get_help(
            selected_command.context_class(
                selected_command, info_name=command, parent=root_ctx
            )
        )
    )


@app.command(name="kptncook-today")
def list_kptncook_today():
    """
    List all recipes for today from the kptncook site.
    """
    _show_or_save_recipes(get_today_recipes, save=False)


@app.command(name="save-todays-recipes")
def save_todays_recipes():
    """
    Save recipes for today from kptncook site.
    """
    saved_count = _run_or_exit(save_todays_recipes_workflow)
    rprint(f"Saved {saved_count} recipes to local repository")


@app.command(name="dailies")
def list_kptncook_dailies(
    recipe_filter: Annotated[
        str | None,
        typer.Option(
            "--recipe-filter", help="Filter daily recipes by recipeFilter value."
        ),
    ] = None,
    zone: Annotated[
        str | None, typer.Option("--zone", help="Filter daily recipes by zone.")
    ] = None,
    not_subscribed: Annotated[
        bool,
        typer.Option(
            "--not-subscribed",
            help="Send isSubscribed=false, as the free KptnCook app does.",
        ),
    ] = False,
    save: Annotated[
        bool,
        typer.Option(
            "--save", "-s", help="Save daily recipes to the local repository."
        ),
    ] = False,
):
    """
    List daily recipes from the kptncook site.
    """
    _show_or_save_recipes(
        lambda: list_dailies_workflow(
            recipe_filter=recipe_filter,
            zone=zone,
            is_subscribed=False if not_subscribed is True else None,
        ),
        save=save,
    )


def _sync_with_mealie() -> SyncWithMealieResult:
    # Only the inventory read lets request errors through. Library callers get the
    # original exception; the CLI names the setting to check.
    try:
        return sync_with_mealie_workflow()
    except httpx.HTTPError as exc:
        raise UserFacingError(describe_inventory_request_error(exc)) from exc


@app.command(name="sync-with-mealie")
def sync_with_mealie() -> None:
    """
    Sync locally saved recipes with mealie.
    """
    try:
        result = _run_or_exit(_sync_with_mealie)
    except KeyboardInterrupt as exc:
        progress = getattr(exc, "mealie_sync_progress", None)
        if isinstance(progress, MealieSyncProgress):
            typer.echo(
                f"Mealie sync interrupted. Confirmed creations: {progress.created_count}. "
                f"Failed attempts: {progress.failed_count}.",
                err=True,
            )
            if progress.unverified_recipe_id is not None:
                typer.echo(
                    f"Unverified Mealie import for recipe {progress.unverified_recipe_id}. "
                    "The next sync checks the remote inventory before creating recipes.",
                    err=True,
                )
        raise
    _print_repository_warnings(result.invalid_repository_entries)
    rprint(f"Created {result.created_count} recipes")
    if result.failed_recipes:
        rprint(f"[red]Failed to sync {len(result.failed_recipes)} recipes:[/red]")
        for failure in result.failed_recipes:
            detail = f"{failure.recipe_name} ({failure.recipe_id}): {failure.reason}"
            print_literal(f"- {detail}", style="red")
    if result.cleanup_warning:
        print_literal(result.cleanup_warning, style="yellow")
    if result.failed_recipes or result.cleanup_warning:
        sys.exit(1)


@app.command(name="sync")
def sync() -> None:
    """
    Fetch today's recipes, save them to disk and sync them with Mealie.
    """
    save_todays_recipes()
    sync_with_mealie()


@app.command(name="backup-favorites")
def backup_kptncook_favorites():
    """
    Store kptncook favorites in local repository.
    """
    result = _run_or_exit(backup_kptncook_favorites_workflow)
    rprint(f"Found {result.favorite_count} favorites")
    rprint(f"Saved {result.saved_count} recipes to local repository")
    incomplete = bool(result.missing_ids or result.unidentified_count)
    if incomplete:
        rprint("[red]Backup incomplete. Missing favorites:[/red]")
        for recipe_id in result.missing_ids:
            print_literal(f"- {recipe_id}", style="red")
        if result.unidentified_count:
            rprint(
                f"[red]- {result.unidentified_count} without a usable recipe ID[/red]"
            )
    if result.cleanup_warning:
        print_literal(result.cleanup_warning, style="yellow")
    if incomplete or result.cleanup_warning:
        raise typer.Exit(code=1)


@app.command(name="kptncook-access-token")
def get_kptncook_access_token():
    """
    Fetch and save the KptnCook access token.
    """
    access_token = _run_or_exit(get_kptncook_access_token_workflow)
    try:
        upsert_env_value(ENV_PATH, "KPTNCOOK_ACCESS_TOKEN", access_token)
    except ConfigurationPublishedError as exc:
        _exit_with_error(str(exc))
    except OSError as exc:
        _exit_with_error(f"Could not save KPTNCOOK_ACCESS_TOKEN to {ENV_PATH}: {exc}")
    rprint("[green]✓ Access token retrieved successfully.[/green]")
    print_literal(f"Saved KPTNCOOK_ACCESS_TOKEN to {ENV_PATH}.")


TitleFilter = Annotated[
    str | None,
    typer.Option("--title", help="Match part of the displayed title, ignoring case."),
]


@app.command(name="list-recipes")
def list_recipes(title: TitleFilter = None) -> None:
    """List locally saved recipes."""
    result = _run_or_exit(load_kptncook_recipes_from_repository)
    _print_repository_warnings(result.invalid_entries)
    query = None if title is None else title.casefold()
    matched = False
    for num, recipe in enumerate(result.recipes):
        # Match the title exactly as it is displayed, control escapes included.
        displayed_title = escape_controls(
            localized_fallback(
                recipe.localized_title, language=get_settings().kptncook_lang
            )
            or "Unknown title"
        )
        if query is not None and query not in displayed_title.casefold():
            continue
        print_literal(f"{num} {displayed_title} {recipe.id.oid}")
        matched = True
    if matched:
        return
    if query is not None:
        rprint("No matching recipes.")
    elif not result.invalid_entries:
        rprint("No saved recipes.")


@app.command(name="ls")
def list_recipes_alias(title: TitleFilter = None) -> None:
    """Alias for list-recipes."""
    list_recipes(title)


@app.command(name="discovery-screen")
def list_discovery_screen(
    show_quick_search: Annotated[
        bool,
        typer.Option(
            "--quick-search/--no-quick-search", help="Show quick search entries."
        ),
    ] = True,
):
    """
    List discovery screen lists and quick search entries.
    """
    data = _run_or_exit(get_discovery_screen)

    if data.lists:
        rprint("Discovery lists:")
        for entry in data.lists:
            list_id = entry.list_id or "-"
            title = entry.title or "-"
            list_type = entry.list_type or "-"
            print_literal(f"- {list_id} | {title} | {list_type}")
    else:
        rprint("No discovery lists found.")

    if show_quick_search:
        if data.quick_search:
            rprint("Quick search:")
            for label in data.quick_search:
                print_literal(f"- {label}")
        else:
            rprint("No quick search entries found.")


@app.command(name="discovery-list")
def list_discovery_list(
    list_type: Annotated[
        str,
        typer.Option(
            "--list-type",
            "-t",
            help="Discovery list type (latest, recommended, curated, automated).",
        ),
    ],
    list_id: Annotated[
        str | None,
        typer.Option(
            "--list-id",
            "-i",
            help="Discovery list id (required for curated/automated).",
        ),
    ] = None,
    save: Annotated[
        bool,
        typer.Option(
            "--save", "-s", help="Save discovery list recipes to the local repository."
        ),
    ] = False,
):
    """
    List recipes from a discovery list.
    """
    try:
        list_type = normalize_discovery_list_type(list_type)
        list_id = normalize_discovery_list_id(list_id)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    if list_type in DISCOVERY_LIST_TYPES_REQUIRE_ID and list_id is None:
        raise typer.BadParameter(
            "list-id is required when list-type is curated or automated"
        )

    _show_or_save_recipes(
        lambda: get_discovery_list_recipes(list_type=list_type, list_id=list_id),
        save=save,
    )


@app.command(name="ingredients-popular")
def list_popular_ingredients():
    """
    List popular ingredients.
    """
    ingredients = _run_or_exit(list_popular_ingredients_workflow)
    if not ingredients:
        rprint("No popular ingredients found.")
        return

    printed = 0
    for entry in ingredients:
        ingredient_id = _extract_ingredient_id(entry)
        name = _extract_ingredient_name(entry)
        if ingredient_id is None and name is None:
            continue
        if printed == 0:
            rprint("Popular ingredients:")
        printed += 1
        print_literal(f"- {ingredient_id or '-'} | {name or '-'}")

    if printed == 0:
        rprint("No popular ingredients found.")


@app.command(name="recipes-with-ingredients")
def list_recipes_with_ingredients(
    ingredient_ids: Annotated[
        list[str],
        typer.Option(
            "--ingredient-id",
            "-i",
            help="Ingredient id (repeatable, comma-separated ok).",
        ),
    ],
    save: Annotated[
        bool, typer.Option("--save", "-s", help="Save recipes to the local repository.")
    ] = False,
):
    """
    List recipes that match ingredient ids.
    """
    ids = normalize_ingredient_ids(ingredient_ids)
    if not ids:
        _exit_with_error("Please provide one or more non-empty --ingredient-id values.")

    _show_or_save_recipes(lambda: get_recipes_with_ingredients(ids), save=save)


@app.command(name="onboarding")
def list_onboarding_recipes(
    tags: Annotated[
        list[str],
        typer.Option(
            "--tag", "-t", help="Onboarding tag (repeatable, comma-separated ok)."
        ),
    ],
    save: Annotated[
        bool,
        typer.Option(
            "--save", "-s", help="Save onboarding recipes to the local repository."
        ),
    ] = False,
):
    """
    List onboarding recipes by tags.
    """
    tag_list = normalize_tags(tags)
    if not tag_list:
        _exit_with_error("Please provide one or more non-empty --tag values.")

    _show_or_save_recipes(
        lambda: get_onboarding_recipes(tag_list),
        save=save,
        empty_message="No onboarding recipes found.",
    )


@app.command(name="delete-recipes")
def delete_recipes(
    indices: Annotated[
        list[int] | None, typer.Argument(help="Indices from list-recipes to delete.")
    ] = None,
    oids: Annotated[
        list[str] | None,
        typer.Option("--oid", "-o", help="Recipe oid to delete (repeatable)."),
    ] = None,
    force: Annotated[
        bool, typer.Option("--force", "-f", help="Skip confirmation.")
    ] = False,
):
    """
    Delete recipes from the local repository.
    """
    index_list = indices or []
    oid_list = oids or []
    if not index_list and not oid_list:
        _exit_with_error("Please provide one or more recipe indices or --oid values.")

    result = _run_or_exit(
        delete_recipes_by_selection,
        indices=index_list,
        oids=oid_list,
    )
    _print_repository_warnings(result.invalid_repository_entries)

    if result.invalid_indices:
        rprint(
            "Invalid indices (out of range): "
            + ", ".join(str(i) for i in result.invalid_indices)
        )
    if result.missing_ids:
        print_literal("Unknown recipe ids: " + ", ".join(result.missing_ids))
    if not result.to_delete_ids:
        _exit_with_error("No matching recipes to delete.")

    recipe_by_oid = {recipe.id.oid: recipe for recipe in result.recipes}
    rprint("Recipes to delete:")
    for oid in result.to_delete_ids:
        recipe = recipe_by_oid.get(oid)
        if recipe is None:
            print_literal(f"- {oid}")
            continue
        title = (
            localized_fallback(
                recipe.localized_title, language=get_settings().kptncook_lang
            )
            or "Unknown title"
        )
        print_literal(f"- {title} ({oid})")

    if not force and not typer.confirm("Delete these recipes from local storage?"):
        _exit_with_error("Aborted.")

    deleted, missing = _run_or_exit(
        delete_repository_recipes, result.to_delete_ids, expected=result.expected
    )
    if missing:
        print_literal("Some recipes were not found: " + ", ".join(missing))
    rprint(f"Deleted {len(deleted)} recipes.")


@app.command(name="search-by-id")
def search_kptncook_recipe_by_id(
    id_: Annotated[
        str, typer.Argument(metavar="ID", help="Recipe ID or KptnCook recipe link.")
    ],
):
    """
    Search for a recipe by id in kptncook api and add it to the local repository.
    """
    result = _run_or_exit(search_recipe_by_id_workflow, id_)
    print_literal(
        f"Saved recipe {result.id_type} {result.id_value} to local repository"
    )
    if result.cleanup_warning:
        print_literal(result.cleanup_warning, style="yellow")
        raise typer.Exit(code=1)


OptionalId = Optional[str]
ExportId = Annotated[
    OptionalId,
    typer.Argument(
        metavar="[ID]",
        help="ID or link of one saved recipe. Omit it to export all saved recipes.",
    ),
]


def _print_nothing_to_export(kind: str = "") -> None:
    print_literal(f"No {kind}recipes to export; no file was written.")


@app.command(name="export-recipes-to-paprika")
def export_recipes_to_paprika(
    _id: ExportId = None,
    # Annotated keeps the Python default False: this function is re-exported
    # from kptncook, and a typer.Option default object would be truthy there.
    full_size_photos: Annotated[
        bool,
        typer.Option(
            "--full-size-photos",
            help=(
                "Also embed each cover at full resolution. Paprika otherwise keeps "
                "only a thumbnail. Doubles the image data, so fewer recipes fit "
                "into one combined archive."
            ),
        ),
    ] = False,
    per_recipe: Annotated[
        bool,
        typer.Option(
            "--per-recipe",
            help=(
                "Write one .paprikarecipes file per recipe instead of one "
                "combined archive."
            ),
        ),
    ] = False,
    only_new: Annotated[
        bool,
        typer.Option(
            "--only-new",
            help=(
                "Skip recipes already exported by an earlier --only-new run, "
                "except those whose cover download failed temporarily. "
                "The history is paprika_exported.json in the kptncook directory; "
                "delete it to start over."
            ),
        ),
    ] = False,
):
    """
    Export one recipe or all recipes to Paprika app.
    """
    result = _run_or_exit(
        export_recipes_to_paprika_workflow,
        _id,
        full_size_photos,
        per_recipe=per_recipe,
        only_new=only_new,
    )
    _print_repository_warnings(result.invalid_repository_entries)
    if result.skipped_count:
        print_literal(
            f"Skipped {result.skipped_count} recipe(s) already exported to Paprika."
        )
    if not result.filename:
        _print_nothing_to_export("new " if only_new else "")
    elif per_recipe:
        print_literal(
            "\n %d recipe(s) were exported to:\n %s\n Open the export files with "
            "the Paprika App.\n" % (len(result.filenames), "\n ".join(result.filenames))
        )
    else:
        print_literal(
            "\n The data was exported to '%s'. Open the export file with the "
            "Paprika App.\n" % result.filename
        )
    if result.retry_count:
        print_literal(
            f"{result.retry_count} recipe(s) were exported without a cover because "
            "the download failed. The next --only-new run exports them again.",
            style="yellow",
        )


@app.command(name="export-recipes-to-tandoor")
def export_recipes_to_tandoor(
    _id: ExportId = None,
    no_images: Annotated[
        bool,
        typer.Option(
            "--no-images", help="Skip cover downloads and export only recipe.json."
        ),
    ] = False,
):
    """
    Export one recipe or all recipes to Tandoor.
    """
    result = _run_or_exit(
        export_recipes_to_tandoor_workflow, _id, include_images=not no_images
    )
    _print_repository_warnings(result.invalid_repository_entries)
    if not result.filenames:
        _print_nothing_to_export()
        return
    print_literal(
        "\n The data was exported to '%s'. Open the export file with Tandoor.\n"
        % ", ".join(result.filenames)
    )


@app.command(name="export-recipes-to-markdown")
def export_recipes_to_markdown(
    _id: ExportId = None,
    servings: Annotated[
        int,
        typer.Option(
            "--servings",
            "-s",
            min=1,
            help="Scale ingredient quantities to this many servings. Recipes with a fixed portion count (e.g. a batch of cookies) always use that count.",
        ),
    ] = DEFAULT_MARKDOWN_SERVINGS,
):
    """
    Export one recipe or all recipes to Markdown files.
    """
    result = _run_or_exit(export_recipes_to_markdown_workflow, _id, servings)
    _print_repository_warnings(result.invalid_repository_entries)
    if not result.filenames:
        _print_nothing_to_export()
        return
    print_literal(
        "\n %d recipe(s) were exported as Markdown to:\n %s\n"
        % (len(result.filenames), "\n ".join(result.filenames))
    )
