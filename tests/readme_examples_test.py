"""README commands and settings must work when copied unchanged."""

import re
from pathlib import Path

from kptncook.config import Settings
from kptncook.env import DEFAULT_API_KEY

README = Path(__file__).parents[1] / "README.md"


def _blocks(*languages):
    text = README.read_text(encoding="utf-8")
    pattern = rf"(?ms)^ *```(?:{'|'.join(languages)})\n(.*?)^ *```$"
    return re.findall(pattern, text)


def test_shell_blocks_hold_only_commands():
    # A pasted "$ " is an error in every shell; interactive zsh also runs "#".
    lines = [
        line.strip()
        for block in _blocks("shell", "bash")
        for line in block.splitlines()
    ]
    assert "uv tool install kptncook" in lines
    assert [line for line in lines if re.search(r"^\$ |(^|\s)#", line)] == []


def test_full_configuration_example_changes_nothing_but_the_api_key(
    monkeypatch, tmp_path
):
    [example] = [b for b in _blocks("dotenv") if b.startswith("KPTNCOOK_API_KEY=")]
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setenv("KPTNCOOK_HOME", str(tmp_path))
    env_file = tmp_path / ".env"
    env_file.write_text(example, encoding="utf-8")

    pasted = Settings(_env_file=env_file)
    defaults = Settings(_env_file=None, kptncook_api_key=DEFAULT_API_KEY)
    assert pasted == defaults

    # Without the "#", every line is a setting kptncook knows and accepts.
    active = re.sub(r"(?m)^# (?=[A-Z_]+=)", "", example)
    names = re.findall(r"(?m)^([A-Z_]+)=", active)
    assert {name.lower() for name in names} <= set(Settings.model_fields)
    env_file.write_text(active, encoding="utf-8")
    assert str(Settings(_env_file=env_file).mealie_url).endswith("/api")
