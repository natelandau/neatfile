"""Tests for choosing with keys which files an undo puts back."""

import os
import re
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from neatfile.features import JournalEntry, UndoOutcome
from neatfile.review import ScreenOutcome, UndoState
from neatfile.review.closing_keys import NOTHING_TO_APPLY_MESSAGE, QUIT_QUESTION
from neatfile.review.layout import SIDE_BY_SIDE_COLUMNS
from neatfile.review.undo_details import (
    AFTER_LABEL,
    FILE_FOUND_MESSAGE,
    FILE_NOT_FOUND_MESSAGE,
    KEPT_FILE_HAS_NAME_MESSAGE,
    UNDO_ADVICE_MESSAGES,
)
from neatfile.review.undo_state import (
    ALREADY_BACK_GROUP,
    CANNOT_GO_BACK_GROUP,
    KEEP_HINT,
    KEPT_LABEL,
    LET_GO_HINT,
    LET_GO_LABEL,
    PUT_BACK_HINT,
    REMOVE_HINT,
    RETURN_HINT,
    WAIT_HINT,
    WILL_GO_BACK_GROUP,
    undo_title,
)
from neatfile.views.text import UNDER_A_MINUTE_AGO, UNICODE_SYMBOLS
from tests.review.conftest import draw, group_of, key_line, list_pane, press_all, selected_line
from tests.review.key_press_work import MAX_CALLS_PER_ADDED_FILE, calls_per_added_file, count_calls

NOW = datetime.now().astimezone()


@pytest.fixture
def moved(tmp_path):
    """Return a function that records a move, and makes the moved file unless told not to."""

    def _moved(old: str, new: str, *, backup=None, exists=True, run_id="run-new") -> JournalEntry:
        entry = JournalEntry(
            run_id=run_id,
            committed_at=NOW,
            source=tmp_path / "inbox" / old,
            destination=tmp_path / "work" / new,
            backup=None if backup is None else tmp_path / "work" / backup,
            command="process",
        )
        entry.source.parent.mkdir(exist_ok=True)
        entry.destination.parent.mkdir(exist_ok=True)
        if exists:
            entry.destination.write_text(old)
        if entry.backup is not None:
            entry.backup.write_text("replaced")
        return entry

    return _moved


@pytest.fixture
def chain(moved):
    """Return two entries where the second file has the first one's old name."""
    first = moved("a.txt", "b.txt")
    second = moved("c.txt", "unused.txt", exists=False)
    second = JournalEntry(
        run_id=second.run_id,
        committed_at=second.committed_at,
        source=second.source,
        destination=first.source,
        backup=None,
    )
    second.destination.write_text("c")
    return first, second


def details(state):
    """Return the text of the details on a wide screen, with wrapped lines joined."""
    lines = [line[66:].strip("│ ") for line in draw(state)[1:-2]]
    return " ".join(line for line in lines if line)


def details_text(state, *, width, height):
    """Return the text of the details on a screen of any size, with wrapped lines joined."""
    lines = draw(state, width=width, height=height)[1:-1]
    is_side_by_side = width >= SIDE_BY_SIDE_COLUMNS
    return " ".join(
        (line[line.index("│", 1) :] if is_side_by_side and "│" in line[1:] else line).strip("│ ")
        for line in lines
    )


def without_spaces(text):
    """Return text that compares equal wherever it was wrapped."""
    return "".join(text.split())


def outcomes(state):
    """Return what undo would do with each file, by original name."""
    return {result.entry.source.name: result.outcome for result in state.results}


def test_space_keeps_and_restores_again(moved):
    """Verify Space takes a file out of the undo and puts it in again."""
    first, second = moved("a.txt", "a2.txt"), moved("b.txt", "b2.txt")
    state = UndoState([first, second])
    assert PUT_BACK_HINT.format(count=2) in key_line(state)
    assert KEEP_HINT in key_line(state)

    state.press("space")

    assert state.kept == frozenset({first})
    assert outcomes(state) == {"a.txt": UndoOutcome.KEPT, "b.txt": UndoOutcome.RESTORED}
    assert KEPT_LABEL in selected_line(state)
    assert UNICODE_SYMBOLS.excluded in selected_line(state)
    assert PUT_BACK_HINT.format(count=1) in key_line(state)
    assert RETURN_HINT in key_line(state)

    state.press("space")

    assert state.kept == frozenset()
    assert set(outcomes(state).values()) == {UndoOutcome.RESTORED}


