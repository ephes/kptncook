"""
Literal terminal output for dynamic text.

Recipe titles, IDs, user input, warnings, paths and exception messages are
printed exactly: Rich markup, highlighting and emoji codes are not interpreted,
lines are neither wrapped nor cropped, and terminal control characters are
shown as visible escapes so they cannot rewrite what the user is reading.
"""

import unicodedata

from rich import get_console
from rich.text import Text


def escape_controls(message: str) -> str:
    """Replace control characters other than newline with visible escapes.

    Tabs are escaped too: Rich would otherwise expand them to spaces.
    """
    return "".join(
        char
        if char == "\n" or unicodedata.category(char) != "Cc"
        else f"\\x{ord(char):02x}"
        for char in message
    )


def print_literal(message: str, *, style: str = "") -> None:
    """Print ``message`` literally, optionally in a Rich style."""
    get_console().print(Text(escape_controls(message), style=style), soft_wrap=True)
