"""Tests for reverting the newest run in the undo journal."""

import os
import signal
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from neatfile.features import committing, undoing
from neatfile.features.journal import (
    JournalEntry,
    JournalWriteError,
    read_journal,
    write_journal,
)
from neatfile.features.undoing import (
    MissingFolder,
    UndoError,
    UndoInterruptedError,
    UndoOutcome,
    UndoResult,
    newest_run,
    preview_newest_run,
    undo_newest_run,
)

from .undo_simulation import UndoSimulation


def _entry(
    source: Path, destination: Path, *, run_id: str = "run-new", backup: Path | None = None
) -> JournalEntry:
    return JournalEntry(
        run_id=run_id,
        committed_at=datetime.now().astimezone(),
        source=source,
        destination=destination,
        backup=backup,
    )


def _undo(journal: Path) -> tuple[UndoResult, ...]:
    return undo_newest_run(read_journal(journal).entries, path=journal)


@pytest.fixture
def journal(tmp_path: Path) -> Path:
    """Locate a journal file inside the test folder."""
    return tmp_path / "state" / "undo-journal.jsonl"


def _setup_restored(tmp_path: Path) -> JournalEntry:
    destination = tmp_path / "sorted" / "b.txt"
    destination.parent.mkdir()
    destination.write_text("moved")
    return _entry(tmp_path / "a.txt", destination)


def _setup_original_folder_deleted(tmp_path: Path) -> JournalEntry:
    (tmp_path / "b.txt").write_text("moved")
    return _entry(tmp_path / "gone" / "deeper" / "a.txt", tmp_path / "b.txt")


def _setup_case_only_rename(tmp_path: Path) -> JournalEntry:
    (tmp_path / "Report.pdf").write_text("report")
    return _entry(tmp_path / "Report.PDF", tmp_path / "Report.pdf")


def _setup_original_name_taken(tmp_path: Path) -> JournalEntry:
    (tmp_path / "a.txt").write_text("newcomer")
    (tmp_path / "b.txt").write_text("moved")
    return _entry(tmp_path / "a.txt", tmp_path / "b.txt")


def _setup_hard_linked_names(tmp_path: Path) -> JournalEntry:
    (tmp_path / "b.txt").write_text("moved")
    (tmp_path / "a.txt").hardlink_to(tmp_path / "b.txt")
    return _entry(tmp_path / "a.txt", tmp_path / "b.txt")


def _setup_folder_missing(tmp_path: Path) -> JournalEntry:
    return _entry(tmp_path / "a.txt", tmp_path / "unplugged" / "b.txt")


def _setup_not_found(tmp_path: Path) -> JournalEntry:
    return _entry(tmp_path / "a.txt", tmp_path / "b.txt")


def _setup_not_found_with_backup(tmp_path: Path) -> JournalEntry:
    backup = tmp_path / "b.txt.bak"
    backup.write_text("replaced")
    return _entry(tmp_path / "a.txt", tmp_path / "b.txt", backup=backup)