def test_page_keys_move_a_page_and_stop_at_the_ends(moved):
    """Verify Page Down selects the first file below the screen, and both page keys stop at the ends."""
    state = UndoState([moved(f"f{n:02}.txt", f"g{n:02}.txt") for n in range(60)])
    shown = " ".join(list_pane(state))
    below = next(f"f{n:02}" for n in range(60) if f"f{n:02}" not in shown)

    state.press("pagedown")

    assert below in selected_line(state)
    press_all(state, *["pagedown"] * 5)
    assert "f59" in selected_line(state)
    press_all(state, *["pageup"] * 5)
    assert "f00" in selected_line(state)


def test_only_the_newest_run_is_shown(moved):
    """Verify files of older runs are not offered."""
    state = UndoState([moved("old.txt", "old2.txt", run_id="run-old"), moved("a.txt", "a2.txt")])

    assert list(outcomes(state)) == ["a.txt"]


def test_keeping_a_file_updates_the_blocked_group(chain):
    """Verify a file moves between the groups with the choice for the file that has its old name."""
    state = UndoState(chain)
    assert group_of(state, "a.txt") == WILL_GO_BACK_GROUP

    press_all(state, "down", "space")

    assert outcomes(state)["a.txt"] is UndoOutcome.ORIGINAL_NAME_TAKEN
    assert group_of(state, "a.txt") == CANNOT_GO_BACK_GROUP
    assert "c.txt" in selected_line(state)

    state.press("space")

    assert outcomes(state)["a.txt"] is UndoOutcome.RESTORED
    assert group_of(state, "a.txt") == WILL_GO_BACK_GROUP
    assert "c.txt" in selected_line(state)


def test_a_file_blocked_by_a_kept_file_points_at_it(chain):
    """Verify the advice is about the kept file, since moving a stranger would not help."""
    state = UndoState(chain)
    press_all(state, "down", "space", "down")

    assert "a.txt" in selected_line(state)
    stranger_advice = UNDO_ADVICE_MESSAGES[UndoOutcome.ORIGINAL_NAME_TAKEN]
    assert without_spaces(stranger_advice) not in without_spaces(details(state))


def test_a_kept_file_is_found_in_another_letter_case(moved):
    """Verify the advice is about the kept file, also when the disk ignores its letter case."""
    first = moved("a.txt", "b.txt")
    second = replace(
        moved("c.txt", "unused.txt", exists=False), destination=first.source.with_name("A.txt")
    )
    second.destination.write_text("c")
    if not first.source.exists():
        pytest.skip("the disk tells letter case apart")
    state = UndoState([first, second])

    press_all(state, "down", "space", "down")

    assert "a.txt" in selected_line(state)
    assert without_spaces(KEPT_FILE_HAS_NAME_MESSAGE) in without_spaces(details(state))


def test_selection_stays_on_the_file_in_a_filter(chain):
    """Verify Space twice acts on one file, also when the filter hides the others."""
    state = UndoState(chain)
    press_all(state, "/", "c", "enter", "space")

    assert state.kept == frozenset({chain[1]})
    assert "c.txt" in selected_line(state)

    state.press("space")

    assert state.kept == frozenset()


def test_filter_finds_the_original_and_the_current_name(moved):
    """Verify a person can look for either name of a file, and Esc shows every file again."""
    state = UndoState([moved("a.txt", "x.txt"), moved("b.txt", "y.txt")])

    press_all(state, "/", "y", "enter")

    assert "b.txt" in selected_line(state)
    assert not any("a.txt" in line for line in list_pane(state))
    assert state.press("escape") is None
    assert any("a.txt" in line for line in list_pane(state))
    assert state.press("escape") is None


