"""Test the undo command."""

import errno
import io
import os
import shutil
import signal
from pathlib import Path

import pytest

from neatfile.approval import (
    CLOSED_WITHOUT_CHANGES_MESSAGE,
    CONFIRMATION_NO_INPUT_MESSAGE,
    KEYBOARD_LOST_MESSAGE,
)
from neatfile.features import committing, journal_path, read_journal, undoing
from neatfile.features.journal import JournalWriteError
from neatfile.features.undoing import BOTH_COPIES_EXIST
from neatfile.review import screen
from neatfile.undo_commands import (
    FILES_CHANGED_MESSAGE,
    JOURNAL_CHANGED_MESSAGE,
    JOURNAL_DAMAGED_LINES_IGNORED_MESSAGE,
    NOTHING_TO_UNDO_MESSAGE,
)
from neatfile.utils.interrupts import second_interrupt_raises
from neatfile.views.undo_results import (
    ALREADY_BACK_REASON,
    CONTINUE_UNDO_HINT,
    LET_GO_ON_SCREEN_HINT,
)
from tests.cli.conftest import run_cli, without_whitespace

CLEAN_ARGS = ["--separator", "DASH", "--date-format", "", "--yes"]


def test_clean_then_undo_restores_names(create_file) -> None:
    """Verify undo gives cleaned files their old names and empties the journal."""
    # Given: Two files cleaned in one run
    first = create_file("foo bar.txt")
    second = create_file("baz qux.txt")
    run_cli(["clean", str(first), str(second), *CLEAN_ARGS])
    assert not first.exists()

    # When: Undoing the run
    exit_code = run_cli(["undo", "--yes"])

    # Then: Both files have their old names and the journal is empty
    assert exit_code == 0
    assert first.exists()
    assert second.exists()
    assert not first.with_name("foo-bar.txt").exists()
    assert not second.with_name("baz-qux.txt").exists()
    assert read_journal(journal_path()).entries == ()


def test_two_undos_revert_two_runs(create_file) -> None:
    """Verify each undo reverts one run, newest first."""
    # Given: Two clean runs on different files
    older = create_file("foo bar.txt")
    newer = create_file("baz qux.txt")
    run_cli(["clean", str(older), *CLEAN_ARGS])
    run_cli(["clean", str(newer), *CLEAN_ARGS])

    # When: Undoing once
    first_exit_code = run_cli(["undo", "--yes"])

    # Then: Only the newer run is reverted
    assert newer.exists()
    assert not older.exists()
    assert older.with_name("foo-bar.txt").exists()

    # When: Undoing again
    second_exit_code = run_cli(["undo", "--yes"])

    # Then: The older run is reverted too
    assert (first_exit_code, second_exit_code) == (0, 0)
    assert older.exists()
    assert read_journal(journal_path()).entries == ()


def test_sort_then_undo_moves_back(mock_project) -> None:
    """Verify undo moves a sorted file back to its original folder."""
    # Given: A file sorted into the project
    originals, _ = mock_project
    file = originals / "quick brown fox.txt"
    run_cli(["sort", str(file), "--project", "mock_folder_project"])
    assert not file.exists()

    # When: Undoing the sort
    exit_code = run_cli(["undo", "--yes"])

    # Then: The file is back in the originals folder
    assert exit_code == 0
    assert file.exists()


def test_undo_with_empty_journal(capsys) -> None:
    """Verify undo with no journal reports there is nothing to undo."""
    # When: Undoing with no journal
    exit_code = run_cli(["undo"])

    # Then: The command succeeds and says nothing is to be undone
    assert exit_code == 0
    assert NOTHING_TO_UNDO_MESSAGE in capsys.readouterr().err


