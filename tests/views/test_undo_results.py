"""Tests for the undo trees."""

import io
import re
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
from rich.console import Console

from neatfile.features import JournalEntry, MissingFolder, UndoOutcome, UndoResult
from neatfile.views.result_trees import ReportKind
from neatfile.views.undo_results import (
    ALREADY_BACK_REASON,
    DRY_RUN_LABEL,
    ENDED_UNDO_NOTE,
    FILE_FOUND_NOTE,
    FILE_NOT_FOUND_NOTE,
    KEPT_REASON,
    LET_GO_ON_SCREEN_HINT,
    LET_GO_REASON,
    UNDO_REASON_MESSAGES,
    print_undo_result,
)

LINK_PATTERN = re.compile(r"\x1b\]8;[^;]*;(?P<uri>[^\x1b]+)\x1b\\(?P<text>.*?)\x1b\]8;;\x1b\\")
STYLE_PATTERN = re.compile(r"\x1b\[[0-9;]*m")


def _result(outcome: UndoOutcome, *, name="a.txt", backup_restored=False) -> UndoResult:
    return UndoResult(
        entry=JournalEntry(
            run_id="run",
            committed_at=datetime.now().astimezone(),
            source=Path("/inbox") / f"old {name}",
            destination=Path("/work") / name,
            backup=Path("/work") / f"{name}.bak" if backup_restored else None,
        ),
        outcome=outcome,
        backup_restored=backup_restored,
    )


def _render(
    *results: UndoResult,
    links=False,
    width=100,
    kind: ReportKind = ReportKind.DONE,
    show_restored: bool = True,
) -> str:
    drawn = io.StringIO()
    console = Console(
        file=drawn,
        width=width,
        force_terminal=links,
        color_system="standard" if links else None,
    )
    print_undo_result(results, console=console, kind=kind, show_restored=show_restored)
    return drawn.getvalue()


def _links(output: str) -> dict[str, str]:
    """Map each linked text to the address it opens."""
    plain = STYLE_PATTERN.sub("", output)
    return {match["text"]: match["uri"] for match in LINK_PATTERN.finditer(plain)}


@pytest.mark.parametrize("kind", [ReportKind.DONE, ReportKind.DRY_RUN])
def test_every_file_is_listed_with_its_reason(kind) -> None:
    """Verify no file is left out, and each one that stays says why."""
    results = [
        _result(outcome, name=f"file{number}.txt") for number, outcome in enumerate(UndoOutcome)
    ]

    printed = _render(*results, kind=kind)

    for number, outcome in enumerate(UndoOutcome):
        line = next(line for line in printed.splitlines() if f"file{number}.txt" in line)
        if outcome is UndoOutcome.KEPT:
            assert KEPT_REASON in line
        elif outcome is UndoOutcome.ALREADY_BACK:
            assert ALREADY_BACK_REASON in line
        elif outcome is UndoOutcome.LET_GO:
            assert LET_GO_REASON in line
        elif outcome is not UndoOutcome.RESTORED:
            assert UNDO_REASON_MESSAGES[outcome] in line


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (ReportKind.DONE, "file:///inbox/old%20a.txt"),
        (ReportKind.DRY_RUN, "file:///work/a.txt"),
    ],
    ids=["undo", "dry-run"],
)
def test_name_links_to_where_the_file_is(kind, expected) -> None:
    """Verify clicking a name opens the file, before and after it goes back."""
    links = _links(_render(_result(UndoOutcome.RESTORED), links=True, kind=kind))

    assert links["old a.txt"] == expected


def test_kept_file_links_to_its_unchanged_path() -> None:
    """Verify a file that stays opens at its current path."""
    links = _links(_render(_result(UndoOutcome.KEPT), links=True))

    assert links["a.txt"] == "file:///work/a.txt"


@pytest.mark.parametrize("outcome", [UndoOutcome.NOT_FOUND, UndoOutcome.FOLDER_MISSING])
def test_missing_file_shows_its_path_without_a_link(outcome) -> None:
    """Verify a person sees where neatfile looked, and no link leads nowhere."""
    printed = _render(_result(outcome), links=True)

    assert "/work/a.txt" in STYLE_PATTERN.sub("", printed)
    assert not _links(printed)