@pytest.mark.parametrize(
    ("setup", "outcome"),
    [
        ("taken", UndoOutcome.ORIGINAL_NAME_TAKEN),
        ("missing-file", UndoOutcome.NOT_FOUND),
    ],
)
def test_space_does_nothing_on_a_file_that_cannot_go_back(moved, tmp_path, setup, outcome):
    """Verify a blocked file explains itself and takes no changes."""
    entry = moved("a.txt", "a2.txt")
    if setup == "taken":
        entry.source.write_text("newcomer")
    else:
        entry.destination.unlink()
    state = UndoState([entry])

    assert state.press("space") is None

    assert state.kept == frozenset()
    assert outcomes(state) == {"a.txt": outcome}
    assert group_of(state, "a.txt") == CANNOT_GO_BACK_GROUP
    assert KEEP_HINT not in key_line(state)
    assert RETURN_HINT not in key_line(state)
    assert LET_GO_HINT not in key_line(state)
    assert without_spaces(UNDO_ADVICE_MESSAGES[outcome]) in without_spaces(details(state))


def test_space_lets_go_of_a_file_that_waits_for_a_folder(moved):
    """Verify a person can take a file out of the undo journal, and take that back."""
    entry = moved("a.txt", "a2.txt")
    entry.destination.unlink()
    entry.destination.parent.rmdir()
    state = UndoState([entry])
    assert LET_GO_HINT in key_line(state)
    assert state.press("a") is None

    state.press("space")

    assert state.kept == frozenset({entry})
    assert outcomes(state) == {"a.txt": UndoOutcome.LET_GO}
    assert LET_GO_LABEL in selected_line(state)
    assert group_of(state, "a.txt") == CANNOT_GO_BACK_GROUP
    assert WAIT_HINT in key_line(state)
    assert REMOVE_HINT.format(count=1) in key_line(state)
    advice = without_spaces(UNDO_ADVICE_MESSAGES[UndoOutcome.LET_GO])
    assert advice in without_spaces(details(state))

    state.press("space")

    assert state.kept == frozenset()
    assert outcomes(state) == {"a.txt": UndoOutcome.FOLDER_MISSING}

    assert press_all(state, "space", "a") is ScreenOutcome.APPLY


@pytest.fixture
def returned_to_missing_folder(moved):
    """Return an older and a newer entry of one file, whose folder between the two is gone."""
    older = replace(moved("first.txt", "unused.txt", exists=False), run_id="older")
    middle = older.source.with_name("gone") / "middle.txt"
    older = replace(older, destination=middle)
    newer = replace(moved("b.txt", "last.txt", exists=False), source=middle)
    return older, newer


def test_details_of_a_waiting_file_name_the_folder(moved, returned_to_missing_folder):
    """Verify a person learns which folder is missing, and that the file is missing too."""
    _, newer = returned_to_missing_folder

    shown = without_spaces(details(UndoState(returned_to_missing_folder)))

    assert without_spaces(str(newer.source.parent)) in shown
    assert without_spaces(FILE_NOT_FOUND_MESSAGE) in shown
    assert without_spaces(UNDO_ADVICE_MESSAGES[UndoOutcome.FOLDER_MISSING]) in shown


def test_details_of_a_waiting_file_say_that_it_was_found(moved):
    """Verify a person learns that only the folder is missing."""
    entry = moved("a.txt", "a2.txt")
    backup = entry.source.with_name("gone") / "backup.txt"

    shown = without_spaces(details(UndoState([replace(entry, backup=backup)])))

    assert without_spaces(str(backup.parent)) in shown
    assert without_spaces(FILE_FOUND_MESSAGE) in shown