def test_undo_dry_run_changes_nothing(create_file) -> None:
    """Verify a dry-run undo leaves the files and the journal alone."""
    # Given: A cleaned file
    file = create_file("foo bar.txt")
    run_cli(["clean", str(file), *CLEAN_ARGS])
    journal_before = journal_path().read_text()

    # When: Previewing the undo
    exit_code = run_cli(["undo", "-n"])

    # Then: The file keeps its new name and the journal is unchanged
    assert exit_code == 0
    assert not file.exists()
    assert file.with_name("foo-bar.txt").exists()
    assert journal_path().read_text() == journal_before


@pytest.mark.parametrize(
    ("stdin_text", "expected_code", "expected_message"),
    [
        pytest.param("n\n", 0, CLOSED_WITHOUT_CHANGES_MESSAGE, id="declined"),
        pytest.param("", 1, CONFIRMATION_NO_INPUT_MESSAGE, id="no-input"),
    ],
)
@pytest.mark.parametrize("terminal", [{"is_dumb": True}, {"rows": 15}], ids=["dumb", "small"])
def test_question_without_a_yes_changes_nothing(
    create_file,
    monkeypatch,
    capsys,
    use_terminal,
    terminal,
    stdin_text,
    expected_code,
    expected_message,
) -> None:
    """Verify a terminal that cannot show the screen asks, and restores nothing without a yes."""
    # Given: A cleaned file and the given stdin
    file = create_file("foo bar.txt")
    run_cli(["clean", str(file), *CLEAN_ARGS])
    use_terminal(**terminal)
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin_text))

    # When: Undoing without --yes
    exit_code = run_cli(["undo"])

    # Then: Nothing is restored and the outcome is reported
    assert exit_code == expected_code
    assert not file.exists()
    assert len(read_journal(journal_path()).entries) == 1
    captured = capsys.readouterr()
    assert without_whitespace(expected_message) in without_whitespace(captured.out + captured.err)


def test_undo_stops_when_another_run_is_recorded_before_confirmation(
    create_file, tmp_path, monkeypatch, capsys, press_on_screen
) -> None:
    """Verify undo moves nothing when the journal gains a newer run while the screen is open."""
    # Given: A cleaned file, and a second run that finishes while undo waits for a key
    first = create_file("foo bar.txt")
    second = create_file("baz qux.txt")
    run_cli(["clean", str(first), *CLEAN_ARGS])
    press_on_screen("space", "space", "enter")
    read_keys = screen.run_screen

    def _clean_another_file_then_read_keys(model) -> object:
        run_cli(["clean", str(second), *CLEAN_ARGS])
        return read_keys(model)

    monkeypatch.setattr(screen, "run_screen", _clean_another_file_then_read_keys)
    capsys.readouterr()

    # When: Undoing and confirming
    exit_code = run_cli(["undo"])

    # Then: Undo fails, both runs keep their files and journal lines, and the user is told why
    assert exit_code == 1
    assert first.with_name("foo-bar.txt").exists()
    assert second.with_name("baz-qux.txt").exists()
    assert len(read_journal(journal_path()).entries) == 2
    expected = JOURNAL_CHANGED_MESSAGE.format(path=journal_path().relative_to(tmp_path))
    captured = capsys.readouterr()
    assert without_whitespace(expected) in without_whitespace(captured.out + captured.err)


def test_undo_exits_1_when_a_file_is_skipped(create_file, tmp_path, capsys) -> None:
    """Verify undo skips a file whose old name is taken, names it, and fails."""
    # Given: A cleaned file, and a new file at its old name
    file = create_file("foo bar.txt", content="original")
    run_cli(["clean", str(file), *CLEAN_ARGS])
    file.write_text("newcomer")
    capsys.readouterr()

    # When: Undoing the run
    exit_code = run_cli(["undo", "--yes"])

    # Then: The command fails, names the file, and overwrites nothing
    assert exit_code == 1
    assert file.read_text() == "newcomer"
    assert file.with_name("foo-bar.txt").read_text() == "original"
    assert without_whitespace(
        str(file.with_name("foo-bar.txt").relative_to(tmp_path))
    ) in without_whitespace(capsys.readouterr().err)


