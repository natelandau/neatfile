"""Tests for reviewing planned changes with keys."""

import os
from contextlib import suppress
from datetime import date
from pathlib import Path

import pytest

from neatfile.config import RunOptions, load_settings
from neatfile.constants import Mode, ProjectType
from neatfile.features import FilePlanner
from neatfile.models import (
    DateSource,
    FilePlan,
    FolderChoice,
    LeftReason,
    PlannedDate,
    Project,
    ResolvedFile,
    RunPlan,
)
from neatfile.review import (
    NO_CHANGE_GROUP,
    NO_FOLDER_GROUP,
    NOT_FOUND_GROUP,
    READY_GROUP,
    WORTH_A_LOOK_GROUP,
    ReviewState,
    ScreenOutcome,
)
from neatfile.review.closing_keys import (
    NOTHING_TO_APPLY_MESSAGE,
    PRESS_TO_APPLY_MESSAGE,
    PRESS_TO_QUIT_MESSAGE,
    QUIT_QUESTION,
)
from neatfile.review.file_details import PATH_NOT_FOUND_MESSAGE, UNUSABLE_NAME_MESSAGE
from neatfile.review.review_labels import (
    APPLY_HINT,
    CHOOSE_FOLDER_HINT,
    FILTER_KEYS,
    FILTER_LABEL,
    FIND_FOLDER_HINT,
    FIND_FOLDER_KEYS,
    RENAME_KEYS,
    SKIPPED_LABEL,
)
from neatfile.review.search_list import MAX_SHOWN_ENTRIES
from neatfile.views.results import LEFT_REASON_MESSAGES, NUMBERED_MESSAGE
from neatfile.views.text import UNICODE_SYMBOLS
from tests.review.conftest import (
    details,
    draw,
    erase_all,
    group_of,
    key_line,
    list_pane,
    press_all,
    selected_line,
    type_text,
)
from tests.review.key_press_work import MAX_CALLS_PER_ADDED_FILE, calls_per_added_file, count_calls

FOLDERS = [
    "Finance",
    "Finance/Budgets",
    "Finance/Invoices",
    "Finance/Invoices/2024",
    "Finance/Invoices/2024/March",
    "Archive",
    "Meetings",
]


@pytest.fixture
def project(tmp_path):
    """Return a project three folders deep with one ignored folder."""
    root = tmp_path / "filed"
    for folder in FOLDERS:
        (root / folder).mkdir(parents=True, exist_ok=True)
    (root / "Archive" / ".neatfileignore").touch()
    return Project(
        name="work", path=root, depth=3, project_type=ProjectType.FOLDER, strip_stopwords=True
    )


@pytest.fixture
def plan_file(inbox, project):
    """Return a function that plans one file, matched to folders named from the project root."""

    def _plan_file(source, name, *folders: str, tied=0, planned_date=None, sorts=True) -> FilePlan:
        return FilePlan(
            source=inbox / source,
            name=name,
            separator="_",
            date=planned_date,
            date_text=planned_date.text if planned_date else "",
            removed_words=(),
            folders=tuple(
                FolderChoice(
                    path=(project.path / folder).resolve(), score=0.9, matched_terms=("word",)
                )
                for folder in folders
            ),
            tied_count=tied,
            needs_folder=sorts and not folders,
            project=project if sorts else None,
        )

    return _plan_file


@pytest.fixture
def review(project, write_projects, render_project_section, open_catalog):
    """Return a function that opens a review of planned files."""
    write_projects(render_project_section("work", path=project.path, settings={}), names=())

    def _review(*files: FilePlan, not_found=(), sorts=True, cleans=True) -> ReviewState:
        for file in files:
            # Some systems cannot hold every name that a file can have elsewhere
            with suppress(OSError):
                file.source.touch()
        plan = RunPlan(
            files=files,
            not_found=tuple(not_found),
            ignored_count=0,
            sorts=sorts,
            cleans=cleans,
        )
        mode = Mode.CLEAN
        if sorts:
            mode = Mode.PROCESS if cleans else Mode.SORT
        planner = FilePlanner(
            catalog=open_catalog(mode=mode),
            settings=load_settings(),
            options=RunOptions(),
            mode=mode,
            plans=files,
        )
        return ReviewState(plan, planner=planner)

    return _review


def planned_date(source=DateSource.NAME, *, other_reading=None):
    """Return the date of February 1, 2024."""
    return PlannedDate(
        text="2024-02-01",
        value=date(2024, 2, 1),
        source=source,
        matched_text="2 1 24",
        other_reading=other_reading,
    )