@pytest.mark.parametrize(
    ("setup", "outcome", "expected_files", "line_removed", "backup_restored"),
    [
        pytest.param(
            _setup_restored, UndoOutcome.RESTORED, {"a.txt": "moved"}, True, False, id="restored"
        ),
        pytest.param(
            _setup_original_folder_deleted,
            UndoOutcome.RESTORED,
            {"gone/deeper/a.txt": "moved"},
            True,
            False,
            id="original-folder-recreated",
        ),
        pytest.param(
            _setup_case_only_rename,
            UndoOutcome.RESTORED,
            {"Report.PDF": "report"},
            True,
            False,
            id="case-only-rename",
        ),
        pytest.param(
            _setup_original_name_taken,
            UndoOutcome.ORIGINAL_NAME_TAKEN,
            {"a.txt": "newcomer", "b.txt": "moved"},
            False,
            False,
            id="original-name-taken",
        ),
        pytest.param(
            _setup_hard_linked_names,
            UndoOutcome.ORIGINAL_NAME_TAKEN,
            {"a.txt": "moved", "b.txt": "moved"},
            False,
            False,
            id="hard-linked-names",
        ),
        pytest.param(
            _setup_folder_missing,
            UndoOutcome.FOLDER_MISSING,
            {},
            False,
            False,
            id="folder-missing",
        ),
        pytest.param(_setup_not_found, UndoOutcome.NOT_FOUND, {}, True, False, id="not-found"),
        pytest.param(
            _setup_not_found_with_backup,
            UndoOutcome.NOT_FOUND,
            {"b.txt": "replaced"},
            True,
            True,
            id="not-found-with-backup",
        ),
    ],
)
def test_undo_outcomes(
    tmp_path: Path,
    journal: Path,
    setup: Callable[[Path], JournalEntry],
    outcome: UndoOutcome,
    expected_files: dict[str, str],
    line_removed: bool,
    backup_restored: bool,
) -> None:
    """Verify each check gives its outcome, moves only restorable files, and keeps blocked lines."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    entry = setup(workspace)
    write_journal(journal, [entry])

    expected = (
        UndoResult(
            entry=entry,
            outcome=outcome,
            backup_restored=backup_restored,
            missing_folder=MissingFolder(path=entry.destination.parent, file_path=None)
            if outcome is UndoOutcome.FOLDER_MISSING
            else None,
        ),
    )
    assert preview_newest_run([entry]) == expected
    results = _undo(journal)

    assert results == expected
    files = {
        path.relative_to(workspace).as_posix(): path.read_text()
        for path in workspace.rglob("*")
        if path.is_file()
    }
    assert files == expected_files
    assert read_journal(journal).entries == (() if line_removed else (entry,))


def test_undo_restores_the_replaced_file_from_its_backup(tmp_path: Path, journal: Path) -> None:
    """Verify the file a run overwrote comes back from its backup."""
    destination = tmp_path / "b.txt"
    destination.write_text("moved")
    backup = tmp_path / "b.txt.bak"
    backup.write_text("replaced")
    source = tmp_path / "a.txt"
    write_journal(journal, [_entry(source, destination, backup=backup)])

    results = _undo(journal)

    assert [result.backup_restored for result in results] == [True]
    assert source.read_text() == "moved"
    assert destination.read_text() == "replaced"
    assert not backup.exists()


def test_undo_reverses_in_reverse_order(tmp_path: Path, journal: Path) -> None:
    """Verify a name freed and reused within one run is unwound, and previewed, correctly."""
    a, b, c = tmp_path / "a.txt", tmp_path / "b.txt", tmp_path / "c.txt"
    b.write_text("original a")
    a.write_text("original c")
    entries = [_entry(a, b), _entry(c, a)]
    write_journal(journal, entries)

    predicted = preview_newest_run(entries)
    results = _undo(journal)

    assert predicted == results
    assert {result.outcome for result in results} == {UndoOutcome.RESTORED}
    assert a.read_text() == "original a"
    assert c.read_text() == "original c"
    assert not b.exists()


def test_kept_file_leaves_the_journal_and_stays(tmp_path: Path, journal: Path) -> None:
    """Verify a kept file and its backup stay, and the next undo reaches the older run."""
    # Given: A newest run with a file that replaced another, and a file of an older run
    older = _entry(tmp_path / "old.txt", tmp_path / "old-moved.txt", run_id="run-old")
    backup = tmp_path / "b.txt.bak"
    kept = _entry(tmp_path / "a.txt", tmp_path / "b.txt", backup=backup)
    restored = _entry(tmp_path / "c.txt", tmp_path / "d.txt")
    for path in (older.destination, kept.destination, restored.destination, backup):
        path.write_text(path.name)
    write_journal(journal, [older, kept, restored])
    entries = read_journal(journal).entries
    chosen = frozenset({kept})

    # When: Undoing the run without the kept file
    predicted = preview_newest_run(entries, kept=chosen)
    results = undo_newest_run(entries, path=journal, kept=chosen)

    # Then: Only the other file moves, and the whole run is out of the journal
    assert (
        predicted
        == results
        == (
            UndoResult(entry=kept, outcome=UndoOutcome.KEPT),
            UndoResult(entry=restored, outcome=UndoOutcome.RESTORED),
        )
    )
    assert kept.destination.read_text() == "b.txt"
    assert backup.read_text() == "b.txt.bak"
    assert not kept.source.exists()
    assert restored.source.read_text() == "d.txt"
    assert read_journal(journal).entries == (older,)

    # When: Undoing again
    _undo(journal)

    # Then: The older run goes back
    assert older.source.read_text() == "old-moved.txt"


def test_kept_file_can_block_another_file(tmp_path: Path, journal: Path) -> None:
    """Verify a file stays when a kept file has its original name."""
    a, b, c = tmp_path / "a.txt", tmp_path / "b.txt", tmp_path / "c.txt"
    b.write_text("original a")
    a.write_text("original c")
    blocked, kept = _entry(a, b), _entry(c, a)
    write_journal(journal, [blocked, kept])
    chosen = frozenset({kept})

    predicted = preview_newest_run([blocked, kept], kept=chosen)
    results = undo_newest_run([blocked, kept], path=journal, kept=chosen)

    assert predicted == results
    assert [result.outcome for result in results] == [
        UndoOutcome.ORIGINAL_NAME_TAKEN,
        UndoOutcome.KEPT,
    ]
    assert (a.read_text(), b.read_text()) == ("original c", "original a")
    (line,) = read_journal(journal).entries
    assert (line.source, line.destination) == (blocked.source, blocked.destination)


def _write(contents: dict[Path, str]) -> None:
    for path, content in contents.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)


def _undo_keeping(journal: Path, *sources: Path) -> dict[str, UndoResult]:
    """Undo the newest run, keep the files with the given original paths, and map results by them."""
    entries = read_journal(journal).entries
    run = newest_run(entries)
    kept = frozenset(entry for entry in run if entry.source in sources)
    predicted = preview_newest_run(entries, kept=kept)
    results = undo_newest_run(entries, path=journal, kept=kept)
    assert predicted == results
    return {original.source.name: result for original, result in zip(run, results, strict=True)}


def _spread_over_runs(entries: list[JournalEntry], *, same_run: bool) -> list[JournalEntry]:
    """Give each entry its own time, and its own run unless they share one."""
    start = datetime.now().astimezone()
    return [
        replace(
            entry,
            run_id="run" if same_run else f"run-{number}",
            committed_at=start + timedelta(seconds=number),
        )
        for number, entry in enumerate(entries)
    ]


@pytest.mark.parametrize("same_run", [True, False], ids=["same-run", "earlier-run"])
def test_file_replaced_by_a_kept_file_goes_back_from_its_backup(
    tmp_path: Path, journal: Path, same_run: bool
) -> None:
    """Verify the next undo restores the replaced file, and leaves the kept one alone."""
    # Given: A second file that replaced the first one, which is now in a backup
    first, second = tmp_path / "first.txt", tmp_path / "second.txt"
    shared, backup = tmp_path / "shared.txt", tmp_path / "shared.txt.bak"
    _write({shared: "SECOND", backup: "FIRST"})
    write_journal(
        journal,
        _spread_over_runs(
            [_entry(first, shared), _entry(second, shared, backup=backup)], same_run=same_run
        ),
    )

    # When: Keeping the second file
    results = _undo_keeping(journal, second)

    # Then: Nothing moves, and the first file's line names the backup
    assert (shared.read_text(), backup.read_text()) == ("SECOND", "FIRST")
    (line,) = read_journal(journal).entries
    assert (line.source, line.destination) == (first, backup)
    if same_run:
        assert results["first.txt"].outcome is UndoOutcome.REPLACED_BY_KEPT_FILE
        assert results["first.txt"].entry.destination == backup

    # When: Undoing again
    results = _undo_keeping(journal)

    # Then: The first file is back under its old name
    assert results["first.txt"].outcome is UndoOutcome.RESTORED
    assert (first.read_text(), shared.read_text()) == ("FIRST", "SECOND")
    assert read_journal(journal).entries == ()


@pytest.mark.parametrize("same_run", [True, False], ids=["same-run", "earlier-run"])
def test_file_overwritten_by_a_kept_file_is_reported_as_gone(
    tmp_path: Path, journal: Path, same_run: bool
) -> None:
    """Verify undo never puts the kept file in the place of one that was overwritten."""
    first, second, shared = (tmp_path / name for name in ["first.txt", "second.txt", "shared.txt"])
    _write({shared: "SECOND"})
    write_journal(
        journal,
        _spread_over_runs([_entry(first, shared), _entry(second, shared)], same_run=same_run),
    )

    results = _undo_keeping(journal, second)
    if not same_run:
        results = _undo_keeping(journal)

    assert results["first.txt"].outcome is UndoOutcome.LOST
    assert shared.read_text() == "SECOND"
    assert not first.exists()
    assert read_journal(journal).entries == ()


@pytest.mark.parametrize("same_run", [True, False], ids=["same-run", "earlier-run"])
def test_moved_on_file_still_goes_back_when_its_old_path_is_kept(
    tmp_path: Path, journal: Path, same_run: bool
) -> None:
    """Verify a file that moved twice returns once the kept file leaves the path between."""
    # Given: x went to s and on to t, then y took s
    x, s, t, y = (tmp_path / f"{name}.txt" for name in "xsty")
    _write({t: "X", s: "Y"})
    write_journal(
        journal,
        _spread_over_runs([_entry(x, s), _entry(s, t), _entry(y, s)], same_run=same_run),
    )

    # When: Keeping y and undoing until nothing more can go back
    _undo_keeping(journal, y)
    _undo_keeping(journal)

    # Then: Both files stay, and x is still in the journal
    assert (s.read_text(), t.read_text()) == ("Y", "X")
    assert [line.source for line in read_journal(journal).entries] == [x, s]

    # When: The person moves y away
    s.rename(y)
    _undo_keeping(journal)
    if not same_run:
        _undo_keeping(journal)

    # Then: x is back
    assert (x.read_text(), y.read_text()) == ("X", "Y")
    assert read_journal(journal).entries == ()


def test_keeping_a_later_change_lets_an_older_undo_take_the_file_back(
    tmp_path: Path, journal: Path
) -> None:
    """Verify an older run finds its file where the kept change left it."""
    x, s, t = (tmp_path / f"{name}.txt" for name in "xst")
    _write({t: "X"})
    write_journal(journal, _spread_over_runs([_entry(x, s), _entry(s, t)], same_run=False))

    _undo_keeping(journal, s)
    assert t.read_text() == "X"
    _undo_keeping(journal)

    assert x.read_text() == "X"
    assert read_journal(journal).entries == ()


def test_file_replaced_by_a_blocked_file_waits_for_it(tmp_path: Path, journal: Path) -> None:
    """Verify undo never moves the blocked file under the line of the file it replaced."""
    first, second = tmp_path / "first.txt", tmp_path / "second.txt"
    shared, backup = tmp_path / "shared.txt", tmp_path / "shared.txt.bak"
    _write({shared: "SECOND", backup: "FIRST", second: "NEWCOMER"})
    lines = _spread_over_runs(
        [_entry(first, shared), _entry(second, shared, backup=backup)], same_run=True
    )
    write_journal(journal, lines)

    results = _undo_keeping(journal)

    assert results["first.txt"].outcome is UndoOutcome.LATER_CHANGE_STAYS
    assert (shared.read_text(), backup.read_text()) == ("SECOND", "FIRST")
    assert read_journal(journal).entries == tuple(lines)


def test_kept_file_stops_the_backup_of_an_older_line(tmp_path: Path, journal: Path) -> None:
    """Verify each file of a pile under one name goes back when the top one is kept."""
    # Given: Three runs that gave their file the same name
    sources = [tmp_path / f"{name}.txt" for name in ["one", "two", "three"]]
    shared = tmp_path / "shared.txt"
    first_backup, second_backup = tmp_path / "shared.txt.bak", tmp_path / "shared.txt.bak2"
    _write({shared: "three", first_backup: "one", second_backup: "two"})
    write_journal(
        journal,
        _spread_over_runs(
            [
                _entry(source, shared, backup=backup)
                for source, backup in zip(sources, [None, first_backup, second_backup], strict=True)
            ],
            same_run=False,
        ),
    )

    # When: Keeping the last file, then undoing twice
    _undo_keeping(journal, sources[2])
    results = _undo_keeping(journal)
    _undo_keeping(journal)

    # Then: The other two are back, and undo said that the backup did not return in between
    assert results["two.txt"].backup_stays
    assert [path.read_text() for path in [*sources[:2], shared]] == ["one", "two", "three"]


def test_line_never_takes_over_the_backup_of_another_file(tmp_path: Path, journal: Path) -> None:
    """Verify three files at one path stay apart after the middle one is kept out of turn."""
    # Given: Two replaced files, the first moved on by a later run, and a newcomer at two old names
    first, second, third = (tmp_path / f"{name}.txt" for name in ("one", "two", "three"))
    shared, elsewhere = tmp_path / "shared.txt", tmp_path / "elsewhere.txt"
    first_backup, second_backup = tmp_path / "shared.txt.bak", tmp_path / "shared.txt.bak2"
    _write({elsewhere: "one", second_backup: "two", shared: "three"})
    _write({first: "newcomer", third: "newcomer"})
    *older, last = _spread_over_runs(
        [
            _entry(first, shared),
            _entry(second, shared, backup=first_backup),
            _entry(third, shared, backup=second_backup),
            _entry(first_backup, elsewhere),
        ],
        same_run=True,
    )
    write_journal(journal, [*older, replace(last, run_id="last")])
    _undo_keeping(journal, first_backup)

    # When: Keeping the second file while the third has to wait, then the third, then undoing
    _undo_keeping(journal, second)
    _undo_keeping(journal, third)
    first.unlink()
    _undo_keeping(journal)

    # Then: The first file is back, and the others are where they were
    assert first.read_text() == "one"
    assert (second_backup.read_text(), shared.read_text()) == ("two", "three")


def test_kept_file_is_found_under_another_letter_case(
    case_blind_folder: Path, journal: Path
) -> None:
    """Verify a name in another letter case never makes undo move the kept file."""
    first, second = case_blind_folder / "first.txt", case_blind_folder / "second.txt"
    backup = case_blind_folder / "Report.txt.bak"
    _write({case_blind_folder / "report.txt": "SECOND", backup: "FIRST"})
    write_journal(
        journal,
        _spread_over_runs(
            [
                _entry(first, case_blind_folder / "Report.txt"),
                _entry(second, case_blind_folder / "report.txt", backup=backup),
            ],
            same_run=True,
        ),
    )

    _undo_keeping(journal, second)
    assert (case_blind_folder / "report.txt").read_text() == "SECOND"
    _undo_keeping(journal)

    assert first.read_text() == "FIRST"


def test_name_freed_in_another_letter_case_is_free(case_blind_folder: Path, journal: Path) -> None:
    """Verify the preview sees that a move frees a name, whatever its letter case."""
    a, b, c = (case_blind_folder / f"{name}.txt" for name in "abc")
    _write({b: "a", case_blind_folder / "A.txt": "c"})
    write_journal(
        journal,
        _spread_over_runs([_entry(a, b), _entry(c, case_blind_folder / "A.txt")], same_run=True),
    )

    results = _undo_keeping(journal)

    assert {result.outcome for result in results.values()} == {UndoOutcome.RESTORED}


def test_names_that_differ_in_case_are_two_files_where_the_disk_says_so(
    tmp_path: Path, journal: Path
) -> None:
    """Verify keeping a file does not block another with the same name in other letters."""
    first, second = tmp_path / "first.txt", tmp_path / "second.txt"
    upper, lower = tmp_path / "Report.txt", tmp_path / "report.txt"
    _write({upper: "FIRST", lower: "SECOND"})
    if upper.read_text() == "SECOND":
        pytest.skip("the disk treats names as equal in any letter case")
    write_journal(
        journal,
        _spread_over_runs([_entry(first, upper), _entry(second, lower)], same_run=True),
    )

    results = _undo_keeping(journal, second)

    assert results["first.txt"].outcome is UndoOutcome.RESTORED


@pytest.mark.parametrize("fails_at", ["backup", "file"])
def test_ctrl_c_finishes_the_file_and_its_backup(
    tmp_path: Path, journal: Path, monkeypatch: pytest.MonkeyPatch, fails_at: str
) -> None:
    """Verify one Ctrl-C never leaves a backup without a record, and stops before the next file."""
    # Given: Two moves, where the one undone first replaced a file
    first = _entry(tmp_path / "a.txt", tmp_path / "b.txt")
    second = _entry(tmp_path / "c.txt", tmp_path / "d.txt", backup=tmp_path / "d.txt.bak")
    _write({first.destination: "a", second.destination: "c", tmp_path / "d.txt.bak": "old"})
    write_journal(journal, [first, second])

    def _press_ctrl_c_during_a_move(source: Path, destination: Path, *, keep_backup: bool) -> None:
        if source.name.endswith(".bak") == (fails_at == "backup"):
            signal.raise_signal(signal.SIGINT)
        committing.move_file(source=source, destination=destination, keep_backup=keep_backup)

    monkeypatch.setattr(undoing, "move_file", _press_ctrl_c_during_a_move)
    handler_before = signal.getsignal(signal.SIGINT)

    # When: Undoing
    with pytest.raises(UndoInterruptedError) as error_info:
        _undo(journal)

    # Then: The file and its backup are back, and the other move is still in the journal
    assert signal.getsignal(signal.SIGINT) == handler_before
    assert [result.outcome for result in error_info.value.results] == [UndoOutcome.RESTORED]
    assert error_info.value.untouched_count == 1
    assert (second.source.read_text(), second.destination.read_text()) == ("c", "old")
    assert read_journal(journal).entries == (first,)


@pytest.mark.parametrize("error", [KeyboardInterrupt(), OSError("disk full")])
def test_line_follows_a_backup_that_could_not_return(
    tmp_path: Path, journal: Path, monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    """Verify the older line names the backup when its file stays there after a failure."""
    first, second = tmp_path / "first.txt", tmp_path / "second.txt"
    shared, backup = tmp_path / "shared.txt", tmp_path / "shared.txt.bak"
    _write({shared: "SECOND", backup: "FIRST"})
    write_journal(
        journal,
        _spread_over_runs(
            [_entry(first, shared), _entry(second, shared, backup=backup)], same_run=False
        ),
    )

    def _fail_for_the_backup(source: Path, destination: Path, *, keep_backup: bool) -> None:
        if source == backup and destination == shared:
            raise error
        committing.move_file(source=source, destination=destination, keep_backup=keep_backup)

    monkeypatch.setattr(undoing, "move_file", _fail_for_the_backup)
    with pytest.raises((UndoError, UndoInterruptedError)):
        _undo(journal)

    (line,) = read_journal(journal).entries
    assert line.destination == backup
    _undo(journal)
    assert first.read_text() == "FIRST"


def _fail_write(path: Path, entries: object, **_options: object) -> None:
    raise JournalWriteError(path, OSError("disk full"))


def _press_ctrl_c_twice_after_the_move(
    source: Path, destination: Path, *, keep_backup: bool
) -> None:
    committing.move_file(source=source, destination=destination, keep_backup=keep_backup)
    signal.raise_signal(signal.SIGINT)
    signal.raise_signal(signal.SIGINT)


@pytest.mark.parametrize("cause", ["by hand", "second ctrl-c", "failed journal write"])
def test_file_that_is_back_without_a_record_still_reaches_its_first_name(
    tmp_path: Path, journal: Path, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    """Verify an older run still returns a file after its later move was reversed unrecorded."""
    # Given: A file moved by two runs, and the later move reversed or cut short
    first, middle, last = (tmp_path / f"{name}.txt" for name in "abc")
    last.write_text("content")
    write_journal(
        journal, _spread_over_runs([_entry(first, middle), _entry(middle, last)], same_run=False)
    )
    with monkeypatch.context() as patch:
        if cause == "by hand":
            last.rename(middle)
        elif cause == "second ctrl-c":
            patch.setattr(undoing, "move_file", _press_ctrl_c_twice_after_the_move)
            with pytest.raises(UndoInterruptedError):
                _undo(journal)
        else:
            patch.setattr(undoing, "write_journal", _fail_write)
            with pytest.raises(UndoError):
                _undo(journal)

    # When: Undoing until the journal is empty
    while read_journal(journal).entries:
        _undo_keeping(journal)

    # Then: The file has its first name
    assert first.read_text() == "content"
    assert not middle.exists()
    assert not last.exists()


def test_file_moved_back_by_hand_is_reported_and_its_backup_returns(
    tmp_path: Path, journal: Path
) -> None:
    """Verify undo finishes the entry of a file that already has its original name."""
    source, destination = tmp_path / "a.txt", tmp_path / "b.txt"
    backup = tmp_path / "b.txt.bak"
    _write({source: "moved", backup: "replaced"})
    write_journal(journal, [_entry(source, destination, backup=backup)])

    results = _undo_keeping(journal)

    assert (source.read_text(), destination.read_text()) == ("moved", "replaced")
    assert results["a.txt"].outcome is UndoOutcome.ALREADY_BACK
    assert results["a.txt"].backup_restored
    assert read_journal(journal).entries == ()


@pytest.mark.parametrize("same_run", [True, False], ids=["same-run", "later-run"])
@pytest.mark.parametrize("is_kept", [True, False], ids=["kept-there", "put-back"])
def test_another_file_at_the_original_name_is_not_taken_for_a_missing_one(
    tmp_path: Path, journal: Path, same_run: bool, is_kept: bool
) -> None:
    """Verify undo remembers which file it left at a path, so no older line moves that file."""
    # Given: A file that moved on from a path and was deleted, and another that has the path since
    start, path, gone, elsewhere = (
        tmp_path / f"{name}.txt" for name in ("start", "path", "gone", "elsewhere")
    )
    other = _entry(elsewhere, path) if is_kept else _entry(path, elsewhere)
    _write({other.destination: "other"})
    first, *later = _spread_over_runs(
        [_entry(start, path), _entry(path, gone), other], same_run=False
    )
    if same_run:
        later = [replace(entry, run_id="later") for entry in later]
    write_journal(journal, [first, *later])

    # When: Undoing every run
    _undo_keeping(journal, *([elsewhere] if is_kept else []))
    while read_journal(journal).entries:
        _undo_keeping(journal)

    # Then: The other file is still there
    assert path.read_text() == "other"
    assert not start.exists()


def test_failed_journal_write_leaves_the_file_and_its_line_together(
    tmp_path: Path, journal: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify undo reverses its move when it cannot record it, and reports nothing as restored."""
    source, destination = tmp_path / "a.txt", tmp_path / "b.txt"
    destination.write_text("moved")
    entry = _entry(source, destination)
    write_journal(journal, [entry])
    monkeypatch.setattr(undoing, "write_journal", _fail_write)

    with pytest.raises(UndoError, match="disk full") as error_info:
        _undo(journal)

    assert destination.read_text() == "moved"
    assert not source.exists()
    assert error_info.value.results == ()
    assert read_journal(journal).entries == (entry,)