def test_undo_warns_about_damaged_journal_lines(create_file, tmp_path, capsys) -> None:
    """Verify undo names the journal and the damaged lines it is about to drop."""
    # Given: A cleaned file and a damaged line at the end of the journal
    file = create_file("foo bar.txt")
    run_cli(["clean", str(file), *CLEAN_ARGS])
    with journal_path().open("a") as journal:
        journal.write("not json\n")
    capsys.readouterr()

    # When: Undoing the run
    exit_code = run_cli(["undo", "--yes"])

    # Then: The file is restored and the warning names the journal and the line
    assert exit_code == 0
    assert file.exists()
    expected = JOURNAL_DAMAGED_LINES_IGNORED_MESSAGE.format(
        line_numbers="2", path=journal_path().relative_to(tmp_path)
    )
    captured = capsys.readouterr()
    assert without_whitespace(expected) in without_whitespace(captured.out + captured.err)


@pytest.mark.parametrize("name", ["foo bar.txt", "foo \x1b[2J bar.txt"], ids=["plain", "escape"])
def test_undo_reports_an_undo_error(create_file, mocker, capsys, name) -> None:
    """Verify a failed move back is shown as a safe error with exit code 1, not a traceback."""
    # Given: A cleaned file, and moves that fail
    file = create_file(name)
    run_cli(["clean", str(file), *CLEAN_ARGS])
    assert not file.exists()
    mocker.patch.object(undoing, "move_file", side_effect=OSError("disk full"))
    capsys.readouterr()

    # When: Undoing the run
    exit_code = run_cli(["undo", "--yes"])

    # Then: The command fails and shows the error
    assert exit_code == 1
    captured = capsys.readouterr()
    assert "disk full" in captured.out + captured.err
    assert "\x1b" not in captured.out + captured.err


def test_clean_and_undo_paths_with_markup_brackets(create_file, monkeypatch, use_terminal) -> None:
    """Verify paths that look like Rich markup survive the undo tree."""
    # Given: A file whose full path contains a Rich closing tag, `notes [/old] [draft].txt`
    file = create_file("old] [draft].txt", path="notes [")

    # When: Cleaning it, then undoing with confirmation
    clean_exit_code = run_cli(["clean", str(file), *CLEAN_ARGS, "-v"])
    assert not file.exists()
    use_terminal(is_dumb=True)
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    undo_exit_code = run_cli(["undo"])

    # Then: Both commands succeed and the file has its original name
    assert (clean_exit_code, undo_exit_code) == (0, 0)
    assert [path.name for path in file.parent.iterdir()] == [file.name]


def test_undo_reports_restored_files_before_an_error(create_file, mocker, capfdbinary) -> None:
    """Verify a failed undo still reports the files it put back before the failure."""
    # Given: Two files cleaned in one run, and a disk that fails after the first one goes back
    first = create_file("foo bar.txt")
    second = create_file("baz qux.txt")
    run_cli(["clean", str(first), str(second), *CLEAN_ARGS])
    failing, restored = read_journal(journal_path()).entries
    move_file = undoing.move_file

    def _fail_for_one_file(source, destination, *, keep_backup) -> Path | None:
        if source == failing.destination:
            msg = "disk full"
            raise OSError(msg)
        return move_file(source=source, destination=destination, keep_backup=keep_backup)

    mocker.patch.object(undoing, "move_file", side_effect=_fail_for_one_file)
    capfdbinary.readouterr()

    # When: Undoing the run
    exit_code = run_cli(["undo", "--yes"])

    # Then: The command fails, lists the restored file, and keeps the other in the journal
    assert exit_code == 1
    captured = capfdbinary.readouterr()
    assert captured.out == os.fsencode(f"{restored.destination}\t{restored.source}\n")
    assert b"disk full" in captured.err
    assert restored.source.exists()
    assert failing.destination.exists()
    assert read_journal(journal_path()).entries == (failing,)


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores folder permissions")
@pytest.mark.parametrize("extra_args", [["-n"], ["--yes"], []], ids=["dry-run", "undo", "screen"])
def test_undo_reports_a_path_it_cannot_check(
    create_file, tmp_path, capsys, press_on_screen, extra_args
) -> None:
    """Verify an unreadable folder ends undo with an error naming the file, not a traceback."""
    # Given: A cleaned file inside a folder that is then made unreadable
    file = create_file("foo bar.txt", path="locked")
    run_cli(["clean", str(file), *CLEAN_ARGS])
    capsys.readouterr()
    file.parent.chmod(0)

    # When: Undoing the run
    try:
        exit_code = run_cli(["undo", *extra_args])
    finally:
        file.parent.chmod(0o700)

    # Then: The command fails, names the file, and leaves it where it is
    assert exit_code == 1
    assert without_whitespace(
        str(file.with_name("foo-bar.txt").relative_to(tmp_path))
    ) in without_whitespace("".join(capsys.readouterr()))
    assert file.with_name("foo-bar.txt").exists()


