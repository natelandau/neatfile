"""Test choosing how a person reviews changes."""

import dataclasses

import pytest

from neatfile.views.terminal import ReviewMethod, Terminal, choose_review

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
