"""Tests for the review screen as part of a run."""

import pkgutil
import signal
from pathlib import Path

import cappa
import pytest
from cappa.base import invoke
from nclutils import pp

from neatfile.approval import CLOSED_WITHOUT_CHANGES_MESSAGE, KEYBOARD_LOST_MESSAGE
from neatfile.cli import STOPPED_MESSAGE, NeatFile, configure_output, main
from neatfile.commands import STOPPED_WITHOUT_CHANGES_MESSAGE
from neatfile.features import committing, journal_path, read_journal
from neatfile.review import ScreenModel, ScreenOutcome
from neatfile.views.results import PUT_BACK_HINT

CLEAN_ARGS = ["--date-format", "", "--separator", "dash"]


def run(*args: str):
    """Run neatfile and return its exit code."""
    with pytest.raises(cappa.Exit) as error:
        invoke(obj=NeatFile, argv=[*args], deps=[configure_output])
    return error.value.code


def test_enter_applies_the_reviewed_changes(create_file, press_on_screen):
    """Verify the files move as the person left them, and the run is recorded."""
    first, second, third = (
        create_file(name, content=name) for name in ["baz qux.txt", "foo bar.txt", "waldo fred.txt"]
    )
    press_on_screen("e", "2", "enter", "down", "space", "enter")

    code = run("clean", str(first), str(second), str(third), *CLEAN_ARGS)

    assert code == 0
    assert {path.name: path.read_text() for path in first.parent.glob("*.txt")} == {
        "baz-qux2.txt": "baz qux.txt",
        "foo bar.txt": "foo bar.txt",
        "waldo-fred.txt": "waldo fred.txt",
    }
    assert len(read_journal(journal_path()).entries) == 2


@pytest.mark.parametrize(
    ("key", "expected_code"),
    [("q", 0), ("escape", 0), ("interrupt", 1)],
    ids=["q", "escape", "ctrl-c"],
)
def test_closing_changes_nothing(create_file, press_on_screen, capsys, key, expected_code):
    """Verify leaving the screen moves no file and records nothing."""
    file = create_file("foo bar.txt")
    press_on_screen("e", "2", "enter", key)

    code = run("clean", str(file), *CLEAN_ARGS)

    assert code == expected_code
    assert file.exists()
    assert not journal_path().exists()
    assert CLOSED_WITHOUT_CHANGES_MESSAGE in capsys.readouterr().out


@pytest.mark.parametrize("error", [EOFError(), OSError(5, "Input/output error")])
def test_lost_keyboard_changes_nothing(create_file, press_on_screen, capsys, error):
    """Verify a terminal that goes away while the screen is open is an error, not an approval."""
    file = create_file("foo bar.txt")
    press_on_screen("down", error)

    code = run("clean", str(file), *CLEAN_ARGS)

    assert code == 1
    assert file.exists()
    assert KEYBOARD_LOST_MESSAGE in capsys.readouterr().err


@pytest.mark.parametrize("args", [["--yes"], ["--dry-run"]])
def test_screen_stays_closed_when_nobody_should_answer(create_file, press_on_screen, args):
    """Verify `--yes` and a dry run never wait for a key."""
    file = create_file("foo bar.txt")
    opened = press_on_screen()

    run("clean", str(file), *CLEAN_ARGS, *args)

    assert not opened


def test_screen_stays_closed_when_output_is_not_a_terminal(
    create_file, press_on_screen, use_terminal
):
    """Verify a script never waits for a key."""
    file = create_file("foo bar.txt")
    opened = press_on_screen()
    use_terminal(output_is_terminal=False)

    run("clean", str(file), *CLEAN_ARGS)

    assert not opened
    assert not file.exists()