def test_files_are_grouped_in_order(review, plan_file, inbox):
    """Verify files that need a decision come first, and unchanged files are only counted."""
    (inbox / "replaced.txt").touch()
    state = review(
        plan_file("none.jpg", "none.jpg"),
        plan_file("ready 1.txt", "ready_1.txt", "Meetings"),
        plan_file("tied 1.txt", "tied_1.txt", "Finance/Budgets", "Meetings", tied=2),
        plan_file(
            "dated.txt", "dated.txt", "Meetings", planned_date=planned_date(other_reading=date.max)
        ),
        plan_file("same 1.txt", "same.txt", "Meetings"),
        plan_file("same 2.txt", "same.txt", "Meetings"),
        not_found=[inbox / "gone.txt"],
    )

    drawn = "\n".join(list_pane(state))
    headings = [WORTH_A_LOOK_GROUP, READY_GROUP, NO_FOLDER_GROUP, NOT_FOUND_GROUP]
    places = [drawn.index(heading) for heading in headings]
    assert places == sorted(places)
    assert {
        name: group_of(state, name)
        for name in ["tied_1", "dated", "same_2", "ready_1", "same.txt", "none", "gone"]
    } == {
        "tied_1": WORTH_A_LOOK_GROUP,
        "dated": WORTH_A_LOOK_GROUP,
        "same_2": WORTH_A_LOOK_GROUP,
        "ready_1": READY_GROUP,
        "same.txt": READY_GROUP,
        "none": NO_FOLDER_GROUP,
        "gone": NOT_FOUND_GROUP,
    }
    assert "tied_1.txt" in selected_line(state)


def test_unmatched_file_is_listed_as_staying_whatever_else_is_uncertain(review, plan_file):
    """Verify a file without a folder is with the files that stay, also when its date is unclear."""
    state = review(
        plan_file("a b.txt", "a_b.txt", planned_date=planned_date(other_reading=date.max))
    )

    assert group_of(state, "a b.txt") == NO_FOLDER_GROUP


def test_unchanged_files_are_listed_last(review, plan_file):
    """Verify a person can reach a file that needs no change, after the files that do."""
    state = review(
        plan_file("clean.txt", "clean.txt", sorts=False),
        plan_file("a b.txt", "a_b.txt", sorts=False),
        sorts=False,
    )

    assert group_of(state, "clean.txt") == NO_CHANGE_GROUP
    assert "a_b.txt" in selected_line(state)


def test_file_leaves_its_group_when_it_starts_to_change(review, plan_file):
    """Verify a heading that says files stay is never above one that changes."""
    state = review(
        plan_file("a.txt", "a.txt", sorts=False),
        plan_file("b.txt", "b.txt", sorts=False),
        sorts=False,
    )
    press_all(state, "down", "e", "2", "enter")

    assert group_of(state, "b2.txt") == READY_GROUP
    assert group_of(state, "a.txt") == NO_CHANGE_GROUP
    assert "b2.txt" in selected_line(state)

    state.press("c")
    assert group_of(state, "b.txt") == NO_CHANGE_GROUP
    assert "b.txt" in selected_line(state)


def test_replaced_file_is_worth_a_look(review, plan_file, project):
    """Verify a change that takes the place of an existing file is in the first group."""
    (project.path / "Meetings" / "a.txt").touch()

    state = review(plan_file("a.txt", "a.txt", "Meetings"))

    assert group_of(state, "a.txt") == WORTH_A_LOOK_GROUP


def test_left_and_right_walk_the_folder_choices(review, plan_file, project, inbox):
    """Verify each press selects the next folder, ending with staying here, without wrapping."""
    state = review(plan_file("a b.txt", "a_b.txt", "Finance/Budgets", "Meetings"))

    visited = [state.files[0].destination.parent]
    for key in ["left", "right", "right", "right", "left"]:
        state.press(key)
        visited.append(state.files[0].destination.parent)

    budgets, meetings = project.path / "Finance/Budgets", project.path / "Meetings"
    assert visited == [budgets, budgets, meetings, inbox, inbox, meetings]


def test_last_choice_renames_without_moving(review, plan_file, inbox):
    """Verify staying here keeps the new name and the current folder."""
    state = review(plan_file("a b.txt", "a_b.txt", "Meetings"))

    state.press("right")

    assert state.files[0].destination == inbox / "a_b.txt"


def test_current_folder_among_the_matches_does_not_block_the_keys(review, plan_file, project):
    """Verify Left and Right pass a matched folder that is also the folder the file is in."""
    meetings = project.path / "Meetings"
    file = plan_file(str(meetings / "a b.txt"), "a_b.txt", "Finance", "Meetings", "Finance/Budgets")
    state = review(file)

    press_all(state, "right", "right", "right")
    assert state.decisions[0].folder == meetings
    state.press("left")
    assert state.decisions[0].folder == project.path / "Finance/Budgets"


@pytest.mark.parametrize("changes", [[], ["right"]], ids=["planned", "other-folder"])
def test_space_skips_and_includes_again(review, plan_file, changes):
    """Verify a skipped file stays put, and including it restores exactly what it had."""
    state = review(plan_file("a b.txt", "a_b.txt", "Finance", "Meetings"))
    press_all(state, *changes, "e", "x", "enter")
    before = state.decisions[0]

    state.press("space")
    assert state.decisions[0].left is LeftReason.SKIPPED
    assert not state.files[0].changes

    state.press("space")
    assert state.decisions[0] == before