@pytest.mark.parametrize("same_run", [True, False], ids=["same-run", "older-run"])
def test_undo_names_the_file_an_older_run_can_no_longer_put_back(
    tmp_path: Path, journal: Path, same_run: bool
) -> None:
    """Verify a person learns at once that a missing file also ends the undo of an older run."""
    first, middle, last = (tmp_path / f"{name}.txt" for name in "abc")
    write_journal(
        journal, _spread_over_runs([_entry(first, middle), _entry(middle, last)], same_run=same_run)
    )

    results = _undo_keeping(journal)

    # A line of the same run is reported by itself
    assert results["b.txt"].ended_undo_of == (() if same_run else (first,))


def _write_runs(journal: Path, *moves: tuple[Path, Path, Path | None]) -> None:
    """Record one run for each move, given as its source, destination, and backup."""
    entries = [_entry(source, destination, backup=backup) for source, destination, backup in moves]
    write_journal(journal, _spread_over_runs(entries, same_run=False))


def _undo_without(journal: Path, folder: Path, *sources: Path) -> dict[str, UndoResult]:
    """Undo while a folder is away, as on a drive that is not connected.

    The files with the given original paths are kept or let go.
    """
    away = folder.with_name("away")
    folder.rename(away)
    results = _undo_keeping(journal, *sources)
    assert not folder.exists()
    away.rename(folder)
    return results


