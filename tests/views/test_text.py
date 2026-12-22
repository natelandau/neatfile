"""Tests for showing names safely in a terminal."""

import io
from pathlib import Path

import pytest
from rich.cells import cell_len
from rich.console import Console
from rich.text import Text

from neatfile.utils.text import display_text
from neatfile.views.text import (
    linked,
    shorten_around,
    shorten_middle,
    shorten_styled,
    symbols_for,
)


@pytest.mark.parametrize("width", [1, 2, 5, 12, 13])
@pytest.mark.parametrize("ellipsis", ["…", "..."])
@pytest.mark.parametrize("text", ["start of a long name.pdf", "報告書報告書報告書報告書.pdf"])
def test_shorten_middle_fits_the_width(text, ellipsis, width):
    """Verify shortened text never takes more cells than allowed, wide characters included."""
    assert cell_len(shorten_middle(text, width, ellipsis=ellipsis)) <= width


@pytest.mark.parametrize(
    "character",
    ["e\u0301", "👩\u200d👩\u200d👧", "❤\ufe0f", "👍🏽", "🇺🇸", "1\ufe0f\u20e3"],
    ids=["accent", "family", "heart", "skin-tone", "flag", "keycap"],
)
def test_shorten_middle_cuts_between_whole_characters(character):
    """Verify a character made of several code points is kept whole or left out."""
    for width in range(1, 40):
        shortened = shorten_middle(character * 20, width)

        assert cell_len(shortened) <= width
        assert not shortened.replace(character, "").strip("…")


def test_shorten_middle_keeps_both_ends():
    """Verify the start and the extension stay when the middle is cut, and short text is unchanged."""
    shortened = shorten_middle("start of a long name.pdf", 14)

    assert shortened.startswith("start")
    assert shortened.endswith(".pdf")
    assert shorten_middle("short.pdf", 14) == "short.pdf"


@pytest.mark.parametrize("width", [1, 9, 14, 40])
def test_shorten_styled_keeps_the_style_of_both_ends(width):
    """Verify styled text is cut like plain text, and what stays keeps its own style."""
    name = Text.assemble(("2024", "cyan"), " a long name", (".pdf", "bold"))

    shortened = shorten_styled(name, width)

    assert shortened.plain == shorten_middle(name.plain, width)
    for span in shortened.spans:
        styled = shortened.plain[span.start : span.end]
        assert ("2024" if span.style == "cyan" else ".pdf").find(styled) >= 0


@pytest.mark.parametrize("width", [10, 11, 25])
@pytest.mark.parametrize("ellipsis", ["…", "..."])
@pytest.mark.parametrize("name", ["0123456789" * 5, "報告書報告書報告書報告書.pdf"])
def test_shorten_around_always_shows_the_cursor(name, ellipsis, width):
    """Verify the character at the cursor stays visible and marked wherever the cursor is."""
    for place, character in enumerate(name):
        text = Text(name)
        text.stylize("reverse", place, place + 1)

        shortened = shorten_around(text, place, width, ellipsis=ellipsis)

        assert shortened.cell_len <= width
        assert [shortened.plain[span.start : span.end] for span in shortened.spans] == [character]


def test_linked_text_is_safe_and_keeps_the_real_path(tmp_path):
    """Verify a linked name shows safely while the link opens the exact path."""
    path = tmp_path / "a\x1b[2Jb\udcff.txt"

    text = linked(path.name, path)

    assert text.plain == display_text(path.name)
    assert not isinstance(text.style, str)
    assert text.style.link == path.as_uri()


@pytest.mark.parametrize(("encoding", "is_ascii"), [("utf-8", False), ("ascii", True)])
def test_symbols_can_be_encoded_by_the_console(encoding, is_ascii):
    """Verify a console without Unicode gets only ASCII symbols."""
    console = Console(file=io.TextIOWrapper(io.BytesIO(), encoding=encoding))

    symbols = symbols_for(console)

    shown = "".join(vars(symbols).values())
    assert shown.isascii() is is_ascii
    assert shown.encode(encoding)


def test_linked_accepts_a_style():
    """Verify a style and the link apply together."""
    text = linked("a.txt", Path("/x/a.txt"), style="dim")

    assert not isinstance(text.style, str)
    assert text.style.dim
    assert text.style.link