@pytest.mark.parametrize(
    ("keys", "last_key", "folder"),
    [([], "right", "Meetings"), ([], "left", None), (["right", "right"], "right", None)],
    ids=["other-folder", "first-choice", "last-choice"],
)
def test_folder_key_includes_a_skipped_file_only_in_another_folder(
    review, plan_file, project, keys, last_key, folder
):
    """Verify a skipped file is included by choosing a folder, not by a key that has none left."""
    state = review(plan_file("a b.txt", "a_b.txt", "Finance", "Meetings"))
    press_all(state, *keys, "space")
    before = state.decisions

    state.press(last_key)

    if folder is None:
        assert state.decisions == before
    else:
        assert state.files[0].destination == project.path / folder / "a_b.txt"


def test_cleaning_an_unmatched_file_renames_it_in_place(review, plan_file, inbox):
    """Verify an unmatched file joins the ready files with its cleaned name, and goes back."""
    state = review(
        plan_file("a b.txt", "a_b.txt", "Meetings"),
        plan_file("c d.txt", "c_d.txt"),
        plan_file("e f.txt", "e_f.txt"),
    )

    press_all(state, "down", "down", "c")
    assert state.files[2].destination == inbox / "e_f.txt"
    assert group_of(state, "e_f.txt") == READY_GROUP
    assert "e_f.txt" in selected_line(state)

    state.press("c")
    assert state.decisions[2].left is LeftReason.NO_FOLDER
    assert group_of(state, "e f.txt") == NO_FOLDER_GROUP
    assert "e f.txt" in selected_line(state)


def test_rename_applies_portable_rules(review, plan_file, project):
    """Verify a typed name loses the characters some systems refuse, and keeps its folder."""
    state = review(plan_file("a b.txt", "a_b.txt", "Meetings"))

    state.press("e")
    erase_all(state)
    type_text(state, "a:b c.md")
    state.press("enter")

    assert state.files[0].destination == project.path / "Meetings" / "ab c.md"


def test_rename_starts_before_the_extension(review, plan_file):
    """Verify typing adds to the planned name and leaves the extension alone."""
    state = review(plan_file("a b.tar.gz", "a_b.tar.gz", "Meetings"))

    press_all(state, "e", "2", "enter")

    assert state.decisions[0].name == "a_b2.tar.gz"


@pytest.mark.parametrize("typed", ["", "...", "???"])
def test_unusable_rename_keeps_editing(review, plan_file, typed):
    """Verify a name nothing is left of is refused with a reason, and Esc restores the old one."""
    state = review(plan_file("a b.txt", "a_b.txt", "Meetings"))
    before = state.decisions[0]
    state.press("e")
    erase_all(state)
    type_text(state, typed)

    assert state.press("enter") is None
    assert UNUSABLE_NAME_MESSAGE in details(state)

    assert state.press("escape") is None
    assert UNUSABLE_NAME_MESSAGE not in details(state)
    assert state.decisions[0] == before


@pytest.mark.parametrize("starts_skipped", [True, False], ids=["skipped", "unmatched"])
def test_rename_includes_the_file_once_accepted(review, plan_file, starts_skipped):
    """Verify editing the name of a file that is left includes it, and canceling does not."""
    folders = ["Meetings"] if starts_skipped else []
    state = review(plan_file("a b.txt", "a_b.txt", *folders))
    if starts_skipped:
        state.press("space")

    press_all(state, "e", "2", "escape")
    assert not state.files[0].included

    press_all(state, "e", "2", "enter")
    assert state.files[0].changes
    assert state.files[0].destination.name == "a_b2.txt"


def test_edited_unmatched_file_can_be_skipped_and_restored(review, plan_file):
    """Verify Space keeps an edited name instead of returning the file to its first state."""
    state = review(plan_file("a b.txt", "a_b.txt"))
    press_all(state, "e", "2", "enter", "space")

    assert state.decisions[0].left is LeftReason.SKIPPED
    state.press("space")
    assert state.files[0].destination.name == "a_b2.txt"


def test_letters_in_rename_are_text_not_commands(review, plan_file):
    """Verify every letter with a meaning in the list can be typed in a name."""
    state = review(plan_file("a.txt", "a.txt", "Meetings"))

    state.press("e")
    type_text(state, "q/ fjke")
    assert state.press("enter") is None

    # A slash cannot be part of a name
    assert state.decisions[0].name == "aq fjke.txt"


def test_name_edited_to_the_current_one_stays_listed(review, plan_file):
    """Verify a file made unchanged by an edit is still there to change again."""
    state = review(plan_file("a.txt", "b.txt", sorts=False), sorts=False)

    press_all(state, "e", "backspace", "a", "enter")

    assert not state.files[0].changes
    assert "a.txt" in selected_line(state)
    assert state.press("a") is None


def test_find_folder_lists_only_matchable_folders(review, plan_file):
    """Verify ignored folders and folders below the project's depth cannot be found."""
    state = review(plan_file("a b.txt", "a_b.txt"))

    state.press("f")

    shown = details(state)
    assert "Meetings" in shown
    assert "Finance/Invoices/2024" in shown
    assert "Archive" not in shown
    assert "March" not in shown


def test_find_folder_matches_every_word_anywhere(review, plan_file, project):
    """Verify words match in any order and case, across the whole path in the project."""
    state = review(plan_file("a b.txt", "a_b.txt"))

    state.press("f")
    type_text(state, "24 FIN")
    state.press("enter")

    assert state.decisions[0].folder == (project.path / "Finance/Invoices/2024").resolve()