def test_undo_remembers_a_file_on_a_drive_that_was_away(tmp_path: Path, journal: Path) -> None:
    """Verify a file left on a drive is not taken for a deleted one after an undo without it."""
    start, gone, other = (tmp_path / f"{name}.txt" for name in ("start", "gone", "other"))
    path = tmp_path / "drive" / "path.txt"
    _write({gone: "first", path: "other", tmp_path / "unrelated2.txt": "unrelated"})
    _write_runs(
        journal,
        (start, path, None),
        (path, gone, None),
        (other, path, None),
        (tmp_path / "unrelated.txt", tmp_path / "unrelated2.txt", None),
    )
    *entries, unrelated = read_journal(journal).entries
    write_journal(journal, entries)
    _undo_keeping(journal, other)
    write_journal(journal, [*read_journal(journal).entries, unrelated])

    _undo_without(journal, path.parent)
    gone.unlink()
    while read_journal(journal).entries:
        _undo_keeping(journal)

    assert path.read_text() == "other"
    assert not start.exists()


def test_file_waits_for_a_drive_that_holds_another_at_its_path(
    tmp_path: Path, journal: Path
) -> None:
    """Verify undo neither recreates the folder of the other file nor gives up on that file."""
    start, middle, elsewhere = (tmp_path / f"{name}.txt" for name in ("start", "middle", "other"))
    path = tmp_path / "drive" / "path.txt"
    _write({path: "first", elsewhere: "other"})
    _write_runs(journal, (start, middle, None), (path, elsewhere, None), (middle, path, None))
    _undo_keeping(journal, middle)

    results = _undo_without(journal, path.parent)

    assert results["path.txt"].outcome is UndoOutcome.FOLDER_MISSING
    assert results["path.txt"].missing_folder == MissingFolder(
        path=path.parent, file_path=elsewhere
    )
    assert elsewhere.read_text() == "other"
    assert not any(entry.is_lost for entry in read_journal(journal).entries)