@pytest.mark.parametrize(
    ("keys", "name"),
    [
        pytest.param(("q",), "foo-bar.txt", id="closed"),
        pytest.param(("d", *"2025-03-31", "enter", "enter"), "2025-03-31-foo-bar.txt", id="dated"),
    ],
)
def test_screen_opens_when_nothing_changes(create_file, press_on_screen, keys, name):
    """Verify a person can change a file that needs no change, or leave it."""
    file = create_file("foo-bar.txt")
    press_on_screen(*keys)

    assert run("clean", str(file), *CLEAN_ARGS) == 0

    assert [path.name for path in file.parent.glob("*.txt")] == [name]


def test_screen_stays_closed_when_no_file_was_found(press_on_screen, tmp_path):
    """Verify there is nothing to review when no path exists."""
    opened = press_on_screen()

    assert run("clean", str(tmp_path / "missing.txt"), *CLEAN_ARGS) == 1
    assert not opened


def test_file_without_a_folder_opens_the_screen(tmp_path, create_file, press_on_screen):
    """Verify a person can file something that matched nothing, also when no other file changes."""
    file = create_file("big orange bear.txt")
    press_on_screen("f", *"dog", "enter", "enter")

    code = run("sort", str(file), "--project", "mock_jd_project")

    assert code == 0
    assert (tmp_path / "project" / "40-49 dog" / "big orange bear.txt").exists()


def test_file_left_without_a_folder_exits_1(create_file, press_on_screen):
    """Verify applying the other files still reports the one that had no folder."""
    files = [create_file(name) for name in ["lazy dog.txt", "big orange bear.txt"]]
    press_on_screen("enter")

    code = run("sort", *map(str, files), "--project", "mock_jd_project")

    assert code == 1
    assert [file.exists() for file in files] == [False, True]


@pytest.mark.parametrize("is_terminal", [True, False])
def test_ctrl_c_while_reading_names_changes_nothing(
    create_file, use_terminal, monkeypatch, capsys, is_terminal
):
    """Verify stopping before the review leaves every file, and a script reads no path."""
    use_terminal(output_is_terminal=is_terminal)
    files = [create_file(name) for name in ("foo bar.txt", "baz qux.txt")]

    def interrupt(**_options: object) -> None:
        signal.raise_signal(signal.SIGINT)

    monkeypatch.setattr("neatfile.features.planning.clean_name", interrupt)

    code = run("clean", *map(str, files), *CLEAN_ARGS)

    output = capsys.readouterr()
    assert code == 1
    assert all(file.exists() for file in files)
    assert not journal_path().exists()
    assert STOPPED_WITHOUT_CHANGES_MESSAGE in output.err
    assert not output.out


def test_ctrl_c_while_moving_reports_counts(create_file, use_terminal, monkeypatch, capsys):
    """Verify Ctrl-C finishes the current file, says how far the run came, and undo reverts it.

    An impatient person presses it again while the counts are printed.
    """
    use_terminal()
    files = [create_file(name) for name in ("a one.txt", "b two.txt", "c three.txt")]

    def move_file(*, source: Path, destination: Path, keep_backup: bool) -> Path | None:
        if source.name == "b two.txt":
            signal.raise_signal(signal.SIGINT)
        return committing.move_file(source=source, destination=destination, keep_backup=keep_backup)

    monkeypatch.setattr("neatfile.features.applying.move_file", move_file)
    press_ctrl_c_before("neatfile.commands.print_result", monkeypatch)

    code = run("clean", *map(str, files), "--yes", *CLEAN_ARGS)

    assert code == 1
    assert [file.exists() for file in files] == [False, False, True]
    assert PUT_BACK_HINT.format(files="them") in capsys.readouterr().out

    assert run("undo", "--yes") == 0
    assert all(file.exists() for file in files)


def press_ctrl_c_before(target: str, monkeypatch, *, presses: int = 1) -> None:
    """Press Ctrl-C at the moment that a function is called, and then let it do its work."""
    function = pkgutil.resolve_name(target)

    def interrupted(*args: object, **kwargs: object) -> object:
        for _ in range(presses):
            signal.raise_signal(signal.SIGINT)
        return function(*args, **kwargs)

    monkeypatch.setattr(target, interrupted)


