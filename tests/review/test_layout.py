"""Tests for fitting the list, the details, and the keys on any screen."""

import io

import pytest
from rich.cells import cell_len
from rich.console import Console

from neatfile.review import FileList, ListColumns, ListRow, two_panes
from neatfile.review.layout import HINT_DIVIDER

FIRST_HINT = "⏎ File 6"
KEYS = f"{FIRST_HINT}   ←→ folder  space skip  e rename  f find folder  / filter  q quit"
NOTE = "Reports/Quarterly"
LAST_DETAIL = "last detail"


def make_files(*, name="2024-02-01_tax_invoice.pdf", count=30, note=NOTE, new_name=""):
    """Return a list whose rows fall in two groups."""
    return FileList(
        [
            ListRow(
                index=index,
                group="Worth a look" if index < 4 else "Ready",
                included=index % 2 == 0,
                name=name,
                note=note,
                new_name=new_name,
            )
            for index in range(count)
        ]
    )


def draw(
    *,
    files,
    width,
    height,
    details="",
    keys=KEYS,
    title="work",
    encoding="utf-8",
    color=False,
    columns=None,
):
    """Return the lines the two panes take on a screen."""
    drawn = io.BytesIO()
    console = Console(
        file=io.TextIOWrapper(drawn, encoding=encoding),
        width=width,
        height=height,
        force_terminal=color,
        color_system="standard" if color else None,
        legacy_windows=False,
    )
    console.print(
        two_panes(
            title=title,
            files=files,
            details=details,
            keys=keys,
            width=width,
            height=height,
            columns=columns,
        )
    )
    return drawn.getvalue().decode(encoding).splitlines()


@pytest.mark.parametrize("width", [60, 61, 72, 86, 109, 110, 111, 120, 200])
@pytest.mark.parametrize(
    "name",
    [
        "short.pdf",
        "a_very_long_name_" * 20 + ".pdf",
        "報告書" * 60 + ".pdf",
        "❤️👩‍👩‍👧 " * 40 + ".pdf",
    ],
)
@pytest.mark.parametrize("details", ["", "\n".join(["報告書 detail " * 12] * 40)])
@pytest.mark.parametrize("columns", [None, ListColumns(place_title="Where")])
def test_screen_never_exceeds_its_size(width, name, details, columns):
    """Verify the panes and the keys fit at every size, and the keys stay on the last line."""
    files = make_files(name=name, note=name, new_name=name if columns else "")
    files.move(20)

    for height in [16, 17, 23, 30, 60]:
        lines = draw(
            files=files,
            width=width,
            height=height,
            details=details,
            keys=KEYS * 2,
            title=name,
            columns=columns,
        )

        assert len(lines) <= height
        assert max(cell_len(line) for line in lines) <= width
        assert FIRST_HINT in lines[-1]


@pytest.mark.parametrize(("width", "height"), [(1, 1), (5, 3), (20, 4), (40, 8), (110, 2)])
@pytest.mark.parametrize("columns", [None, ListColumns(place_title="Where")])
def test_a_tiny_screen_still_draws(width, height, columns):
    """Verify a window dragged very small neither fails nor overflows."""
    files = make_files(new_name="new.pdf" if columns else "")

    lines = draw(files=files, width=width, height=height, details="text", columns=columns)

    assert len(lines) <= height
    assert all(cell_len(line) <= width for line in lines)


def test_stacked_list_keeps_five_rows():
    """Verify long details leave at least 5 lines for the files on the smallest screen."""
    files = make_files()

    lines = draw(files=files, width=60, height=16, details="\n".join(["detail"] * 50))

    first_detail = next(number for number, line in enumerate(lines) if "detail" in line)
    # The lines above it are the list, its two borders, and the top border of the details
    assert first_detail - 3 >= 5


@pytest.mark.parametrize(("width", "is_side_by_side"), [(109, False), (110, True)])
def test_panes_sit_side_by_side_when_wide(width, is_side_by_side):
    """Verify the details move beside the files on a wide screen."""
    lines = draw(files=make_files(), width=width, height=30, details=LAST_DETAIL)

    detail_line = next(number for number, line in enumerate(lines) if LAST_DETAIL in line)
    assert (detail_line == 1) is is_side_by_side


@pytest.mark.parametrize(
    ("width", "is_shown"), [(60, False), (86, True), (110, False), (200, True)]
)
def test_notes_show_when_the_pane_is_wide_enough(width, is_shown):
    """Verify the folder appears beside each name only when there is room for both."""
    lines = draw(files=make_files(), width=width, height=30)

    assert any(NOTE in line for line in lines) is is_shown


def test_long_names_keep_both_ends():
    """Verify a name too long for the list shows its date and its extension."""
    files = make_files(name="2024-02-01_" + "very_long_" * 20 + ".pdf")

    row = draw(files=files, width=60, height=20)[2]

    assert "2024-02-01" in row
    assert ".pdf" in row


@pytest.mark.parametrize("encoding", ["utf-8", "ascii"])
@pytest.mark.parametrize("dropped", [["x" * 60], [HINT_DIVIDER, "x" * 60]])
def test_keys_that_do_not_fit_are_dropped_whole(dropped, encoding):
    """Verify a narrow screen drops the last hints, with a divider that nothing follows."""
    hints = ["enter apply", "space skip", "q quit"]
    keys = "  ".join([*hints, *dropped])

    lines = draw(files=make_files(), width=60, height=16, keys=keys, encoding=encoding)

    assert lines[-1].strip().split("  ") == hints


@pytest.mark.parametrize("color", [True, False])
def test_selected_row_stands_out(color):
    """Verify the selected row differs from the same row unselected, with and without color."""
    files = make_files()

    rows = draw(files=files, width=60, height=20, color=color)[2:4]
    files.move(2)
    moved = draw(files=files, width=60, height=20, color=color)[2:4]

    assert rows[0] != moved[0]
    assert ("\x1b[7m" in rows[0] or ";7" in rows[0]) is color


def test_unsafe_names_cannot_change_the_terminal():
    """Verify control characters and brackets in names and titles are shown, not acted on."""
    name = "a\x1b[2Jb\n[red]\udcff.pdf"
    files = make_files(name=name, note=name)

    drawn = "".join(draw(files=files, width=120, height=20, title=name))

    assert "\x1b" not in drawn
    assert "[red]" in drawn
    assert drawn.encode("utf-8")


def test_ascii_terminal_gets_ascii():
    """Verify a terminal without Unicode gets borders, symbols, and keys it can print."""
    lines = draw(
        files=make_files(name="long_" * 30),
        width=86,
        height=20,
        title="work · 9 files",
        details="text",
        encoding="ascii",
    )

    assert "".join(lines).isascii()
