from datetime import date
from importlib import import_module

from typer.testing import CliRunner

from kptncook.repositories import RecipeInDb, RecipeRepository
from kptncook.terminal_output import escape_controls, print_literal

service = import_module("kptncook.services.repository")


def test_escape_controls_keeps_text_newlines_and_tabs():
    assert escape_controls("[a]\tb\nc ü") == "[a]\tb\nc ü"
    assert escape_controls("ok\rbad\x1b[2Kx\x07\x7f") == (
        "ok\\x0dbad\\x1b[2Kx\\x07\\x7f"
    )


def test_print_literal_does_not_wrap_or_interpret_markup(capsys):
    message = "- entry: " + "[bold]word[/bold] " * 20 + ":smile: [/"
    print_literal(message, style="yellow")
    assert capsys.readouterr().out == message + "\n"


def test_delete_preview_escapes_control_characters(tmp_path, monkeypatch, minimal):
    cli = import_module("kptncook.cli")
    repo = RecipeRepository(tmp_path)
    data = {**minimal, "_id": {"$oid": "keep"}, "localizedTitle": {"de": "A\rB"}}
    repo.add(RecipeInDb(date=date(2026, 11, 15), data=data))
    monkeypatch.setattr(service, "get_repository", lambda: repo)

    result = CliRunner().invoke(cli.app, ["delete-recipes", "0"], input="n\n")

    assert result.exit_code == 1
    assert "- A\\x0dB (keep)" in result.output
    assert "\r" not in result.output
    assert list(repo.list_by_id()) == ["keep"]
