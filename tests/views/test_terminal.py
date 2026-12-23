"""Test choosing how a person reviews changes."""

import dataclasses
import os
import sys
from pathlib import Path

import pytest

from neatfile.views.terminal import ReviewMethod, Terminal, choose_review, ctrl_c_signals

FULL_TERMINAL = Terminal(
    output_is_terminal=True, can_read_keys=True, columns=120, rows=40, is_dumb=False
)


@pytest.mark.parametrize(
    ("changes", "yes", "expected"),
    [
        ({}, False, ReviewMethod.SCREEN),
        ({}, True, ReviewMethod.SKIPPED),
        ({"output_is_terminal": False}, True, ReviewMethod.SKIPPED),
        ({"output_is_terminal": False}, False, ReviewMethod.NOBODY),
        ({"can_read_keys": False}, False, ReviewMethod.NOBODY),
        ({"is_dumb": True}, False, ReviewMethod.QUESTION),
        ({"columns": 59}, False, ReviewMethod.QUESTION),
        ({"rows": 15}, False, ReviewMethod.QUESTION),
        ({"columns": 60, "rows": 16}, False, ReviewMethod.SCREEN),
    ],
)
def test_choose_review(changes, yes, expected):
    """Verify the review method follows the user's choice, then what the terminal can show and read."""
    terminal = dataclasses.replace(FULL_TERMINAL, **changes)

    assert choose_review(terminal, yes=yes) is expected


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no terminal modes")
def test_ctrl_c_signals_only_inside_the_block(monkeypatch):
    """Verify Ctrl-C raises a signal during a long step, and is a normal key again after it."""
    import pty  # noqa: PLC0415
    import termios  # noqa: PLC0415
    import tty  # noqa: PLC0415

    try:
        controller, keyboard = pty.openpty()
    except OSError:
        pytest.skip("this system gives out no terminal")
    try:
        tty.setraw(keyboard)
        monkeypatch.setattr("neatfile.views.terminal._KEYBOARD_DEVICE", Path(os.ttyname(keyboard)))
        before = termios.tcgetattr(keyboard)

        with ctrl_c_signals():
            assert termios.tcgetattr(keyboard)[3] & termios.ISIG

        assert termios.tcgetattr(keyboard) == before
    finally:
        os.close(controller)
        os.close(keyboard)