def test_details_say_what_letting_go_ends_for_an_older_run(returned_to_missing_folder):
    """Verify a person learns before applying that no older run can put the file back."""
    older, _ = returned_to_missing_folder
    state = UndoState(returned_to_missing_folder)
    assert without_spaces(str(older.source)) not in without_spaces(details(state))

    state.press("space")

    assert without_spaces(str(older.source)) in without_spaces(details(state))
    assert older.source.name in details_text(state, width=60, height=16)


@pytest.mark.parametrize(("width", "height"), [(60, 16), (109, 24), (110, 16)])
def test_long_missing_folder_never_hides_the_advice(moved, width, height):
    """Verify a person sees what undo waits for and what to do on the smallest screen."""
    entry = moved("a.txt", "a2.txt", exists=False)
    destination = entry.destination.parent.joinpath(*["word_" * 40] * 3, "a.txt")
    state = UndoState([replace(entry, destination=destination)])

    shown = without_spaces(details_text(state, width=width, height=height))

    assert without_spaces(UNDO_ADVICE_MESSAGES[UndoOutcome.FOLDER_MISSING]) in shown


def test_file_that_is_already_back_is_not_a_problem(moved):
    """Verify a file with its old name is listed apart, and applying still finishes its entry."""
    entry = moved("a.txt", "a2.txt")
    entry.destination.rename(entry.source)
    state = UndoState([entry])

    assert group_of(state, "a.txt") == ALREADY_BACK_GROUP
    assert without_spaces(str(entry.source)) in without_spaces(details(state))
    assert state.press("a") is ScreenOutcome.APPLY


def test_details_name_a_file_that_an_older_run_can_no_longer_put_back(moved):
    """Verify a person learns this before applying."""
    older = replace(moved("first.txt", "a.txt"), run_id="older")
    entry = replace(moved("b.txt", "a2.txt"), source=older.destination)
    older.destination.unlink()
    entry.destination.unlink()

    state = UndoState([older, entry])

    assert without_spaces(str(older.source)) in without_spaces(details(state))


def test_details_show_both_full_paths(moved):
    """Verify a person sees where the file is and where it returns to."""
    entry = moved("a.txt", "a2.txt")

    shown = without_spaces(details(UndoState([entry])))

    now, _, after = shown.partition(without_spaces(AFTER_LABEL))
    assert without_spaces(str(entry.destination)) in now
    assert without_spaces(str(entry.source)) in after


@pytest.mark.parametrize("key", ["a", "q", "interrupt", "enter", "escape"])
def test_keys_that_end_the_undo(moved, key):
    """Verify how each key leaves the screen, and that Enter and Esc never do."""
    expected = {
        "a": ScreenOutcome.APPLY,
        "q": ScreenOutcome.CLOSE,
        "enter": None,
        "escape": None,
        "interrupt": ScreenOutcome.INTERRUPT,
    }
    assert UndoState([moved("a.txt", "a2.txt")]).press(key) is expected[key]


def test_quitting_asks_before_it_drops_choices(moved):
    """Verify one key never loses which files a person kept."""
    state = UndoState([moved("a.txt", "a2.txt")])
    state.press("space")

    assert state.press("q") is None
    assert QUIT_QUESTION in details(state)
    assert press_all(state, "escape", "q", "y") is ScreenOutcome.CLOSE


def test_run_is_applied_when_every_file_is_kept(moved):
    """Verify a person can take a whole run out of the journal without moving a file."""
    state = UndoState([moved("a.txt", "a2.txt")])
    state.press("space")

    assert REMOVE_HINT.format(count=1) in key_line(state)
    assert state.press("a") is ScreenOutcome.APPLY


def test_nothing_is_applied_when_nothing_would_change(moved):
    """Verify the screen stays open when every file is blocked and stays in the journal."""
    entry = moved("a.txt", "a2.txt")
    entry.source.write_text("newcomer")
    state = UndoState([entry])

    assert state.press("a") is None
    assert NOTHING_TO_APPLY_MESSAGE in details(state)