def test_found_folders_are_selected_with_the_arrows(review, plan_file, project):
    """Verify Up and Down choose among the folders shown, stopping at both ends."""
    state = review(plan_file("a b.txt", "a_b.txt"))
    state.press("f")
    type_text(state, "fin")

    press_all(state, "up", "down", "enter")

    # The folder named by the words comes before the folders inside it
    assert state.decisions[0].folder == (project.path / "Finance/Budgets").resolve()


@pytest.mark.parametrize(("width", "height"), [(60, 16), (86, 24), (120, 40)])
def test_selected_found_folder_is_always_visible(review, plan_file, project, width, height):
    """Verify no key selects a folder the screen has no room to show."""
    for number in range(20):
        (project.path / f"Extra {number:02}").mkdir()
    state = review(plan_file("a b.txt", "a_b.txt", "Meetings"))
    press_all(state, "f")
    draw(state, width=width, height=height)
    press_all(state, *["down"] * 20)

    lines = draw(state, width=width, height=height)
    state.press("enter")

    folder = state.decisions[0].folder.name
    assert any(UNICODE_SYMBOLS.selected in line and folder in line for line in lines)
    assert sum("Extra" in line for line in lines) <= MAX_SHOWN_ENTRIES


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        pytest.param(["down"] * 15, "Extra 15", id="arrow-past-the-first-page"),
        pytest.param(["pagedown"] * 5, "Extra 19", id="page-down-stops-at-the-last"),
        pytest.param(["pagedown", "pagedown", "pageup", "pageup"], "Extra 00", id="page-up"),
    ],
)
def test_find_folder_reaches_every_found_folder(review, plan_file, project, keys, expected):
    """Verify a folder past the first page of matches can be selected and chosen."""
    for number in range(20):
        (project.path / f"Extra {number:02}").mkdir()
    state = review(plan_file("a b.txt", "a_b.txt", "Meetings"))
    press_all(state, "f", *"extra")
    draw(state, width=86, height=24)

    for key in keys:
        state.press(key)
        lines = draw(state, width=86, height=24)
    state.press("enter")

    assert state.decisions[0].folder == (project.path / expected).resolve()
    assert any(UNICODE_SYMBOLS.selected in line and expected in line for line in lines)


def test_found_folders_fill_a_screen_that_grows(review, plan_file, project):
    """Verify a list scrolled on a small screen shows every folder that fits once the screen grows."""
    for number in range(20):
        (project.path / f"Extra {number:02}").mkdir()
    state = review(plan_file("a b.txt", "a_b.txt", "Meetings"))
    press_all(state, "f", *"extra")
    draw(state, width=60, height=16)
    press_all(state, *["down"] * 19)
    draw(state, width=60, height=16)

    lines = draw(state, width=120, height=40)

    assert sum("Extra" in line for line in lines) == MAX_SHOWN_ENTRIES
    assert any(UNICODE_SYMBOLS.selected in line and "Extra 19" in line for line in lines)


def test_folder_for_unmatched_file_uses_cleaned_name(review, plan_file, project):
    """Verify a folder picked for an unmatched file makes it ready with its cleaned name."""
    state = review(
        plan_file("a b.txt", "a_b.txt", "Meetings"),
        plan_file("c d.txt", "c_d.txt"),
        plan_file("e f.txt", "e_f.txt"),
    )

    press_all(state, "down", "down", "f")
    type_text(state, "budg")
    state.press("enter")

    assert state.files[2].destination == project.path / "Finance/Budgets/e_f.txt"
    assert group_of(state, "e_f.txt") == READY_GROUP
    assert "e_f.txt" in selected_line(state)


def test_picked_folder_joins_the_choices(review, plan_file, project, inbox):
    """Verify a picked folder comes after the matches, once, and before staying here."""
    state = review(plan_file("a b.txt", "a_b.txt", "Meetings"))
    for _ in range(2):
        state.press("f")
        type_text(state, "budg")
        state.press("enter")

    budgets = project.path / "Finance/Budgets"
    assert state.decisions[0].folder == budgets
    visited = []
    for key in ["right", "left", "left"]:
        state.press(key)
        visited.append(state.decisions[0].folder)
    assert visited == [inbox, budgets, project.path / "Meetings"]


def test_picked_folder_is_resolved(review, plan_file, project, tmp_path):
    """Verify a folder that is a link is stored by its real path, as matched folders are."""
    real = tmp_path / "elsewhere"
    real.mkdir()
    try:
        (project.path / "Linked").symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("the disk has no symbolic links")
    state = review(plan_file("a b.txt", "a_b.txt"))

    state.press("f")
    type_text(state, "linked")
    state.press("enter")

    assert state.decisions[0].folder == real.resolve()


@pytest.mark.parametrize("last_key", ["enter", "escape"])
def test_finding_no_folder_changes_nothing(review, plan_file, last_key):
    """Verify a search without results leaves the file as it was."""
    state = review(plan_file("a b.txt", "a_b.txt", "Meetings"))
    before = state.decisions

    state.press("f")
    type_text(state, "nowhere")

    assert state.press(last_key) is None
    assert state.decisions == before


