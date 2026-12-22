"""Shared helpers for the tests of the review screens."""

import io

from rich.console import Console

from neatfile.views.text import UNICODE_SYMBOLS


def press_all(state, *keys: str):
    """Press keys in order and return the outcome of the last one."""
    outcome = None
    for key in keys:
        outcome = state.press(key)
    return outcome


def draw(state, *, width=120, height=40):
    """Return the lines of the screen."""
    drawn = io.StringIO()
    console = Console(file=drawn, width=width, height=height, color_system=None)
    console.print(state.render(width=width, height=height))
    return drawn.getvalue().splitlines()


def list_pane(state):
    """Return the lines of the file list on a wide screen."""
    return [line[1:65] for line in draw(state)[1:-2]]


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