def test_undo_returns_the_replaced_file(create_file, tmp_path, capsys) -> None:
    """Verify undo returns the file the run replaced, and says so to a person reading the log."""
    # Given: A cleaned file that replaced another file, which was backed up
    file = create_file("foo bar.txt", content="new")
    replaced = create_file("foo-bar.txt", content="old")
    run_cli(["clean", str(file), *CLEAN_ARGS])
    capsys.readouterr()

    # When: Undoing the run
    exit_code = run_cli(["undo", "--yes"])

    # Then: Both files are back, and the message names the replaced one
    assert exit_code == 0
    assert (file.read_text(), replaced.read_text()) == ("new", "old")
    assert str(replaced.relative_to(tmp_path)) in capsys.readouterr().err


def test_undo_without_a_terminal_needs_yes(create_file, capsys) -> None:
    """Verify undo moves nothing when nobody can approve it, and names the flag that would."""
    file = create_file("foo bar.txt")
    run_cli(["clean", str(file), *CLEAN_ARGS])
    capsys.readouterr()

    exit_code = run_cli(["undo"])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "--yes" in captured.err
    assert not captured.out
    assert not file.exists()
    assert len(read_journal(journal_path()).entries) == 1


@pytest.mark.parametrize("args", [["--yes"], ["--dry-run"], ["--dry-run", "--yes"]])
def test_undo_yes_restores_without_the_screen(create_file, press_on_screen, args) -> None:
    """Verify `--yes` and a dry run never wait for a key, and the dry run wins."""
    file = create_file("foo bar.txt")
    run_cli(["clean", str(file), *CLEAN_ARGS])
    opened = press_on_screen()

    exit_code = run_cli(["undo", *args])

    assert exit_code == 0
    assert not opened
    assert file.exists() == ("--dry-run" not in args)


def test_kept_files_do_not_change_the_exit_code(create_file, press_on_screen) -> None:
    """Verify Enter puts back the files that were not kept, and drops the whole run."""
    first, second = create_file("baz qux.txt"), create_file("foo bar.txt")
    run_cli(["clean", str(first), str(second), *CLEAN_ARGS])
    press_on_screen("space", "enter")

    exit_code = run_cli(["undo"])

    assert exit_code == 0
    assert not first.exists()
    assert first.with_name("baz-qux.txt").exists()
    assert second.exists()
    assert read_journal(journal_path()).entries == ()


def test_keeping_every_file_reaches_the_older_run(create_file, press_on_screen) -> None:
    """Verify a kept run leaves the journal, so the next undo is for the run before it."""
    older, newer = create_file("foo bar.txt"), create_file("baz qux.txt")
    run_cli(["clean", str(older), *CLEAN_ARGS])
    run_cli(["clean", str(newer), *CLEAN_ARGS])
    press_on_screen("space", "enter")
    kept_exit_code = run_cli(["undo"])

    exit_code = run_cli(["undo", "--yes"])

    assert (kept_exit_code, exit_code) == (0, 0)
    assert not newer.exists()
    assert older.exists()