@pytest.mark.parametrize("is_terminal", [True, False], ids=["terminal", "script"])
@pytest.mark.parametrize("step", ["trim_journal", "print_result"])
def test_ctrl_c_after_the_last_move_still_reports_it(
    create_file, use_terminal, monkeypatch, capsys, step, is_terminal
):
    """Verify a person who stops too late learns what the run did, and undo can revert it."""
    use_terminal(output_is_terminal=is_terminal)
    file = create_file("foo bar.txt")

    with monkeypatch.context() as patch:
        press_ctrl_c_before(f"neatfile.commands.{step}", patch)
        code = run("clean", str(file), "--yes", *CLEAN_ARGS)

    output = capsys.readouterr()
    assert code == 0
    assert "foo-bar.txt" in output.out
    assert run("undo", "--yes") == 0
    assert file.exists()


@pytest.mark.parametrize("is_terminal", [True, False], ids=["terminal", "script"])
def test_ctrl_c_after_the_last_undo_still_reports_it(
    create_file, use_terminal, monkeypatch, capsys, is_terminal
):
    """Verify a person who stops an undo too late learns which files are back."""
    use_terminal(output_is_terminal=is_terminal)
    file = create_file("foo bar.txt")
    run("clean", str(file), "--yes", *CLEAN_ARGS)
    capsys.readouterr()
    press_ctrl_c_before("neatfile.undo_commands.print_undo_result", monkeypatch)

    code = run("undo", "--yes")

    assert code == 0
    assert file.exists()
    assert "foo bar.txt" in capsys.readouterr().out


@pytest.mark.parametrize("step", ["trim_journal", "print_result"])
def test_second_ctrl_c_after_the_last_move_ends_the_run(create_file, monkeypatch, step):
    """Verify a run that cannot finish, such as one that waits for another, can be stopped."""
    file = create_file("foo bar.txt")
    press_ctrl_c_before(f"neatfile.commands.{step}", monkeypatch, presses=2)

    with pytest.raises(KeyboardInterrupt):
        run("clean", str(file), "--yes", *CLEAN_ARGS)

    assert len(read_journal(journal_path()).entries) == 1


def test_ctrl_c_while_waiting_for_another_run_changes_nothing(create_file, monkeypatch, capsys):
    """Verify a run that waits to write the journal stops at the first Ctrl-C."""
    file = create_file("foo bar.txt")
    press_ctrl_c_before("neatfile.features.journal.journal_lock", monkeypatch)

    code = run("clean", str(file), "--yes", *CLEAN_ARGS)

    assert code == 1
    assert file.exists()
    assert STOPPED_WITHOUT_CHANGES_MESSAGE in capsys.readouterr().err


def test_ctrl_c_anywhere_else_ends_without_a_script_line(mocker, capsys):
    """Verify a script never reads the message about Ctrl-C as a path."""
    mocker.patch("neatfile.cli.run", side_effect=KeyboardInterrupt)

    with pytest.raises(cappa.Exit) as error:
        main()

    output = capsys.readouterr()
    assert error.value.code == 1
    assert STOPPED_MESSAGE in output.err
    assert not output.out


@pytest.mark.parametrize("error", [None, OSError(5, "Input/output error")])
def test_messages_wait_until_the_screen_closes(create_file, press_on_screen, mocker, capsys, error):
    """Verify nothing prints over the screen, and nothing said meanwhile is lost."""
    file = create_file("foo bar.txt")
    press_on_screen()
    shown_while_open: list[str] = []

    def run_screen(_model: ScreenModel) -> ScreenOutcome:
        pp.warning("held warning")
        pp.info("held note")
        shown_while_open.append("".join(capsys.readouterr()))
        if error is not None:
            raise error
        return ScreenOutcome.CLOSE

    mocker.patch("neatfile.review.screen.run_screen", autospec=True, side_effect=run_screen)

    run("clean", str(file), *CLEAN_ARGS)

    shown = "".join(capsys.readouterr())
    assert shown_while_open == [""]
    assert shown.count("held warning") == shown.count("held note") == 1
