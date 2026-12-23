"""Find out what the terminal can do, and which kind of review it suits."""

import os
import shutil
import signal
import sys
import threading
from collections.abc import Generator
from contextlib import contextmanager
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


@contextmanager
def _signals_hidden_from_screen() -> Generator[None]:
    """Keep an event loop from also handling a signal, which would close the screen it runs."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    wakeup_fd = signal.set_wakeup_fd(-1)
    try:
        yield
    finally:
        signal.set_wakeup_fd(wakeup_fd)


@contextmanager
def ctrl_c_signals() -> Generator[None]:
    """Make Ctrl-C raise a signal while a full screen is open, so it can end a long step.

    A full screen reads every key itself, so Ctrl-C otherwise waits until the step is over. The
    screen stays open, because only the step sees the signal.
    """
    # Imported here because Windows has no such module
    if sys.platform == "win32":
        yield
        return
    import termios  # noqa: PLC0415

    keyboard = open_keyboard()
    if keyboard is None:
        with _signals_hidden_from_screen():
            yield
        return
    with keyboard, _signals_hidden_from_screen():
        before = termios.tcgetattr(keyboard)
        changed = termios.tcgetattr(keyboard)
        local_modes, characters = 3, 6
        changed[local_modes] |= termios.ISIG
        # Ctrl-Z and Ctrl-\ would leave the screen open behind the shell
        disabled = bytes([os.fpathconf(keyboard.fileno(), "PC_VDISABLE") & 0xFF])
        changed[characters][termios.VSUSP] = disabled
        changed[characters][termios.VQUIT] = disabled
        termios.tcsetattr(keyboard, termios.TCSANOW, changed)
        try:
            yield
        finally:
            termios.tcsetattr(keyboard, termios.TCSANOW, before)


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