@pytest.mark.parametrize(
    ("key", "expected_code", "message"),
    [
        ("q", 0, CLOSED_WITHOUT_CHANGES_MESSAGE),
        ("escape", 0, CLOSED_WITHOUT_CHANGES_MESSAGE),
        ("interrupt", 1, CLOSED_WITHOUT_CHANGES_MESSAGE),
        (EOFError(), 1, KEYBOARD_LOST_MESSAGE),
    ],
    ids=["q", "escape", "ctrl-c", "lost-keyboard"],
)
def test_closing_the_undo_screen_changes_nothing(
    create_file, press_on_screen, capsys, key, expected_code, message
) -> None:
    """Verify leaving the screen moves no file and keeps the journal, also after a choice."""
    file = create_file("foo bar.txt")
    run_cli(["clean", str(file), *CLEAN_ARGS])
    journal_before = journal_path().read_text()
    press_on_screen("space", key)

    exit_code = run_cli(["undo"])

    assert exit_code == expected_code
    assert not file.exists()
    assert journal_path().read_text() == journal_before
    captured = capsys.readouterr()
    assert message in captured.out + captured.err


@pytest.mark.parametrize("extra_args", [["--yes"], ["-n"]], ids=["undo", "dry-run"])
def test_undo_script_output_lists_each_restored_file(create_file, capfdbinary, extra_args) -> None:
    """Verify a script gets the old and new path of each file that goes back, and nothing else."""
    # Given: Two cleaned files, one of which cannot go back
    restored, blocked = create_file("foo bar.txt"), create_file("baz qux.txt")
    run_cli(["clean", str(restored), str(blocked), *CLEAN_ARGS])
    blocked.write_text("newcomer")
    capfdbinary.readouterr()

    # When: Undoing the run
    exit_code = run_cli(["undo", *extra_args])

    # Then: Only the other one is on standard output
    assert exit_code == 1
    captured = capfdbinary.readouterr()
    assert captured.out == os.fsencode(f"{restored.with_name('foo-bar.txt')}\t{restored}\n")
    assert b"baz-qux.txt" in captured.err


def _free_the_old_name(entry) -> None:
    entry.source.unlink()


def _reconnect_the_folder_without_the_file(entry) -> None:
    entry.destination.parent.mkdir()


@pytest.mark.parametrize("change", [_free_the_old_name, _reconnect_the_folder_without_the_file])
def test_undo_never_touches_a_file_the_screen_said_would_stay(
    create_file, tmp_path, press_on_screen, monkeypatch, capsys, change
) -> None:
    """Verify Enter does only what was shown when the disk changed while the screen was open."""
    # Given: A run with one file that can go back and one that cannot
    can_return, stays = create_file("foo bar.txt"), create_file("baz qux.txt", path="drive")
    run_cli(["clean", str(can_return), str(stays), *CLEAN_ARGS])
    entry = next(
        entry for entry in read_journal(journal_path()).entries if entry.source.name == stays.name
    )
    if change is _free_the_old_name:
        stays.write_text("newcomer")
    else:
        entry.destination.unlink()
        entry.destination.parent.rmdir()
    journal_before = journal_path().read_text()
    press_on_screen("enter")
    read_keys = screen.run_screen

    def _change_the_disk_then_read_keys(model) -> object:
        change(entry)
        return read_keys(model)

    monkeypatch.setattr(screen, "run_screen", _change_the_disk_then_read_keys)

    # When: Undoing and pressing Enter
    exit_code = run_cli(["undo"])

    # Then: Nothing changes and the person is told to look again
    assert exit_code == 1
    assert not can_return.exists()
    assert journal_path().read_text() == journal_before
    assert FILES_CHANGED_MESSAGE in capsys.readouterr().err


