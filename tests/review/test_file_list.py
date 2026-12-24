"""Tests for selecting, filtering, and scrolling the files on the screen."""

import unicodedata

import pytest

from neatfile.review import FileList, ListRow
from neatfile.review.file_list import ListHeading


def make_row(index, *, group="Ready", name=None):
    """Return a row with a name that ends in its index."""
    return ListRow(
        index=index, group=group, included=True, name=name or f"file {index}.txt", note=""
    )


def make_rows(count, *, group="Ready"):
    """Return rows numbered from 0."""
    return [make_row(index, group=group) for index in range(count)]


def shown_indexes(entries):
    """Return the indexes of the rows among the lines of a list."""
    return [entry.index for entry in entries if isinstance(entry, ListRow)]


def test_selection_stops_at_both_ends():
    """Verify moving past the first or last row stays on it."""
    files = FileList(make_rows(3))
    assert files.selected == 0

    files.move(-1)
    assert files.selected == 0

    files.move(1)
    assert files.selected == 1

    files.move(5)
    assert files.selected == 2
    assert files.position == (3, 3)


@pytest.mark.parametrize(
    ("moves", "text", "selected", "position"),
    [
        (2, "BETA", 2, (2, 2)),
        (1, "beta", 2, (2, 2)),
        (3, "alpha", 1, (1, 1)),
        (1, "nothing like it", None, (0, 0)),
    ],
)
def test_filter_selects_the_same_or_nearest_match(moves, text, selected, position):
    """Verify a filter keeps the selected row when it matches, else takes the nearest match."""
    names = ["beta 0", "alpha 1", "a Beta 2", "gamma 3"]
    files = FileList([make_row(index, name=name) for index, name in enumerate(names)])
    files.move(moves)

    files.set_filter(text)

    assert files.selected == selected
    assert files.position == position


def test_filter_without_matches_shows_nothing_until_it_is_cleared():
    """Verify an unmatched filter leaves nothing to select, and clearing it restores the selection."""
    files = FileList(make_rows(5))
    files.move(3)
    files.set_filter("nothing like it")
    files.move(1)

    assert files.selected is None
    assert files.visible(10) == ()

    files.set_filter("")

    assert files.selected == 3


def test_filter_matches_accents_however_they_are_stored():
    """Verify typed text finds a name that stores its accents as separate characters."""
    files = FileList([make_row(0, name=unicodedata.normalize("NFD", "résumé.pdf"))])

    files.set_filter(unicodedata.normalize("NFC", "RÉSUMÉ"))

    assert files.selected == 0


@pytest.mark.parametrize(
    ("remaining", "selected"),
    [
        ([0, 1, 2, 3, 4], 2),
        ([4, 2, 0], 2),
        ([0, 1, 3, 4], 3),
        ([0, 1], 1),
        ([8, 9], 9),
        ([], None),
    ],
)
def test_replaced_rows_keep_the_selected_file(remaining, selected):
    """Verify the selection follows the file, or takes the nearest one when the file is gone."""
    files = FileList(make_rows(5))
    files.move(2)

    files.replace_rows([make_row(index) for index in remaining])

    assert files.selected == selected


def test_replaced_rows_keep_the_filter():
    """Verify new rows are filtered by the text already typed."""
    files = FileList(make_rows(3))
    files.set_filter("file 1")

    files.replace_rows(make_rows(20))

    assert shown_indexes(files.visible(40)) == [1, *range(10, 20)]


def test_lines_group_the_matching_rows():
    """Verify each group with matches has a counted heading, and a blank line separates groups."""
    rows = [
        make_row(0, group="First", name="a0"),
        make_row(1, group="First", name="b1"),
        make_row(2, group="Second", name="b2"),
        make_row(3, group="Third", name="a3"),
    ]
    files = FileList(rows)

    assert files.visible(20) == (
        ListHeading(group="First", count=2),
        rows[0],
        rows[1],
        None,
        ListHeading(group="Second", count=1),
        rows[2],
        None,
        ListHeading(group="Third", count=1),
        rows[3],
    )

    files.set_filter("a")

    assert files.visible(20) == (
        ListHeading(group="First", count=1),
        rows[0],
        None,
        ListHeading(group="Third", count=1),
        rows[3],
    )


@pytest.mark.parametrize("height", [1, 2, 3, 10])
def test_selected_row_is_always_visible(height):
    """Verify every move keeps the selected row and its heading on the screen."""
    rows = make_rows(100)
    rows = [make_row(row.index, group="First" if row.index < 40 else "Second") for row in rows]
    files = FileList(rows)

    for step in [*[1] * 99, *[-1] * 99, 60, -30, 99]:
        files.move(step)
        lines = files.visible(height)

        assert len(lines) <= height
        assert files.selected in shown_indexes(lines)
        if height > 1:
            is_first = files.position[0] <= 40
            heading = ListHeading(
                group="First" if is_first else "Second", count=40 if is_first else 60
            )
            assert heading in lines


def test_no_height_shows_no_lines():
    """Verify a list without room returns nothing."""
    assert FileList(make_rows(3)).visible(0) == ()
