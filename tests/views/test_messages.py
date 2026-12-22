"""Tests for error messages."""

import pytest

from neatfile.views.messages import closest_match, print_error


def test_print_error_goes_to_stderr_and_is_safe(capsys):
    """Verify an error and its help reach stderr only, with control characters replaced."""
    print_error("Cannot read a\x1b[2Jb", "Try [this]", "Then\nthat")

    captured = capsys.readouterr()
    assert not captured.out
    assert "\x1b[2J" not in captured.err
    assert "[this]" in captured.err
    assert len(captured.err.splitlines()) == 3


@pytest.mark.parametrize(
    ("value", "expected"),
    [("worx", "Work"), ("WORK", "Work"), ("taxs", "taxes"), ("zzz", None)],
)
def test_closest_match(value, expected):
    """Verify a misspelled value finds its choice, ignoring case, and nonsense finds none."""
    assert closest_match(value, ["home", "taxes", "Work"]) == expected