def test_file_deleted_while_the_screen_is_open_does_not_stop_the_others(
    create_file, press_on_screen, monkeypatch
) -> None:
    """Verify the files that still can go back do, and the run fails for the one that is gone."""
    gone, other = create_file("foo bar.txt"), create_file("baz qux.txt")
    run_cli(["clean", str(gone), str(other), *CLEAN_ARGS])
    press_on_screen("enter")
    read_keys = screen.run_screen

    def _delete_then_read_keys(model) -> object:
        gone.with_name("foo-bar.txt").unlink()
        return read_keys(model)

    monkeypatch.setattr(screen, "run_screen", _delete_then_read_keys)

    exit_code = run_cli(["undo"])

    assert exit_code == 1
    assert other.exists()


@pytest.fixture
def report_in_deleted_folder(create_file) -> Path:
    """Clean a file, then clean another and delete it with its folder. Return the first one."""
    other = create_file("other one.txt")
    report = create_file("tax report.txt", path="inbox")
    run_cli(["clean", str(other), *CLEAN_ARGS])
    run_cli(["clean", str(report), *CLEAN_ARGS])
    shutil.rmtree(report.parent)
    return other


@pytest.mark.parametrize("asks", [False, True], ids=["yes", "small-terminal"])
def test_only_the_screen_lets_a_file_go(
    report_in_deleted_folder, monkeypatch, capsys, use_terminal, asks
) -> None:
    """Verify undo waits for the folder, names it, and points at the screen."""
    journal_before = journal_path().read_text()
    if asks:
        use_terminal(rows=15)
        monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    capsys.readouterr()

    exit_code = run_cli(["undo", *([] if asks else ["--yes"])])

    assert exit_code == 1
    assert journal_path().read_text() == journal_before
    captured = capsys.readouterr()
    message = without_whitespace(captured.out + captured.err)
    assert "inbox/" in message
    assert without_whitespace(LET_GO_ON_SCREEN_HINT) in message


def test_letting_a_file_go_reaches_the_older_run(report_in_deleted_folder, press_on_screen) -> None:
    """Verify Space and Enter get undo past a deleted folder, without a failure."""
    press_on_screen("space", "enter")

    exit_codes = [run_cli(["undo"]), run_cli(["undo", "--yes"])]

    assert exit_codes == [0, 0]
    assert report_in_deleted_folder.exists()
    assert read_journal(journal_path()).entries == ()


def test_next_undo_returns_the_file_that_a_kept_file_replaced(create_file, press_on_screen) -> None:
    """Verify each undo moves only the file its run moved, after a person kept a replacement."""
    # Given: Two runs that gave two files the same name, and the second one kept
    first = create_file("foo bar.txt")
    first.write_text("FIRST")
    run_cli(["clean", str(first), *CLEAN_ARGS])
    second = create_file("foo_bar.txt")
    second.write_text("SECOND")
    run_cli(["clean", str(second), *CLEAN_ARGS])
    press_on_screen("space", "enter")
    assert run_cli(["undo"]) == 0

    # When: Undoing the first run
    exit_code = run_cli(["undo", "--yes"])

    # Then: The first file has its name back, and the kept file has not moved
    assert exit_code == 0
    assert first.read_text() == "FIRST"
    assert first.with_name("foo-bar.txt").read_text() == "SECOND"
    assert not second.exists()


