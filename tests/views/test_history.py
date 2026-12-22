"""Tests for the list of past runs."""

import io
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from rich.cells import cell_len
from rich.console import Console

from neatfile.features.journal import RunSummary
from neatfile.views.history import MORE_FOLDERS_NOTE, UNKNOWN_COMMAND, print_history
from neatfile.views.result_trees import count_files
from neatfile.views.text import describe_age

NOW = datetime(2026, 12, 21, 12, 0).astimezone()


def _run(
    *,
    command: str | None = "clean",
    file_count: int = 3,
    folders: tuple[Path, ...] = (Path("/inbox"),),
    age: timedelta = timedelta(hours=2),
) -> RunSummary:
    return RunSummary(
        run_id="run",
        started_at=NOW - age,
        command=command,
        file_count=file_count,
        folders=folders,
    )


def _render(*runs: RunSummary, width: int = 120) -> list[str]:
    drawn = io.StringIO()
    console = Console(file=drawn, width=width, color_system=None)
    print_history(runs, console=console, now=NOW)
    return drawn.getvalue().splitlines()


def test_one_row_per_run_in_the_order_given() -> None:
    """Verify each run takes one row and keeps its place."""
    rows = _render(_run(command="sort"), _run(command="clean"), _run(command="process"))

    assert [next(name for name in ("sort", "clean", "process") if name in row) for row in rows] == [
        "sort",
        "clean",
        "process",
    ]


@pytest.mark.parametrize("width", [60, 86, 120])
def test_no_row_is_wider_than_the_terminal(width: int) -> None:
    """Verify a long folder is shortened to fit, and never the other columns."""
    long_folder = Path("/Users/someone/Documents/archive/2026/projects/very-long-folder-name")
    run = _run(command="process", file_count=2000, folders=(long_folder, Path("/b")))

    (row,) = _render(run, width=width)

    assert len(row) <= width
    assert "process" in row
    assert count_files(2000) in row
    assert describe_age(NOW - timedelta(hours=2), now=NOW) in row


def test_run_without_a_command_says_so() -> None:
    """Verify an old journal line shows a word, not an empty cell."""
    (row,) = _render(_run(command=None))

    assert UNKNOWN_COMMAND in row


def test_columns_line_up() -> None:
    """Verify the folder of every row starts in the same column."""
    rows = _render(
        _run(command="clean", file_count=1, age=timedelta(minutes=5)),
        _run(command="process", file_count=120, age=timedelta(days=3)),
    )

    assert rows[0].index("/inbox") == rows[1].index("/inbox")


def test_more_than_one_folder_names_how_many_more() -> None:
    """Verify the first folder shows, with the number of the others."""
    (row,) = _render(_run(folders=(Path("/inbox"), Path("/b"), Path("/c"))))

    assert "/inbox" in row
    assert MORE_FOLDERS_NOTE.format(count=2) in row


def test_unsafe_characters_never_reach_the_terminal() -> None:
    """Verify an escape sequence in a folder or command prints as harmless text."""
    rows = _render(_run(command="\x1b[2Jclean", folders=(Path("/in\x1b[2Jbox"),)))

    assert all("\x1b" not in row for row in rows)


def test_columns_line_up_with_wide_characters() -> None:
    """Verify a command of wide characters pads by terminal cells, not by characters."""
    rows = _render(_run(command="清理清理"), _run(command="clean"))

    assert cell_len(rows[0][: rows[0].index("/inbox")]) == cell_len(
        rows[1][: rows[1].index("/inbox")]
    )


@pytest.mark.parametrize("width", [60, 80])
def test_a_very_long_command_is_shortened_to_fit(width: int) -> None:
    """Verify an edited journal cannot push a row past the terminal, and known commands stay whole."""
    folders = (Path("/inbox/some/long/folder"), Path("/b"), Path("/c"))
    rows = _render(
        _run(command="x" * 200, folders=folders),
        _run(command="process", folders=folders),
        width=width,
    )

    assert all(len(row) <= width for row in rows)
    assert "process" in rows[1]