def test_file_moved_back_to_a_drive_is_not_given_up_while_the_drive_is_away(
    tmp_path: Path, journal: Path
) -> None:
    """Verify undo waits when the drive could tell that the file is back."""
    first, last = tmp_path / "first.txt", tmp_path / "last.txt"
    middle = tmp_path / "drive" / "middle.txt"
    _write({middle: "content"})
    _write_runs(journal, (first, middle, None), (middle, last, None))

    results = _undo_without(journal, middle.parent)
    assert results["middle.txt"].outcome is UndoOutcome.FOLDER_MISSING
    assert results["middle.txt"].missing_folder == MissingFolder(path=middle.parent, file_path=None)

    _undo_keeping(journal)
    _undo_keeping(journal)
    assert first.read_text() == "content"


def test_backup_on_a_drive_that_is_away_is_not_forgotten(tmp_path: Path, journal: Path) -> None:
    """Verify the entry that knows the backup stays until undo can return the backup."""
    source, kept_place = tmp_path / "source.txt", tmp_path / "kept.txt"
    path = tmp_path / "drive" / "path.txt"
    backup = path.with_name("path.txt.bak")
    _write({kept_place: "moved", backup: "replaced"})
    _write_runs(journal, (source, path, backup), (path, kept_place, None))
    _undo_keeping(journal, path)

    results = _undo_without(journal, path.parent)
    assert results["source.txt"].outcome is UndoOutcome.FOLDER_MISSING
    assert results["source.txt"].missing_folder == MissingFolder(
        path=path.parent, file_path=kept_place
    )

    _undo_keeping(journal)
    assert (source.read_text(), path.read_text()) == ("moved", "replaced")


