"""Shared helpers for the tests of the review screens."""

import io

import pytest
from rich.console import Console

from neatfile.review.layout import DETAILS_TITLE
from neatfile.views.text import UNICODE_SYMBOLS


@pytest.fixture
def inbox(tmp_path):
    """Return the folder the planned files are in."""
    folder = tmp_path / "inbox"
    folder.mkdir()
    return folder.resolve()


def press_all(state, *keys: str):
    """Press keys in order and return the outcome of the last one."""
    outcome = None
    for key in keys:
        outcome = state.press(key)
    return outcome


def type_text(state, text):
    """Type text one character at a time."""
    press_all(state, *("space" if character == " " else character for character in text))


def erase_all(state):
    """Empty a text field, from any cursor position."""
    press_all(state, "end", *["backspace"] * 300)


def draw(state, *, width=120, height=40):
    """Return the lines of the screen."""
    drawn = io.StringIO()
    console = Console(file=drawn, width=width, height=height, color_system=None)
    console.print(state.render(width=width, height=height))
    return drawn.getvalue().splitlines()


def list_pane(state):
    """Return the lines of the file list on a wide screen."""
    lines = draw(state)
    right_border = lines[0].index("╮")
    bottom = next(place for place, line in enumerate(lines) if line.startswith("╰"))
    return [line[1:right_border] for line in lines[1:bottom]]


def details(state, *, width=120, height=40):
    """Return the text of the details below the file list."""
    lines = draw(state, width=width, height=height)
    top = next(place for place, line in enumerate(lines) if DETAILS_TITLE in line)
    return "\n".join(line[2:-2] for line in lines[top + 1 : -2])


def selected_line(state):
    """Return the selected line of the list."""
    return next(
        line for line in list_pane(state) if line.startswith(f" {UNICODE_SYMBOLS.selected} ")
    )


def key_line(state):
    """Return the line that names the keys."""
    return draw(state, width=200)[-1]


def group_of(state, text):
    """Return the heading above the listed file whose line contains some text."""
    heading = ""
    for line in list_pane(state):
        if text in line:
            return heading
        if line.strip() and line[3:4] not in {"●", "○"}:
            heading = line.strip().rsplit(" ", 1)[0]
    return None