def test_files_hidden_by_the_filter_are_applied(review, plan_file):
    """Verify the filter only hides files, and the key line counts all of them."""
    state = review(
        plan_file("a b.txt", "a_b.txt", "Meetings"), plan_file("c d.txt", "c_d.txt", "Meetings")
    )

    state.press("/")
    type_text(state, "c_")
    assert "a_b.txt" not in "\n".join(list_pane(state))
    assert state.press("enter") is None
    assert APPLY_HINT.format(count=2) in key_line(state)
    assert FILTER_LABEL.format(count=1, text="c_") in draw(state)[0]

    assert state.press("a") is ScreenOutcome.APPLY
    assert all(file.changes for file in state.files)


@pytest.mark.parametrize(
    "keys",
    [["c"], ["f", *"budg", "enter"], ["e", *["backspace"] * 9, "z", "enter"]],
    ids=["clean", "folder", "rename"],
)
def test_changed_file_stays_selected_under_a_filter(review, plan_file, keys):
    """Verify a file whose new name no longer matches the filter is the one the next key changes."""
    state = review(*(plan_file(f"my photo {n}.jpg", f"my_photo_{n}.jpg") for n in range(3)))
    before = state.decisions
    press_all(state, "/")
    type_text(state, "my photo")
    state.press("enter")

    press_all(state, *keys)
    assert state.files[0].included
    assert state.files[0].destination.name in selected_line(state)
    assert state.decisions[1:] == before[1:]

    state.press("space")
    assert not state.files[0].included
    assert state.decisions[1:] == before[1:]


def test_numbered_file_stays_selected_when_skipping_removes_its_number(review, plan_file):
    """Verify a file found by its number is still there after the number is gone."""
    state = review(
        plan_file("a b.txt", "a_b.txt", "Meetings"), plan_file("a&b.txt", "a_b.txt", "Meetings")
    )
    press_all(state, "/", "_", "2", "enter")
    before = state.decisions

    press_all(state, "space", "space")

    assert state.decisions == before
    assert "a_b_2.txt" in selected_line(state)


@pytest.mark.parametrize("text", ["a b", "a_b"], ids=["current-name", "new-name"])
@pytest.mark.parametrize("is_skipped", [False, True], ids=["included", "skipped"])
def test_filter_finds_a_file_by_either_name(review, plan_file, text, is_skipped):
    """Verify a person can type the name a file has or the name it gets."""
    state = review(
        plan_file("a b.txt", "a_b.txt", "Meetings"), plan_file("c d.txt", "c_d.txt", "Meetings")
    )
    if is_skipped:
        state.press("space")

    state.press("/")
    type_text(state, text)

    assert "c_d.txt" not in "\n".join(list_pane(state))
    assert "a b.txt" in selected_line(state)


@pytest.mark.parametrize("sorts", [True, False], ids=["process", "clean"])
@pytest.mark.parametrize(("width", "height"), [(60, 16), (86, 24), (120, 40)])
def test_list_shows_the_current_and_the_new_name(review, plan_file, sorts, width, height):
    """Verify a person can compare both names of every file at every width."""
    folders = ["Meetings"] if sorts else []
    state = review(plan_file("A b.txt", "c_d.txt", *folders, sorts=sorts), sorts=sorts)

    row = next(
        line
        for line in draw(state, width=width, height=height)
        if f"{UNICODE_SYMBOLS.selected} {UNICODE_SYMBOLS.included}" in line
    )

    assert "A b.txt" in row
    assert "c_d.txt" in row


@pytest.mark.parametrize("sorts", [True, False], ids=["process", "clean"])
@pytest.mark.parametrize(("width", "height"), [(60, 16), (86, 24), (120, 40)])
def test_skipped_file_is_listed_as_it_stays(review, plan_file, sorts, width, height):
    """Verify a skipped file shows its current name and says so in words at every width."""
    folders = ["Meetings"] if sorts else []
    long_name = "word " * 40
    state = review(
        plan_file(f"{long_name}.txt", f"{long_name}.txt".replace(" ", "_"), *folders, sorts=sorts),
        sorts=sorts,
    )

    state.press("space")

    row = next(
        line
        for line in draw(state, width=width, height=height)
        if f"{UNICODE_SYMBOLS.selected} {UNICODE_SYMBOLS.excluded}" in line
    )
    assert "word w" in row
    assert SKIPPED_LABEL in row


def test_escape_clears_the_filter(review, plan_file):
    """Verify Esc shows every file again, and never closes the screen."""
    state = review(
        plan_file("a b.txt", "a_b.txt", "Meetings"), plan_file("c d.txt", "c_d.txt", "Meetings")
    )
    press_all(state, "/", "c", "enter")

    assert state.press("escape") is None
    assert "a_b.txt" in "\n".join(list_pane(state))
    assert state.press("escape") is None


def test_escape_while_typing_a_filter_clears_it(review, plan_file):
    """Verify Esc returns to the full list from the filter field."""
    state = review(plan_file("a b.txt", "a_b.txt", "Meetings"))

    assert press_all(state, "/", "z", "escape") is None

    assert "a_b.txt" in selected_line(state)