def test_backup_is_remembered_when_a_newer_file_waits_for_a_drive(
    tmp_path: Path, journal: Path
) -> None:
    """Verify a backup that returns to its place can still go back to its path later."""
    first, path, other = (tmp_path / f"{name}.txt" for name in ("first", "path", "other"))
    waiting, on_drive = tmp_path / "waiting.txt", tmp_path / "drive" / "on_drive.txt"
    backup = tmp_path / "path.txt.bak"
    _write({path: "first", other: "replaced", on_drive: "waiting"})
    older, moved_backup, newest = (
        _entry(first, path, backup=backup),
        _entry(backup, other),
        _entry(waiting, on_drive),
    )
    entries = _spread_over_runs([older, moved_backup, newest], same_run=False)
    # The two newest changes are one run
    write_journal(journal, [*entries[:2], replace(entries[2], run_id=entries[1].run_id)])

    _undo_without(journal, on_drive.parent)
    _undo_keeping(journal)
    _undo_keeping(journal)

    assert (first.read_text(), path.read_text()) == ("first", "replaced")


def test_older_line_gives_up_a_path_that_two_files_could_have(
    tmp_path: Path, journal: Path
) -> None:
    """Verify undo moves nothing when a missing file may have taken the place of another."""
    start, middle, path, elsewhere = (
        tmp_path / f"{name}.txt" for name in ("start", "middle", "path", "elsewhere")
    )
    _write({path: "first", elsewhere: "other"})
    _write_runs(journal, (start, middle, None), (path, elsewhere, None), (middle, path, None))
    _undo_keeping(journal, middle)
    path.unlink()
    elsewhere.rename(path)

    results = _undo_keeping(journal)
    assert results["path.txt"].outcome is UndoOutcome.NOT_FOUND
    assert results["path.txt"].ended_undo_of == (start,)

    results = _undo_keeping(journal)
    assert results["start.txt"].outcome is UndoOutcome.LOST
    assert path.read_text() == "other"
    assert not start.exists()


def test_letting_go_of_a_deleted_file_frees_the_older_runs(tmp_path: Path, journal: Path) -> None:
    """Verify a deleted folder holds up undo only until the person lets its file go."""
    # Given: A renamed file, and a report that moved twice and was deleted with its first folder
    other, renamed = tmp_path / "other one.txt", tmp_path / "other-one.txt"
    report, cleaned, filed = (
        tmp_path / name
        for name in ("inbox/tax report.txt", "inbox/tax-report.txt", "project/tax-report.txt")
    )
    filed.parent.mkdir(exist_ok=True)
    _write({renamed: "other"})
    _write_runs(journal, (other, renamed, None), (report, cleaned, None), (cleaned, filed, None))
    journal_before = journal.read_text()

    # When: Undoing without letting it go
    waiting = _undo_keeping(journal)[cleaned.name]

    # Then: Nothing changes, and the result says what undo waits for
    assert waiting.outcome is UndoOutcome.FOLDER_MISSING
    assert waiting.outcome.is_failure
    assert waiting.missing_folder == MissingFolder(path=report.parent, file_path=None)
    assert journal.read_text() == journal_before

    # When: Letting it go
    let_go = _undo_keeping(journal, cleaned)[cleaned.name]

    # Then: Only its line leaves, and the older run is known to be unable to put it back
    assert let_go.outcome is UndoOutcome.LET_GO
    assert not let_go.outcome.is_failure
    assert let_go.ended_undo_of == (report,)
    assert renamed.read_text() == "other"
    assert len(read_journal(journal).entries) == 2

    # When: Undoing the older runs
    assert _undo_keeping(journal)[report.name].outcome is UndoOutcome.LOST
    _undo_keeping(journal)

    # Then: The other file has its old name again
    assert other.read_text() == "other"
    assert read_journal(journal).entries == ()


