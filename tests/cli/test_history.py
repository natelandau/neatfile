"""Test the history command."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import cappa
import pytest
from cappa.base import invoke

from neatfile.cli import NeatFile, configure_output
from neatfile.features.journal import JournalEntry, journal_path, write_journal
from neatfile.undo_commands import (
    JOURNAL_DAMAGED_LINES_IGNORED_MESSAGE,
    NO_RUNS_JOURNAL_OFF_MESSAGE,
    NO_RUNS_MESSAGE,
)

STARTED = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def _run(argv: list[str]) -> int | str | None:
    """Invoke the CLI and return its exit code."""
    try:
        invoke(obj=NeatFile, argv=argv, deps=[configure_output])
    except cappa.Exit as exit_info:
        return exit_info.code
    return 0


def _entry(run_id: str, source: str, *, minute: int, command: str | None = "clean") -> JournalEntry:
    return JournalEntry(
        run_id=run_id,
        committed_at=STARTED + timedelta(minutes=minute),
        source=Path(source),
        destination=Path("/dst") / Path(source).name,
        backup=None,
        command=command,
    )


def test_history_prints_one_line_per_run(capfdbinary) -> None:
    """Verify a pipe gets, per run, the time, command, count, and folder separated by tabs."""
    # Given: An older run in two folders and a newer one from an old journal line
    write_journal(
        journal_path(),
        [
            _entry("r1", "/inbox/a.txt", minute=0),
            _entry("r1", "/other/b.txt", minute=1),
            _entry("r2", "/inbox/c.txt", minute=10, command=None),
        ],
    )

    # When: Listing the runs without a terminal
    exit_code = _run(["history"])

    # Then: The newest run is first, and an unknown command is an empty field
    assert exit_code == 0
    assert capfdbinary.readouterr().out.splitlines() == [
        b"2026-12-01T09:10:00+00:00\t\t1\t/inbox",
        b"2026-12-01T09:00:00+00:00\tclean\t2\t/inbox\t/other",
    ]


def test_history_escapes_in_folder_names(capfdbinary) -> None:
    """Verify a folder name cannot add a field or a line, or be taken for another name."""
    write_journal(journal_path(), [_entry("r1", "/in\tbox\\t\n/a.txt", minute=0)])

    _run(["history"])

    assert (
        capfdbinary.readouterr().out == b"2026-12-01T09:00:00+00:00\tclean\t1\t/in\\tbox\\\\t\\n\n"
    )


@pytest.mark.parametrize("journal", ["missing", "empty", "turned-off"])
def test_history_with_nothing_to_list_says_why_and_exits_0(
    journal, write_user_config, capfd
) -> None:
    """Verify an empty list prints one message on standard error and nothing on standard output."""
    if journal != "missing":
        write_journal(
            journal_path(), [] if journal == "empty" else [_entry("r1", "/a/b", minute=0)]
        )
    if journal == "turned-off":
        write_user_config({"undo_history_runs": 0})

    exit_code = _run(["history"])

    captured = capfd.readouterr()
    assert exit_code == 0
    assert captured.out == ""
    expected = NO_RUNS_JOURNAL_OFF_MESSAGE if journal == "turned-off" else NO_RUNS_MESSAGE
    assert expected in " ".join(captured.err.split())


def test_history_skips_damaged_lines_and_reports_them(capfd) -> None:
    """Verify a line that cannot be read does not stop the list, and is named."""
    write_journal(journal_path(), [_entry("r1", "/inbox/a.txt", minute=0)])
    with journal_path().open("a", encoding="utf-8") as journal:
        journal.write("not json\n")

    exit_code = _run(["history"])

    captured = capfd.readouterr()
    assert exit_code == 0
    assert captured.out.splitlines() == ["2026-12-01T09:00:00+00:00\tclean\t1\t/inbox"]
    assert JOURNAL_DAMAGED_LINES_IGNORED_MESSAGE.format(line_numbers=2, path=journal_path()).split(
        ". "
    )[0] in " ".join(captured.err.split())


def test_history_with_an_unreadable_journal_exits_1(capfd) -> None:
    """Verify a journal that cannot be read prints an error and no list."""
    journal_path().mkdir(parents=True)

    exit_code = _run(["history"])

    captured = capfd.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    assert captured.err


def test_history_only_reads_the_journal() -> None:
    """Verify listing neither rewrites the journal nor creates its lock file."""
    write_journal(journal_path(), [_entry("r1", "/inbox/a.txt", minute=0)])
    before = journal_path().read_bytes()

    _run(["history"])

    assert journal_path().read_bytes() == before
    assert not journal_path().with_name(f"{journal_path().name}.lock").exists()


def test_history_in_a_terminal_lists_each_run(capsys, use_terminal) -> None:
    """Verify a person sees one row per run with the folder it came from."""
    use_terminal()
    write_journal(
        journal_path(),
        [_entry("r1", "/inbox/a.txt", minute=0), _entry("r2", "/docs/b.txt", minute=10)],
    )

    exit_code = _run(["history"])

    rows = capsys.readouterr().out.splitlines()
    assert exit_code == 0
    assert "/docs" in rows[0]
    assert "/inbox" in rows[1]


def test_history_leaves_out_a_line_still_being_written(capfd) -> None:
    """Verify a last line without a line break, which another run may be writing, is not reported."""
    write_journal(journal_path(), [_entry("r1", "/inbox/a.txt", minute=0)])
    with journal_path().open("a", encoding="utf-8") as journal:
        journal.write('{"run": "r2", "time": "2026-12-01T09')

    exit_code = _run(["history"])

    captured = capfd.readouterr()
    assert exit_code == 0
    assert captured.out.splitlines() == ["2026-12-01T09:00:00+00:00\tclean\t1\t/inbox"]
    assert captured.err == ""