def test_filter_ignores_the_mark_beside_an_uncertain_date(review, plan_file):
    """Verify a name is found by its real text when its date is shown as uncertain."""
    file = plan_file(
        "a.txt", "a_2024-02-01.txt", "Meetings", planned_date=planned_date(DateSource.CREATED)
    )
    state = review(file)
    assert "a_~2024-02-01.txt" in selected_line(state)

    state.press("/")
    type_text(state, "a_2024")

    assert "2024-02-01" in selected_line(state)


def test_clash_is_checked_again_after_a_change(review, plan_file):
    """Verify skipping one of two files with one name frees the plain name for the other."""
    state = review(
        plan_file("a b.txt", "a_b.txt", "Meetings"), plan_file("a&b.txt", "a_b.txt", "Meetings")
    )
    assert state.files[1].destination.name == "a_b_2.txt"
    group = group_of(state, "a_b_2.txt")

    press_all(state, "down", "space")

    assert state.files[1].destination.name == "a_b.txt"
    assert "a_b.txt" in "\n".join(list_pane(state))
    assert group == WORTH_A_LOOK_GROUP
    assert WORTH_A_LOOK_GROUP in "\n".join(list_pane(state))


def test_new_clash_marks_the_row_in_its_group(review, plan_file):
    """Verify a clash made by an edit is marked on the row, which stays where it is."""
    state = review(plan_file("a.txt", "a.txt", "Meetings"), plan_file("b.txt", "b.txt", "Meetings"))
    press_all(state, "down", "e", "backspace", "a", "enter")

    assert state.files[1].destination.name == "a_2.txt"
    assert group_of(state, "a_2.txt") == READY_GROUP
    assert UNICODE_SYMBOLS.attention in selected_line(state)
    assert NUMBERED_MESSAGE.format(name="a.txt") in details(state)


def test_file_that_another_one_changes_joins_the_ready_files(review, plan_file):
    """Verify a file never changes unseen, also when another file's change causes it."""
    # Given: A file that keeps its number while another file wants the plain name
    state = review(
        plan_file("a b.txt", "a_b.txt", sorts=False),
        plan_file("a_b_2.txt", "a_b.txt", sorts=False),
        sorts=False,
    )
    assert group_of(state, "a_b_2.txt") == NO_CHANGE_GROUP

    # When: The other file gives up the name
    state.press("space")

    # Then: The second file takes it, and shows with the files that change
    assert state.files[1].changes
    assert group_of(state, "a_b_2.txt") == READY_GROUP


@pytest.mark.parametrize("key", ["space", "left", "right", "e", "f"])
def test_missing_path_cannot_be_changed(review, plan_file, inbox, key):
    """Verify a path that was not found explains itself and takes no changes."""
    state = review(plan_file("a b.txt", "a_b.txt", "Meetings"), not_found=[inbox / "gone.txt"])
    state.press("down")
    before = state.decisions

    assert state.press(key) is None

    assert state.decisions == before
    assert PATH_NOT_FOUND_MESSAGE in details(state)
    assert state.press("q") is ScreenOutcome.CLOSE


def test_clean_offers_no_folder_keys(review, plan_file):
    """Verify folder keys do nothing in a run that does not sort, and are not offered."""
    state = review(plan_file("a b.txt", "a_b.txt", sorts=False), sorts=False)
    before = state.decisions

    press_all(state, "f", "left", "right")

    assert state.decisions == before
    assert FIND_FOLDER_HINT not in key_line(state)
    assert CHOOSE_FOLDER_HINT not in key_line(state)
    assert state.press("q") is ScreenOutcome.CLOSE


def test_folder_keys_are_offered_only_with_choices(review, plan_file):
    """Verify an unmatched file offers a folder search but no choices to walk."""
    state = review(plan_file("a b.txt", "a_b.txt"))

    before = state.decisions
    press_all(state, "left", "right")

    assert state.decisions == before
    assert CHOOSE_FOLDER_HINT not in key_line(state)
    assert FIND_FOLDER_HINT in key_line(state)


def test_nothing_is_applied_when_no_file_is_included(review, plan_file):
    """Verify the screen stays open when there is nothing to apply."""
    state = review(plan_file("a b.txt", "a_b.txt", "Meetings"))

    state.press("space")

    assert state.press("a") is None
    assert NOTHING_TO_APPLY_MESSAGE in details(state)


@pytest.mark.parametrize(
    ("mode_key", "keys"),
    [("e", RENAME_KEYS), ("f", FIND_FOLDER_KEYS), ("/", FILTER_KEYS), ("", "")],
    ids=["rename", "find", "filter", "list"],
)
def test_interrupt_works_in_every_mode(review, plan_file, mode_key, keys):
    """Verify Ctrl-C always closes, and the key line follows the field being typed in."""
    state = review(plan_file("a b.txt", "a_b.txt", "Meetings"))
    if mode_key:
        assert press_all(state, mode_key, "q") is None
        assert keys in key_line(state)

    assert state.press("interrupt") is ScreenOutcome.INTERRUPT