@pytest.mark.parametrize("mode_keys", [[], ["space"], ["/", "a"]])
@pytest.mark.parametrize(("width", "height"), [(60, 16), (86, 24), (120, 40), (5, 3)])
def test_unsafe_and_long_names_draw_safely_at_every_size(moved, mode_keys, width, height):
    """Verify names with escape sequences or bytes that are not text can be shown."""
    unsafe = "a\x1b[2J[red]" + os.fsdecode(b"\xe9") + "word " * 40
    entry = moved("unused.txt", "unused.txt", exists=False)
    entry = JournalEntry(
        run_id="run",
        committed_at=NOW,
        source=entry.source.with_name(unsafe),
        destination=entry.destination,
        backup=None,
        command="\x1b[2J",
    )
    entry.destination.write_text("moved")
    state = UndoState([entry])
    press_all(state, *mode_keys)

    lines = draw(state, width=width, height=height)

    assert len(lines) <= height
    assert "\x1b" not in "".join(lines)
    assert "".join(lines).encode("utf-8")


@pytest.mark.parametrize("mode_keys", [[], ["/", "e", "n", "d"]], ids=["list", "filter"])
@pytest.mark.parametrize(("width", "height"), [(60, 16), (109, 24), (110, 16)])
def test_long_paths_never_hide_the_reason(moved, mode_keys, width, height):
    """Verify why a file cannot go back starts on the smallest screen, beside both paths."""
    entry = moved("word_" * 48 + "end.txt", "word_" * 48 + "end.txt")
    entry.source.write_text("newcomer")
    state = UndoState([entry])
    press_all(state, *mode_keys)

    shown = "\n".join(draw(state, width=width, height=height))

    assert AFTER_LABEL in shown
    first_words = " ".join(UNDO_ADVICE_MESSAGES[UndoOutcome.ORIGINAL_NAME_TAKEN].split()[:4])
    assert first_words in shown


@pytest.mark.parametrize(
    ("age", "count_and_unit"),
    [
        (timedelta(minutes=1), "1 minute"),
        (timedelta(minutes=59, seconds=59), "59 minute"),
        (timedelta(hours=2), "2 hour"),
        (timedelta(hours=24), "1 day"),
        (timedelta(days=30), "30 day"),
    ],
)
@pytest.mark.parametrize("command", ["process", None])
def test_title_names_the_command_and_its_age(age, count_and_unit, command):
    """Verify a person sees which run goes back, also for a run recorded without its command."""
    title = undo_title(command=command, ran_at=NOW - age, now=NOW)

    assert re.search(rf"\b{count_and_unit}", title)
    assert "None" not in title
    assert command is None or command in title


@pytest.mark.parametrize("age", [timedelta(seconds=-5), timedelta(seconds=59)])
def test_title_of_a_new_run_has_no_count(age):
    """Verify a run of the last minute, or one from a clock set back, is just recent."""
    assert UNDER_A_MINUTE_AGO in undo_title(command="sort", ran_at=NOW - age, now=NOW)


def test_title_names_the_day_of_an_old_run():
    """Verify an age too long to picture is a date."""
    ran_at = NOW - timedelta(days=31)

    assert f"{ran_at:%Y-%m-%d}" in undo_title(command="sort", ran_at=ran_at, now=NOW)


@pytest.mark.parametrize("key", ["down", "space"])
def test_key_press_repeats_no_work_for_each_file(moved, key):
    """Verify a large undo answers a key fast: more files never make each file cost more."""

    def calls_with(file_count: int) -> int:
        state = UndoState(
            [moved(f"a {number}.txt", f"a_{number}.txt") for number in range(file_count)]
        )
        draw(state)
        return count_calls(lambda: (state.press(key), draw(state)))

    assert calls_per_added_file(calls_with) < MAX_CALLS_PER_ADDED_FILE


def test_paths_are_checked_once(chain, mocker):
    """Verify keeping files repeats no disk access."""
    state = UndoState(chain)
    press_all(state, "down", "space", "space")
    checked = mocker.patch("neatfile.features.undoing.path_exists", autospec=True)

    press_all(state, "space", "space")

    checked.assert_not_called()