@pytest.mark.parametrize(
    ("file_path", "note"),
    [(None, FILE_NOT_FOUND_NOTE), (Path("/work/a.txt"), FILE_FOUND_NOTE)],
    ids=["missing", "found"],
)
def test_waiting_file_names_its_folder_and_what_to_do(file_path, note) -> None:
    """Verify a person sees what undo waits for, whether the file is there, and the way past it."""
    missing_folder = MissingFolder(path=Path("/drive/gone"), file_path=file_path)
    result = replace(_result(UndoOutcome.FOLDER_MISSING), missing_folder=missing_folder)

    printed = _render(result, links=True)

    shown = STYLE_PATTERN.sub("", printed)
    assert "/drive/gone" in shown
    assert note in shown
    assert LET_GO_ON_SCREEN_HINT in shown
    assert ("/work/a.txt" in _links(printed)) == (file_path is not None)


def test_advice_on_missing_folders_shows_only_for_waiting_files() -> None:
    """Verify a report without a waiting file does not mention letting one go."""
    outcomes = [outcome for outcome in UndoOutcome if outcome is not UndoOutcome.FOLDER_MISSING]

    assert LET_GO_ON_SCREEN_HINT not in _render(*map(_result, outcomes))


@pytest.mark.parametrize("outcome", [UndoOutcome.RESTORED, UndoOutcome.NOT_FOUND])
@pytest.mark.parametrize("show_restored", [True, False])
@pytest.mark.parametrize(
    ("kind", "expected"),
    [(ReportKind.DONE, "file:///work/a.txt"), (ReportKind.DRY_RUN, "file:///work/a.txt.bak")],
    ids=["undo", "dry-run"],
)
def test_returned_backup_is_reported(outcome, show_restored, kind, expected) -> None:
    """Verify the file the run replaced has a link too, also when scripts list the files."""
    result = _result(outcome, backup_restored=True)

    links = _links(_render(result, links=True, show_restored=show_restored, kind=kind))

    assert links["/work/a.txt"] == expected


@pytest.mark.parametrize(
    ("result", "path"),
    [
        (_result(UndoOutcome.REPLACED_BY_KEPT_FILE), "/work/a.txt"),
        (
            replace(
                _result(UndoOutcome.RESTORED, backup_restored=True),
                backup_restored=False,
                backup_stays=True,
            ),
            "/work/a.txt.bak",
        ),
    ],
    ids=["own-file", "replaced-file"],
)
def test_file_that_stays_in_a_backup_can_be_found(result: UndoResult, path: str) -> None:
    """Verify the full path of a file that waits in a backup is shown and opens that backup."""
    assert _links(_render(result, links=True))[path] == Path(path).as_uri()


@pytest.mark.parametrize("outcome", [UndoOutcome.RESTORED, UndoOutcome.KEPT, UndoOutcome.NOT_FOUND])
@pytest.mark.parametrize("show_restored", [True, False])
def test_file_an_older_run_can_no_longer_put_back_is_named(outcome, show_restored) -> None:
    """Verify a person sees which file is out of reach, whatever happened to the listed one."""
    result = replace(_result(outcome), ended_undo_of=(Path("/older/first.txt"),))

    printed = _render(result, show_restored=show_restored)

    assert ENDED_UNDO_NOTE.format(path="/older/first.txt") in " ".join(printed.split())


def test_restored_files_can_be_left_out() -> None:
    """Verify nothing prints when a script gets the only file on standard output."""
    assert not _render(_result(UndoOutcome.RESTORED), show_restored=False)


def test_dry_run_says_nothing_would_go_back() -> None:
    """Verify a dry run always has a heading, also when every file is blocked."""
    printed = _render(_result(UndoOutcome.NOT_FOUND), kind=ReportKind.DRY_RUN)

    assert DRY_RUN_LABEL in printed


def test_unsafe_names_never_reach_the_terminal() -> None:
    """Verify an escape sequence in a name or folder prints as harmless text."""
    unsafe = "\x1b[2J.txt"

    printed = _render(*(_result(outcome, name=unsafe) for outcome in UndoOutcome))

    assert "\x1b" not in printed