def test_letting_go_changes_nothing_for_the_other_files_of_a_drive(
    tmp_path: Path, journal: Path
) -> None:
    """Verify a drive that comes back still has its files, for every line that stayed."""
    # Given: Two files that a second run moved on, both on a drive that is not connected
    first, second = tmp_path / "first.txt", tmp_path / "second.txt"
    drive = tmp_path / "drive"
    names = ("first 1.txt", "second 1.txt", "first 2.txt", "second 2.txt")
    first_middle, second_middle, first_last, second_last = (drive / name for name in names)
    _write({first_last: "FIRST", second_last: "SECOND"})
    entries = _spread_over_runs(
        [
            _entry(first, first_middle),
            _entry(second, second_middle),
            _entry(first_middle, first_last),
            _entry(second_middle, second_last),
        ],
        same_run=False,
    )
    entries = [
        replace(entry, run_id="older" if number < 2 else "newer")
        for number, entry in enumerate(entries)
    ]
    write_journal(journal, entries)

    # When: Letting the first one go
    results = _undo_without(journal, drive, first_middle)

    # Then: The line of the other one and its older line are as they were
    assert results[first_middle.name].outcome is UndoOutcome.LET_GO
    assert results[first_middle.name].ended_undo_of == ()
    assert results[second_middle.name].outcome is UndoOutcome.FOLDER_MISSING
    remaining = read_journal(journal).entries
    assert (remaining[1], remaining[2]) == (entries[1], entries[3])

    # When: Undoing both runs with the drive connected
    _undo_keeping(journal)
    _undo_keeping(journal)

    # Then: Both files are back, also the one that was let go
    assert (first.read_text(), second.read_text()) == ("FIRST", "SECOND")
    assert read_journal(journal).entries == ()


def test_letting_go_leaves_the_backup_in_place(tmp_path: Path, journal: Path) -> None:
    """Verify the replaced file does not go back when the person lets its replacement go."""
    source, path = tmp_path / "source.txt", tmp_path / "drive" / "path.txt"
    backup = path.with_name("path.txt.bak")
    _write({path: "moved", backup: "replaced"})
    _write_runs(journal, (source, path, backup))

    results = _undo_without(journal, path.parent, source)

    assert results["source.txt"].outcome is UndoOutcome.LET_GO
    assert not results["source.txt"].backup_restored
    assert (path.read_text(), backup.read_text()) == ("moved", "replaced")
    assert read_journal(journal).entries == ()


def test_overwritten_file_is_given_up_when_its_replacement_goes_back(
    tmp_path: Path, journal: Path
) -> None:
    """Verify undo never takes a new file for one that was overwritten without a backup."""
    first, second, shared = (tmp_path / name for name in ["first.txt", "second.txt", "shared.txt"])
    _write({shared: "SECOND"})
    _write_runs(journal, (first, shared, None), (second, shared, None))

    results = _undo_keeping(journal)
    assert results["second.txt"].outcome is UndoOutcome.RESTORED
    assert results["second.txt"].ended_undo_of == (first,)
    shared.write_text("newcomer")

    assert _undo_keeping(journal)["first.txt"].outcome is UndoOutcome.LOST
    assert shared.read_text() == "newcomer"
    assert not first.exists()


def test_random_runs_and_undos_never_mix_up_files(tmp_path: Path) -> None:
    """Verify previews, contents, and journal lines over many random runs with kept files."""
    for seed in range(40):
        UndoSimulation(root=tmp_path / str(seed), seed=seed).play()


def test_undo_touches_only_the_newest_run(tmp_path: Path, journal: Path) -> None:
    """Verify older runs keep their lines and files, also when asked to keep a file of one."""
    old_destination = tmp_path / "old-moved.txt"
    old_destination.write_text("old")
    new_destination = tmp_path / "new-moved.txt"
    new_destination.write_text("new")
    old_entry = _entry(tmp_path / "old.txt", old_destination, run_id="run-old")
    new_entry = _entry(tmp_path / "new.txt", new_destination)
    write_journal(journal, [old_entry, new_entry])

    undo_newest_run([old_entry, new_entry], path=journal, kept=frozenset({old_entry}))

    assert read_journal(journal).entries == (old_entry,)
    assert old_destination.read_text() == "old"
    assert (tmp_path / "new.txt").read_text() == "new"


