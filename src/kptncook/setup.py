"""
Guided setup command for first-run configuration.

This lives in the ``kptncook`` package (rather than in ``kptncook_setup``) so the
main CLI can register it as the ``kptncook setup`` subcommand without an import
cycle. ``kptncook_setup`` re-exports from here, so the dependency only points one
way: ``kptncook_setup`` -> ``kptncook.setup``, never back.
"""

from __future__ import annotations

import sys
from contextlib import contextmanager
from collections.abc import Iterator
from pathlib import Path

import httpx
import typer
from rich import print as rprint

from kptncook.api import KptnCookClient
from kptncook.auth import validate_token
from kptncook.env import (
    DEFAULT_API_KEY,
    ENV_PATH,
    ENV_TEMPLATE,
    read_env_values,
    ENV_BUSY_MESSAGE,
    ConfigurationBusyError,
    ConfigurationKeyChangedError,
    ConfigurationPublishedError,
    initialize_env_value,
    scaffold_env_file,
    upsert_env_value,
    upsert_env_values,
)
from kptncook.http_errors import extract_http_error_message, format_request_error
from kptncook.password_manager import get_credentials
from kptncook.terminal_output import print_literal

DEFAULT_API_URL = "https://mobile.kptncook.com"
__all__ = ["ENV_PATH", "ENV_TEMPLATE", "cli", "setup"]

# Never render traceback locals: they hold the password and tokens here.
cli = typer.Typer(pretty_exceptions_show_locals=False)


def _fetch_access_token(api_key: str, username: str, password: str) -> str:
    client = KptnCookClient(
        base_url=DEFAULT_API_URL, api_key=api_key, access_token=None
    )
    with client:
        try:
            return validate_token(client.get_access_token(username, password))
        except (ValueError, KeyError, TypeError):
            raise ValueError("Invalid authentication response") from None


@contextmanager
def _configuration_errors() -> Iterator[None]:
    try:
        yield
    except ConfigurationBusyError:
        rprint(f"[red]{ENV_BUSY_MESSAGE}.[/red]")
        raise typer.Exit(1) from None
    except (ConfigurationKeyChangedError, ConfigurationPublishedError) as exc:
        print_literal(str(exc), style="red")
        raise typer.Exit(1) from None
    except OSError:
        rprint(
            "[red]Could not read configuration or update it; check the file and lock, then retry.[/red]"
        )
        raise typer.Exit(1) from None


@cli.command()
def setup(
    env_path: Path = typer.Option(
        ENV_PATH, "--env-path", help="Path to the .env file to configure."
    ),
    api_key: str | None = typer.Option(
        None,
        "--api-key",
        help="KptnCook API key for a new configuration; a configured key is kept "
        "(defaults to the value documented in README.md).",
    ),
    username_command: str | None = typer.Option(
        None,
        "--username-command",
        help="Command to retrieve username from a password manager.",
    ),
    password_command: str | None = typer.Option(
        None,
        "--password-command",
        help="Command to retrieve password from a password manager.",
    ),
    fetch_access_token: bool = typer.Option(
        True,
        "--fetch-access-token/--no-fetch-access-token",
        help="Prompt for credentials and fetch an access token.",
    ),
) -> None:
    """
    Interactive setup for kptncook configuration.
    """
    with _configuration_errors():
        read_env_values(env_path)
        given_key = (api_key or "").strip()
        scaffolded = scaffold_env_file(env_path, report_busy=True, api_key=given_key)
        if scaffolded:
            print_literal(f"Created {env_path} with a starter template.")

        if (scaffolded and given_key) or initialize_env_value(
            env_path, "KPTNCOOK_API_KEY", given_key or DEFAULT_API_KEY
        ):
            rprint("Added KPTNCOOK_API_KEY to the .env file.")
        else:
            rprint("KPTNCOOK_API_KEY is already set.")
            current_key = read_env_values(env_path).get("KPTNCOOK_API_KEY", "")
            if given_key and given_key != current_key.strip():
                print_literal(
                    "Ignored --api-key: a different key is already configured. "
                    f"To change it, edit KPTNCOOK_API_KEY in {env_path}.",
                    style="yellow",
                )

        commands = {
            key: command
            for key, command in (
                ("KPTNCOOK_USERNAME_COMMAND", username_command),
                ("KPTNCOOK_PASSWORD_COMMAND", password_command),
            )
            if command
        }
        values = upsert_env_values(env_path, commands) if commands else None
        for key in commands:
            rprint(f"Stored {key} in the .env file.")

        if not fetch_access_token:
            rprint("Skipping access token fetch.")
            return

        if values is None:
            values = read_env_values(env_path)
        # Explicit commands go to the shell as supplied. Any command omitted
        # on the CLI comes from the same file snapshot as the saved overrides.
        username, password = get_credentials(
            username_command or values.get("KPTNCOOK_USERNAME_COMMAND"),
            password_command or values.get("KPTNCOOK_PASSWORD_COMMAND"),
        )

        if not username or not password:
            rprint("[red]Failed to get credentials.[/red]")
            sys.exit(1)

        login_key = read_env_values(env_path).get("KPTNCOOK_API_KEY", "").strip()
        if not login_key:
            raise ConfigurationKeyChangedError()

        try:
            access_token = _fetch_access_token(login_key, username, password)
            upsert_env_value(
                env_path,
                "KPTNCOOK_ACCESS_TOKEN",
                access_token,
                expected_api_key=login_key,
            )
            rprint("[green]✓ Access token retrieved successfully.[/green]")
            print_literal(f"Saved KPTNCOOK_ACCESS_TOKEN to {env_path}.")
        except httpx.HTTPStatusError as exc:
            detail = extract_http_error_message(exc.response)
            if exc.response.status_code == 401:
                message = (
                    "Login failed (HTTP 401). Check your email/password and make sure "
                    "KPTNCOOK_API_KEY is set to your real API key."
                )
            else:
                message = f"HTTP {exc.response.status_code} while getting access token"
                if detail:
                    message = f"{message}: {detail}"
            print_literal(message, style="red")
            sys.exit(1)
        except httpx.HTTPError as exc:
            print_literal(format_request_error(exc), style="red")
            sys.exit(1)
        except ValueError:
            rprint("[red]Invalid authentication response; no access token saved.[/red]")
            sys.exit(1)
