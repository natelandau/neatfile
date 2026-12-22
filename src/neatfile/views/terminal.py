"""Find out what the terminal can do, and which kind of review it suits."""

import os
import shutil
import sys
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TextIO

MIN_SCREEN_COLUMNS = 60
MIN_SCREEN_ROWS = 16
_KEYBOARD_DEVICE = Path("/dev/tty")


@dataclass(frozen=True)
class Terminal:
    """Hold what the terminal neatfile runs in can show and read.

    Attributes:
        output_is_terminal (bool): Whether a person reads standard output.
        can_read_keys (bool): Whether a person can answer, from standard input or the keyboard device.
        columns (int): Width in characters.
        rows (int): Height in lines.
        is_dumb (bool): Whether the terminal cannot redraw the screen.
    """

    output_is_terminal: bool
    can_read_keys: bool
    columns: int
    rows: int
    is_dumb: bool


class ReviewMethod(StrEnum):
    """Name how a person approves changes before files move."""

    SCREEN = "screen"
    QUESTION = "question"
    SKIPPED = "skipped"
    NOBODY = "nobody"

    @property
    def asks(self) -> bool:
        """Report whether a person approves the changes before files move."""
        return self in {ReviewMethod.SCREEN, ReviewMethod.QUESTION}


def open_keyboard() -> TextIO | None:
    """Open the keyboard device, so an answer can be read while standard input carries data.

    Returns:
        TextIO | None: The open device, which the caller closes, or None when there is none.
    """
    try:
        return _KEYBOARD_DEVICE.open(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _can_read_keys() -> bool:
    """Report whether a person can answer a question."""
    if sys.stdin is not None and sys.stdin.isatty():
        return True
    keyboard = open_keyboard()
    if keyboard is None:
        return False
    keyboard.close()
    return True


def detect_terminal() -> Terminal:
    """Describe the terminal this run is attached to.

    Returns:
        Terminal: What it can show and read.
    """
    output_is_terminal = sys.stdout.isatty()
    size = shutil.get_terminal_size()
    term = os.environ.get("TERM")
    # Windows terminals normally leave TERM unset
    is_unnamed = not term and sys.platform != "win32"
    return Terminal(
        output_is_terminal=output_is_terminal,
        can_read_keys=_can_read_keys(),
        columns=size.columns,
        rows=size.lines,
        is_dumb=output_is_terminal and (term == "dumb" or is_unnamed),
    )


def choose_review(terminal: Terminal, *, yes: bool) -> ReviewMethod:
    """Decide how a person approves the changes before any file moves.

    Args:
        terminal (Terminal): What the terminal can show and read.
        yes (bool): Whether the user asked to apply without asking.

    Returns:
        ReviewMethod: Skipped when the user asked not to be asked, nobody when nobody can answer,
            else the full screen when the terminal fits it and a question when it does not.
    """
    if yes:
        return ReviewMethod.SKIPPED
    if not terminal.output_is_terminal or not terminal.can_read_keys:
        return ReviewMethod.NOBODY
    too_small = terminal.columns < MIN_SCREEN_COLUMNS or terminal.rows < MIN_SCREEN_ROWS
    if terminal.is_dumb or too_small:
        return ReviewMethod.QUESTION
    return ReviewMethod.SCREEN