@pytest.mark.parametrize(
    ("keys", "takes_text"),
    [
        ((), False),
        (("e",), True),
        (("f",), True),
        (("/",), True),
        (("p",), True),
        (("d",), True),
        (("o",), False),
        (("o", "down", "down", "right"), True),
        (("e", "escape"), False),
    ],
)
def test_pasted_text_is_wanted_only_in_a_field(review, plan_file, keys, takes_text):
    """Verify the screen says when text goes to a field, and not to the keys of a list."""
    state = review(plan_file("a b.txt", "a_b.txt", "Meetings"))

    press_all(state, *keys)

    assert state.takes_text is takes_text


def test_page_keys_move_a_page_and_stop_at_the_ends(review, plan_file):
    """Verify Page Down shows the files below the screen in turn, and both page keys stop at the ends."""
    state = review(*(plan_file(f"f{n:02}.txt", f"f{n:02}.txt", "Meetings") for n in range(100)))
    shown = " ".join(list_pane(state))
    below = next(f"f{n:02}" for n in range(100) if f"f{n:02}" not in shown)

    state.press("pagedown")

    assert below in selected_line(state)
    seen = shown
    for _ in range(5):
        seen += " " + " ".join(list_pane(state))
        state.press("pagedown")
    assert all(f"f{n:02}" in seen for n in range(100))
    assert "f99" in selected_line(state)
    press_all(state, *["pageup"] * 5)
    assert "f00" in selected_line(state)


def test_quitting_asks_before_it_drops_changes(review, plan_file):
    """Verify one key never loses what a person did, and any key but `y` goes back to it."""
    state = review(plan_file("a b.txt", "a_b.txt", "Meetings"))
    press_all(state, "e", "2", "enter")
    changed = state.decisions

    assert state.press("q") is None
    assert QUIT_QUESTION in details(state)
    assert state.press("escape") is None
    assert QUIT_QUESTION not in details(state)
    assert state.decisions == changed

    assert press_all(state, "q", "y") is ScreenOutcome.CLOSE


@pytest.mark.parametrize("key", ["enter", "a", "q", "space"])
def test_only_y_answers_the_question(review, plan_file, key):
    """Verify a key that acts in the list only closes the question."""
    state = review(plan_file("a b.txt", "a_b.txt", "Meetings"))
    press_all(state, "e", "2", "enter")
    changed = state.decisions

    assert press_all(state, "q", key) is None

    assert state.decisions == changed


def test_quitting_does_not_ask_after_a_change_is_taken_back(review, plan_file):
    """Verify the question comes only when there is something to lose."""
    state = review(plan_file("a b.txt", "a_b.txt", "Meetings"))

    press_all(state, "space", "space")

    assert state.press("q") is ScreenOutcome.CLOSE


@pytest.mark.parametrize("key", ["enter", "escape"])
def test_panel_keys_never_end_the_review(review, plan_file, key):
    """Verify Enter and Esc in the list change nothing, and say which key does."""
    state = review(plan_file("a b.txt", "a_b.txt", "Meetings"))
    before = state.decisions

    assert state.press(key) is None

    message = PRESS_TO_APPLY_MESSAGE if key == "enter" else PRESS_TO_QUIT_MESSAGE
    assert message in details(state)
    assert state.decisions == before
    state.press("down")
    assert message not in details(state)


def test_q_closes_and_j_and_k_select(review, plan_file):
    """Verify the letter keys of the list."""
    state = review(
        plan_file("a b.txt", "a_b.txt", "Meetings"), plan_file("c d.txt", "c_d.txt", "Meetings")
    )

    state.press("j")
    assert "c_d.txt" in selected_line(state)
    state.press("k")
    assert "a_b.txt" in selected_line(state)
    assert state.press("q") is ScreenOutcome.CLOSE


@pytest.mark.parametrize("mode_keys", [[], ["e"], ["f"], ["/", "a"]])
@pytest.mark.parametrize(("width", "height"), [(60, 16), (86, 24), (120, 40), (5, 3)])
def test_unsafe_names_draw_safely_at_every_size(
    review, plan_file, project, inbox, mode_keys, width, height
):
    """Verify names with escape sequences or bytes that are not text can be shown and edited."""
    unsafe = "a\x1b[2J[red]" + os.fsdecode(b"\xe9") + "🇺🇸" * 30
    (project.path / "Bad\x1b[2J").mkdir()
    file = plan_file(f"{unsafe} 1.txt", f"{unsafe}.txt", "Bad\x1b[2J")
    state = review(file, not_found=[inbox / unsafe])
    press_all(state, *mode_keys)

    lines = draw(state, width=width, height=height)

    assert len(lines) <= height
    assert "\x1b" not in "".join(lines)
    assert "".join(lines).encode("utf-8")


def test_many_folders_keep_the_choice_and_the_reason_visible(review, plan_file, project):
    """Verify a long list of matches never hides which folder is chosen or why to look closer."""
    names = [f"Match {number:02}" for number in range(40)]
    for name in names:
        (project.path / name).mkdir()
    state = review(plan_file("a b.txt", "a_b.txt", *names, tied=3))
    press_all(state, *["right"] * 25)

    drawn = "\n".join(draw(state, width=86, height=24))

    assert f"{UNICODE_SYMBOLS.selected} Match 25" in drawn
    assert LEFT_REASON_MESSAGES[LeftReason.FOLDERS_TIED].format(count=3) in drawn