def test_undo_of_a_large_run_writes_the_journal_anew_only_once(
    tmp_path: Path, journal: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify the time for each file does not grow with the number of files in the journal."""
    entries = [_entry(tmp_path / f"a{number}", tmp_path / f"b{number}") for number in range(9)]
    for entry in entries:
        entry.destination.touch()
    write_journal(journal, entries)
    journal_files: set[int] = set()
    line_counts: list[int] = []

    def _look_at_the_journal(source: Path, destination: Path, *, keep_backup: bool) -> None:
        journal_files.add(journal.stat().st_ino)
        line_counts.append(len(read_journal(journal).entries))
        committing.move_file(source=source, destination=destination, keep_backup=keep_backup)

    monkeypatch.setattr(undoing, "move_file", _look_at_the_journal)

    _undo(journal)

    assert line_counts == [9, 8, 7, 6, 5, 4, 3, 2, 1]
    assert len(journal_files) == 2


def test_undo_rewrites_the_journal_after_each_file(
    tmp_path: Path, journal: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify an interrupted undo leaves a journal that matches the files on disk."""
    first = _entry(tmp_path / "a.txt", tmp_path / "b.txt")
    second = _entry(tmp_path / "c.txt", tmp_path / "d.txt")
    (tmp_path / "b.txt").write_text("b")
    (tmp_path / "d.txt").write_text("d")
    write_journal(journal, [first, second])
    calls = 0

    def _interrupt_on_second_call(source: Path, destination: Path, *, keep_backup: bool) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise KeyboardInterrupt
        committing.move_file(source=source, destination=destination, keep_backup=keep_backup)

    monkeypatch.setattr(undoing, "move_file", _interrupt_on_second_call)

    with pytest.raises(KeyboardInterrupt):
        _undo(journal)

    assert read_journal(journal).entries == (first,)
    assert (tmp_path / "c.txt").read_text() == "d"


def test_undo_stops_with_an_error_when_a_move_fails(
    tmp_path: Path, journal: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify a failed move stops the undo, names both paths, and keeps unrestored lines."""
    first = _entry(tmp_path / "a.txt", tmp_path / "b.txt")
    second = _entry(tmp_path / "c.txt", tmp_path / "d.txt")
    (tmp_path / "b.txt").write_text("b")
    (tmp_path / "d.txt").write_text("d")
    write_journal(journal, [first, second])
    calls = 0

    def _fail_on_second_call(source: Path, destination: Path, *, keep_backup: bool) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            msg = "disk full"
            raise OSError(msg)
        committing.move_file(source=source, destination=destination, keep_backup=keep_backup)

    monkeypatch.setattr(undoing, "move_file", _fail_on_second_call)

    with pytest.raises(UndoError) as error_info:
        _undo(journal)

    message = str(error_info.value)
    assert str(first.source) in message
    assert str(first.destination) in message
    assert "disk full" in message
    assert read_journal(journal).entries == (first,)
    assert (tmp_path / "b.txt").read_text() == "b"


def _fail_backup_move(source: Path, destination: Path, *, keep_backup: bool) -> None:
    if source.name.endswith(".bak"):
        msg = "backup disk unreadable"
        raise OSError(msg)
    committing.move_file(source=source, destination=destination, keep_backup=keep_backup)


def _occupy_destination_after_move(source: Path, destination: Path, *, keep_backup: bool) -> None:
    committing.move_file(source=source, destination=destination, keep_backup=keep_backup)
    source.write_text("appeared meanwhile")


@pytest.mark.parametrize(
    ("patched_move", "cause"),
    [
        pytest.param(_fail_backup_move, "backup disk unreadable", id="backup-move-fails"),
        pytest.param(_occupy_destination_after_move, "already exists", id="destination-occupied"),
    ],
)
def test_undo_reports_a_backup_that_cannot_return(
    tmp_path: Path,
    journal: Path,
    monkeypatch: pytest.MonkeyPatch,
    patched_move: Callable[..., None],
    cause: str,
) -> None:
    """Verify a restored file leaves the journal and the error names where the backup still is."""
    source, destination, backup = tmp_path / "a.txt", tmp_path / "b.txt", tmp_path / "b.txt.bak"
    destination.write_text("moved")
    backup.write_text("replaced")
    write_journal(journal, [_entry(source, destination, backup=backup)])
    monkeypatch.setattr(undoing, "move_file", patched_move)

    with pytest.raises(UndoError) as error_info:
        _undo(journal)

    message = str(error_info.value)
    assert str(backup) in message
    assert str(destination) in message
    assert cause in message
    assert source.read_text() == "moved"
    assert backup.read_text() == "replaced"
    assert read_journal(journal).entries == ()


def test_newest_run_selects_the_last_run_in_file_order() -> None:
    """Verify only the last run's entries are taken, in file order."""
    old = _entry(Path("/a"), Path("/b"), run_id="run-old")
    new_first = _entry(Path("/c"), Path("/d"))
    new_second = _entry(Path("/e"), Path("/f"))

    assert newest_run([old, new_first, new_second]) == (new_first, new_second)
    assert newest_run([]) == ()


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores folder permissions")
def test_undo_stops_when_a_path_cannot_be_checked(tmp_path: Path, journal: Path) -> None:
    """Verify an unreadable folder stops undo with an error naming the entry, keeping its line."""
    handled = _entry(tmp_path / "c.txt", tmp_path / "gone.txt")
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "b.txt").write_text("moved")
    blocked = _entry(tmp_path / "a.txt", locked / "b.txt")
    write_journal(journal, [blocked, handled])
    locked.chmod(0)
    try:
        with pytest.raises(UndoError) as error_info:
            _undo(journal)
    finally:
        locked.chmod(0o700)

    assert str(blocked.destination) in str(error_info.value)
    assert error_info.value.results == (UndoResult(entry=handled, outcome=UndoOutcome.NOT_FOUND),)
    assert read_journal(journal).entries == (blocked,)
    assert (locked / "b.txt").read_text() == "moved"


def test_undo_reports_a_restored_file_whose_entry_cannot_be_removed(
    tmp_path: Path, journal: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify undo names a restored file that it can neither record nor move again."""
    source, destination = tmp_path / "a.txt", tmp_path / "b.txt"
    destination.write_text("moved")
    entry = _entry(source, destination)
    write_journal(journal, [entry])

    def _move_only_back(source: Path, destination: Path, *, keep_backup: bool) -> None:
        if destination == entry.destination:
            msg = "folder is read-only"
            raise OSError(msg)
        committing.move_file(source=source, destination=destination, keep_backup=keep_backup)

    monkeypatch.setattr(undoing, "move_file", _move_only_back)
    monkeypatch.setattr(undoing, "write_journal", _fail_write)

    with pytest.raises(UndoError) as error_info:
        _undo(journal)

    message = str(error_info.value)
    assert str(source) in message
    assert str(destination) in message
    assert "disk full" in message
    assert error_info.value.results == (UndoResult(entry=entry, outcome=UndoOutcome.RESTORED),)
    assert source.read_text() == "moved"