@pytest.mark.parametrize(
    ("presses", "restored_count"), [(1, 2), (2, 1)], ids=["between-files", "mid-move"]
)
def test_ctrl_c_reports_what_is_back_and_how_to_continue(
    create_file, monkeypatch, capfdbinary, presses, restored_count
) -> None:
    """Verify a script gets the restored files, a person the way on, and the next undo the rest."""
    # Given: Three cleaned files, and Ctrl-C while the second one moves back
    files = [create_file(name) for name in ("a one.txt", "b two.txt", "c three.txt")]
    run_cli(["clean", *map(str, files), *CLEAN_ARGS])
    capfdbinary.readouterr()

    def _press_ctrl_c(source: Path, destination: Path, *, keep_backup: bool) -> None:
        if destination.name == "b two.txt":
            with second_interrupt_raises():
                for _ in range(presses):
                    signal.raise_signal(signal.SIGINT)
        committing.move_file(source=source, destination=destination, keep_backup=keep_backup)

    # When: Undoing
    with monkeypatch.context() as patch:
        patch.setattr(undoing, "move_file", _press_ctrl_c)
        exit_code = run_cli(["undo", "--yes"])

    # Then: Only the restored files are on standard output, and the rest is on standard error
    output = capfdbinary.readouterr()
    assert exit_code == 1
    assert len(output.out.decode().splitlines()) == restored_count
    message = without_whitespace(output.err.decode())
    assert without_whitespace(CONTINUE_UNDO_HINT) in message

    # When: Undoing again
    # Then: Every file is back
    assert run_cli(["undo", "--yes"]) == 0
    assert all(file.exists() for file in files)


def test_file_moved_back_by_hand_is_not_a_failure(create_file, capsys) -> None:
    """Verify undo succeeds and says so when a person was faster."""
    file = create_file("foo bar.txt")
    run_cli(["clean", str(file), *CLEAN_ARGS])
    file.with_name("foo-bar.txt").rename(file)
    capsys.readouterr()

    exit_code = run_cli(["undo", "--yes"])

    assert exit_code == 0
    assert file.exists()
    assert read_journal(journal_path()).entries == ()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert without_whitespace(ALREADY_BACK_REASON) in without_whitespace(captured.err)


def _fail_with_input_error(source: Path, destination: Path) -> None:
    raise OSError(errno.EIO, "drive failure")


def _copy_without_deleting(source: Path, destination: Path) -> None:
    shutil.copy(source, destination)
    message = "cannot delete the original"
    raise committing.MoveError(message, source=source, destination=destination, backup=None)


def _press_ctrl_c_twice(source: Path, destination: Path) -> None:
    with second_interrupt_raises():
        signal.raise_signal(signal.SIGINT)
        signal.raise_signal(signal.SIGINT)


@pytest.mark.parametrize(
    ("second_move", "cause", "is_copied"),
    [
        (_fail_with_input_error, "drive failure", False),
        (_copy_without_deleting, "cannot delete the original", True),
        (_press_ctrl_c_twice, "Ctrl-C", False),
    ],
)
def test_undo_names_every_place_of_a_file_it_could_not_record(
    create_file, tmp_path, monkeypatch, capsys, second_move, cause, is_copied
) -> None:
    """Verify a person learns what failed and where the file is when undo cannot reverse a move."""
    # Given: A journal that cannot be written, and a file that cannot move a second time
    file = create_file("foo bar.txt")
    run_cli(["clean", str(file), *CLEAN_ARGS])
    capsys.readouterr()
    moves: list[Path] = []

    def _move_once(source: Path, destination: Path, *, keep_backup: bool) -> None:
        moves.append(source)
        if len(moves) > 1:
            second_move(source, destination)
        committing.move_file(source=source, destination=destination, keep_backup=keep_backup)

    def _fail_write(path: Path, entries: object, **_options: object) -> None:
        raise JournalWriteError(path, OSError("disk full"))

    monkeypatch.setattr(undoing, "move_file", _move_once)
    monkeypatch.setattr(undoing, "write_journal", _fail_write)

    # When: Undoing
    exit_code = run_cli(["undo", "--yes"])

    # Then: The message names both paths, both causes, and a second copy only when there is one
    assert exit_code == 1
    message = without_whitespace(capsys.readouterr().err)
    for part in ("disk full", cause, "foo bar.txt", "foo-bar.txt"):
        assert without_whitespace(part) in message
    assert file.exists()
    assert file.with_name("foo-bar.txt").exists() == is_copied
    assert (without_whitespace(BOTH_COPIES_EXIST) in message) == is_copied
