"""Tests for making text safe to print."""

import pytest

from neatfile.utils.text import display_text


@pytest.mark.parametrize(
    "name",
    [
        "a\x1b[2Jb",
        "a\nb",
        "a\tb",
        "a\udcffb",
        "a\x07b",
        "a\x9bb",
        "a\u202egnp.exe",
        "a\u2066b",
        "a\u2028b",
    ],
)
def test_display_text_is_safe_to_print(name):
    """Verify a name cannot move the cursor, reorder the line, or fail to encode."""
    shown = display_text(name)

    assert shown.isprintable()
    assert shown.encode("utf-8")
    assert shown.startswith("a")


@pytest.mark.parametrize(
    "name", ["[bold]notes[/bold].txt", "café 報告書.pdf", "👩‍💻 setup.txt", "3.45\u202fPM.png"]
)
def test_display_text_keeps_ordinary_text(name):
    """Verify brackets and ordinary Unicode show unchanged."""
    assert display_text(name) == name