@pytest.mark.parametrize(
    "mode_keys",
    [[], ["e"], ["/", "w"], ["e", *["delete"] * 4, *["backspace"] * 243, "enter"]],
    ids=["list", "rename", "filter", "unusable-name"],
)
@pytest.mark.parametrize("folder", ["Finance/Budgets", "Meetings/" + "long " * 45 + "folder"])
@pytest.mark.parametrize("folder_count", [1, 20])
@pytest.mark.parametrize(("width", "height"), [(60, 16), (72, 18), (109, 24), (110, 16)])
def test_long_names_never_hide_the_folder_or_the_reason(
    review, plan_file, project, mode_keys, folder, folder_count, width, height
):
    """Verify the destination and a reason stay visible beside a name near the length limit."""
    # Given: A file with a long name whose folders tie and whose new name is taken
    new_name = "word_" * 48 + "end.pdf"
    (project.path / folder).mkdir(parents=True, exist_ok=True)
    (project.path / folder / new_name).touch()
    state = review(
        plan_file(
            new_name.replace("_", " "),
            new_name,
            folder,
            *(f"Other {number}" for number in range(folder_count)),
            tied=2,
            planned_date=planned_date(other_reading=date.max),
        )
    )
    press_all(state, *mode_keys)

    # When: Drawing the details on a small screen
    shown = details(state, width=width, height=height)

    # Then: The current and new names, the folder, and the reason all show
    assert len(new_name) == 247
    assert "word word" in shown
    assert "word_word" in shown
    assert f"{UNICODE_SYMBOLS.selected} {folder[:7]}" in shown
    assert LEFT_REASON_MESSAGES[LeftReason.FOLDERS_TIED].format(count=2) in shown


def test_only_reason_with_a_long_name_stays_visible(review, plan_file):
    """Verify a reason that names a long file is shortened, not dropped, on the smallest screen."""
    new_name = "word_" * 48 + "end.pdf"
    state = review(
        plan_file("a.pdf", new_name, "Meetings"), plan_file("b.pdf", new_name, "Meetings")
    )

    shown = "\n".join(draw(state, width=60, height=16))

    start, end = NUMBERED_MESSAGE.split("{name}")
    assert state.files[0].numbered_from is None
    assert "b.pdf" in shown
    assert start in shown
    assert end in shown


def test_full_names_show_when_they_fit(review, plan_file):
    """Verify names are wrapped instead of shortened on a screen with room for them."""
    new_name = "word_" * 48 + "end.pdf"
    names = [f"Match {number:02}" for number in range(40)]
    state = review(plan_file("a.pdf", new_name, *names))

    pane = "".join(line.strip() for line in details(state).splitlines())

    assert new_name in pane.replace("After", "")


@pytest.mark.parametrize("wants_one_name", [False, True], ids=["different-names", "one-name"])
@pytest.mark.parametrize("filter_text", ["", "a"])
@pytest.mark.parametrize("key", ["down", "space", "right"])
def test_key_press_repeats_no_work_for_each_file(
    review, plan_file, wants_one_name, filter_text, key
):
    """Verify a large run answers a key fast: more files never make each file cost more."""

    def calls_with(file_count: int) -> int:
        state = review(
            *(
                plan_file(
                    f"a file {number}.txt",
                    "2024-02-01_a.txt" if wants_one_name else f"2024-02-01_a_{number}.txt",
                    "Finance",
                    "Meetings",
                    planned_date=planned_date(),
                )
                for number in range(file_count)
            )
        )
        if filter_text:
            press_all(state, "/", *filter_text, "enter")
        draw(state)
        return count_calls(lambda: (state.press(key), draw(state)))

    assert calls_per_added_file(calls_with) < MAX_CALLS_PER_ADDED_FILE


@pytest.mark.parametrize(("key", "resolved_count"), [("down", 0), ("space", 1), ("right", 1)])
def test_key_press_resolves_only_the_changed_file(review, plan_file, mocker, key, resolved_count):
    """Verify files that a key does not affect keep their results."""
    state = review(
        *(
            plan_file(f"a {number}.txt", f"a_{number}.txt", "Finance", "Meetings")
            for number in range(9)
        )
    )
    resolved = mocker.patch(
        "neatfile.features.resolving.ResolvedFile", autospec=True, side_effect=ResolvedFile
    )

    state.press(key)

    assert resolved.call_count == resolved_count


def test_paths_are_checked_once(review, plan_file, mocker, project):
    """Verify moving through the list and changing files repeats no disk access."""
    checked = mocker.patch(
        "neatfile.review.review_state.path_exists", autospec=True, return_value=False
    )
    state = review(plan_file("a b.txt", "a_b.txt", "Finance", "Meetings"))

    press_all(state, "right", "left", "right", "space", "space")

    paths = [call.args[0] for call in checked.call_args_list]
    assert sorted(paths) == [
        Path(project.path / "Finance/a_b.txt"),
        Path(project.path / "Meetings/a_b.txt"),
    ]
