"""Tests for choosing a project for each file on the review screen."""

import pytest

from neatfile.constants import Mode
from neatfile.models import LeftReason
from neatfile.review import ScreenOutcome
from neatfile.review.project_picker import NO_PROJECT_LABEL
from neatfile.review.review_labels import (
    ALREADY_CLEAN_LABEL,
    APPLY_HINT,
    CHOOSE_PROJECT_HINT,
    CLEAN_HINT,
    FILE_HINT,
    KEEP_NAME_HINT,
    NO_FOLDER_LABEL,
    RENAME_FILES_HINT,
)
from neatfile.views.text import UNICODE_SYMBOLS
from tests.conftest import HOME_SETTINGS
from tests.review.conftest import (
    choose_project,
    details,
    draw,
    key_line,
    list_pane,
    press_all,
    rename,
    selected_line,
)
from tests.review.key_press_work import MAX_CALLS_PER_ADDED_FILE, calls_per_added_file, count_calls

BUDGET = "budget report 2024-02-01.pdf"
OTHER_BUDGET = "budget summary 2024-03-01.pdf"
UNMATCHED = "zzz qqq.pdf"


def test_files_start_unassigned_and_enter_does_nothing(review):
    """Verify nothing can change until somebody chooses a project."""
    state = review(BUDGET, OTHER_BUDGET)

    assert [decision.left for decision in state.decisions] == [LeftReason.NO_PROJECT] * 2
    assert state.press("enter") is None


def test_choosing_a_project_renames_and_files_the_file(review, project_roots):
    """Verify a file gets the name and folder of its project, and stays selected."""
    state = review(BUDGET, OTHER_BUDGET)

    choose_project(state, "home")

    assert (
        state.files[0].destination == project_roots["home"].resolve() / "Budget/budget-report.pdf"
    )
    assert not state.files[1].changes
    assert "budget-report.pdf" in selected_line(state)
    assert state.plan.files[0] == state.files[0].plan
    assert state.press("enter") is ScreenOutcome.APPLY


def test_picker_starts_on_the_last_project_chosen(review):
    """Verify giving the next file the same project takes two keys."""
    state = review(BUDGET, OTHER_BUDGET)
    choose_project(state, "work")

    press_all(state, "down", "p", "enter")

    assert [file.plan.project.name for file in state.files] == ["work", "work"]


def test_picker_starts_on_the_files_own_project(review):
    """Verify opening the list and accepting it never changes a file's project."""
    state = review(BUDGET, OTHER_BUDGET)
    choose_project(state, "home")
    state.press("down")
    choose_project(state, "work")

    press_all(state, "up", "p", "enter")

    assert [file.plan.project.name for file in state.files] == ["home", "work"]


def test_clearing_the_project_leaves_the_file_untouched(review):
    """Verify a file can go back to having no project."""
    state = review(BUDGET)
    before = state.decisions
    choose_project(state, "home")

    choose_project(state, NO_PROJECT_LABEL)

    assert state.decisions == before
    assert state.press("enter") is None


def test_choosing_a_project_includes_a_skipped_file(review):
    """Verify a choice of project says that the file must move."""
    state = review(BUDGET)
    choose_project(state, "home")
    state.press("space")
    assert not state.files[0].changes

    choose_project(state, "home")

    assert state.files[0].changes


def test_picked_folder_is_dropped_when_the_project_changes(review, project_roots, inbox):
    """Verify a file never goes to a folder of the project it had before."""
    (project_roots["home"] / "Travel").mkdir()
    state = review(BUDGET)
    choose_project(state, "home")
    press_all(state, "f", *"travel", "enter")
    assert state.decisions[0].folder == project_roots["home"].resolve() / "Travel"

    choose_project(state, "work")
    assert state.decisions[0].folder == project_roots["work"].resolve() / "Budget"

    # The only other choice is to stay
    press_all(state, "right", "right", "right")
    assert state.decisions[0].folder == inbox


def test_name_accepted_unedited_follows_the_next_project(review):
    """Verify opening the name field and pressing Enter does not count as typing a name."""
    state = review(BUDGET)
    choose_project(state, "home")
    press_all(state, "e", "enter")

    choose_project(state, "work")

    assert state.decisions[0].name == "2024-02-01_budget_report.pdf"


def test_unusable_project_keeps_the_earlier_one_and_says_why(
    review, tmp_path, render_project_section
):
    """Verify choosing a broken project explains the problem and changes nothing."""
    state = review(
        BUDGET, sections=(render_project_section("old", path=tmp_path / "gone", settings={}),)
    )
    choose_project(state, "home")
    before = state.decisions

    choose_project(state, "old")

    shown = "".join(line.strip() for line in details(state).splitlines())
    assert "was not found" in shown
    state.press("escape")
    assert state.decisions == before


def test_files_keep_their_order_when_assigned(review):
    """Verify a choice never moves a file to another place in the list."""
    state = review("a budget.pdf", "b zzz.pdf", "c budget.pdf")
    state.press("down")
    state.press("down")

    choose_project(state, "home")

    press_all(state, "up", "up")
    assert "a budget.pdf" in selected_line(state)
    state.press("down")
    assert "b zzz.pdf" in selected_line(state)


def test_filtered_file_stays_selected_after_its_name_changes(review):
    """Verify the next key changes the same file, also when no name of it matches the filter now."""
    state = review(BUDGET, OTHER_BUDGET)
    choose_project(state, "home")
    # Only the name that the first file gets in this project has this text
    press_all(state, "/", *"budget-r", "enter")

    choose_project(state, "work")

    assert "2024-02-01_budget_report.pdf" in selected_line(state)
    choose_project(state, NO_PROJECT_LABEL)
    assert BUDGET in selected_line(state)


def test_same_destination_from_two_projects_gets_a_number(
    review, project_roots, render_project_section
):
    """Verify names are settled across the run, whatever project each file has."""
    twin = render_project_section("twin", path=project_roots["home"], settings=HOME_SETTINGS)
    state = review("budget report.pdf", "Budget-Report.pdf", sections=(twin,))
    choose_project(state, "home")
    state.press("down")

    choose_project(state, "twin")

    destinations = [file.destination for file in state.files]
    assert {path.parent for path in destinations} == {project_roots["home"].resolve() / "Budget"}
    assert len(set(destinations)) == 2


@pytest.mark.parametrize("width", [60, 80, 120, 160])
def test_row_names_the_project_at_every_width(review, width):
    """Verify a person always sees which files have a project, and which one."""
    state = review(BUDGET, OTHER_BUDGET, UNMATCHED)
    choose_project(state, "home")

    lines = [line for line in draw(state, width=width, height=40) if "○" in line or "●" in line]

    assert "home" in next(line for line in lines if "●" in line)
    assert all(NO_PROJECT_LABEL in line for line in lines if "○" in line)


def test_long_project_name_leaves_room_for_the_file(review, tmp_path, render_project_section):
    """Verify a very long project name never hides the file, and shows where there is room."""
    long_name = "p" * 80
    (tmp_path / "long").mkdir()
    state = review(
        "budget.pdf",
        sections=(render_project_section(long_name, path=tmp_path / "long", settings={}),),
    )

    choose_project(state, long_name)

    row = next(line for line in draw(state, width=60) if "○" in line)
    assert "budget.pdf" in row
    assert "ppp" in selected_line(state)


def test_tied_file_needs_attention(review, project_roots):
    """Verify a file that two folders match equally well is marked."""
    (project_roots["home"] / "Archive/Budget").mkdir(parents=True)
    state = review(BUDGET, OTHER_BUDGET)
    assert UNICODE_SYMBOLS.attention not in selected_line(state)

    choose_project(state, "home")

    assert state.files[0].plan.tied_count
    assert UNICODE_SYMBOLS.attention in selected_line(state)


def test_choosing_the_same_project_again_keeps_the_folder(review, project_roots):
    """Verify opening the list and accepting its first entry loses nothing a person chose."""
    (project_roots["home"] / "Travel").mkdir()
    state = review(BUDGET)
    choose_project(state, "home")
    press_all(state, "f", *"travel", "enter")
    before = state.decisions

    press_all(state, "p", "enter")
    assert state.decisions == before

    press_all(state, "space", "p", "enter")
    assert state.decisions == before


def test_problem_of_a_project_fits_on_the_smallest_screen(review, tmp_path, render_project_section):
    """Verify a person can read what to fix, with long paths and little room."""
    gone = tmp_path / "user_home" / "a folder with a long name" / "that is gone"
    state = review(BUDGET, sections=(render_project_section("old", path=gone, settings={}),))

    choose_project(state, "old")

    pane = "".join(line.strip("│ ") for line in draw(state, width=60, height=16))
    assert "Fix path" in pane


def test_clean_name_says_so(review):
    """Verify a person sees why the file they chose does not change."""
    state = review(UNMATCHED)

    state.press("c")

    assert NO_PROJECT_LABEL in selected_line(state)
    assert ALREADY_CLEAN_LABEL in selected_line(state)
    assert state.press("enter") is None


def test_accepting_the_suggested_name_cleans_the_file(review, inbox):
    """Verify the name field starts from the name shown in the list, ready to accept."""
    state = review(BUDGET)

    press_all(state, "e", "enter")

    assert state.files[0].destination == inbox / "budget report.pdf"


def test_untouched_file_shows_its_current_and_suggested_name(review):
    """Verify a person can compare both names without selecting or changing the file."""
    state = review(OTHER_BUDGET, BUDGET)

    row = next(line for line in list_pane(state) if BUDGET in line)

    assert "budget report.pdf" in row
    assert not any(file.changes for file in state.files)


def test_filter_finds_a_suggested_name(review):
    """Verify text that is only in the suggested name finds the file."""
    state = review(UNMATCHED, BUDGET)

    press_all(state, "/", *"report.pdf")

    assert BUDGET in selected_line(state)


def test_cleaned_files_with_one_name_get_a_number(review):
    """Verify two files cleaned to the same name both stay, and the numbered one is marked."""
    state = review(BUDGET, "budget report 2024-03-01.pdf")

    press_all(state, "c", "down", "c")

    assert len({file.destination for file in state.files}) == 2
    assert UNICODE_SYMBOLS.attention in selected_line(state)


def test_cleaned_file_backs_up_the_file_it_replaces(review, inbox):
    """Verify a name taken by a file on disk is marked, and that file is not lost."""
    (inbox / "budget report.pdf").touch()
    state = review(BUDGET)

    state.press("c")

    assert state.files[0].replaces_existing
    assert state.files[0].plan.keep_backup
    assert UNICODE_SYMBOLS.attention in selected_line(state)


def test_missing_date_format_blocks_only_files_without_a_project(review):
    """Verify a project with a date format still works when the global settings have none."""
    state = review(BUDGET, date="2025-01-02")
    before = state.decisions

    state.press("c")
    assert state.decisions == before
    assert any("--date" in line for line in draw(state))

    state.press("escape")
    choose_project(state, "work")
    assert state.files[0].destination.name == "2025-01-02_budget_report.pdf"


def test_filtered_file_stays_selected_after_cleaning(review):
    """Verify the same file stays selected when no name of it matches the filter any more."""
    state = review(BUDGET, OTHER_BUDGET)
    state.press("c")
    # Only the clean name has this text
    press_all(state, "/", *"report.pdf", "enter")

    state.press("c")

    assert BUDGET in selected_line(state)
    assert state.plan.files[0].needs_project


@pytest.mark.parametrize("width", [60, 80, 120])
def test_reason_a_file_stays_is_readable_beside_its_project(review, width):
    """Verify the reason is never cut, because the details show the project as well."""
    state = review(UNMATCHED)

    choose_project(state, "work")

    row = next(line for line in draw(state, width=width) if UNICODE_SYMBOLS.selected in line)
    assert NO_FOLDER_LABEL in row


def test_original_name_typed_in_a_project_does_not_stop_cleaning(review, inbox):
    """Verify keeping the name in a project does not make it count as clean without one."""
    state = review(BUDGET)
    choose_project(state, "home")
    rename(state, BUDGET)

    choose_project(state, NO_PROJECT_LABEL)
    assert "budget report.pdf" in selected_line(state)
    state.press("c")

    assert state.files[0].destination == inbox / "budget report.pdf"


def test_original_name_kept_in_another_project_is_not_called_clean(review):
    """Verify the list tells a name a person kept from a name that needs no cleaning."""
    state = review(BUDGET)
    choose_project(state, "home")
    rename(state, BUDGET)

    choose_project(state, "work")

    assert ALREADY_CLEAN_LABEL not in selected_line(state)


@pytest.mark.parametrize(
    ("mode", "name", "project_name", "names"),
    [
        pytest.param(Mode.PROCESS, BUDGET, None, ("budget report.pdf", BUDGET), id="untouched"),
        pytest.param(Mode.SORT, BUDGET, None, ("budget report.pdf", BUDGET), id="sort"),
        pytest.param(Mode.PROCESS, BUDGET, "home", (BUDGET, "budget-report.pdf"), id="filed"),
        pytest.param(Mode.PROCESS, UNMATCHED, "home", ("zzz-qqq.pdf", UNMATCHED), id="no-folder"),
        pytest.param(Mode.CLEAN, BUDGET, None, (BUDGET, "budget report.pdf"), id="clean"),
    ],
)
def test_c_cleans_the_name_or_stops_cleaning_it(review, mode, name, project_name, names):
    """Verify one key switches cleaning for every kind of file, and the same key takes it back."""
    state = review(name, mode=mode, project_name=project_name)
    before = state.decisions

    seen = []
    for _ in names:
        state.press("c")
        seen.append(state.decisions[0].name)

    assert tuple(seen) == names
    assert state.decisions == before


@pytest.mark.parametrize(("name", "project_name"), [(BUDGET, None), (UNMATCHED, "home")])
def test_space_only_skips_and_includes(review, name, project_name):
    """Verify Space never changes an untouched file, and gives a skipped one back as it was."""
    state = review(name, project_name=project_name)
    before = state.decisions
    state.press("space")
    assert state.decisions == before

    state.press("c")
    cleaned = state.decisions
    state.press("space")
    assert state.decisions[0].left is LeftReason.SKIPPED
    state.press("space")

    assert state.decisions == cleaned


@pytest.mark.parametrize("key", ["c", "e"])
def test_key_that_changes_a_skipped_file_includes_it(review, key):
    """Verify asking for a change says that the file must change."""
    state = review(BUDGET, project_name="home")

    press_all(state, "space", key, "enter")

    assert state.files[0].included


@pytest.mark.parametrize("key", ["f", "left", "right"])
def test_folder_keys_do_nothing_without_a_project(review, key):
    """Verify a file without a project has no folder to choose."""
    state = review(BUDGET, OTHER_BUDGET)
    before = state.decisions

    state.press(key)

    assert state.decisions == before
    # A key that opened a field would take these keys as text
    state.press("down")
    choose_project(state, "home")
    assert [file.changes for file in state.files] == [False, True]


@pytest.mark.parametrize(
    ("mode", "project_name", "name"),
    [
        (Mode.CLEAN, None, "budget-report.pdf"),
        (Mode.SORT, None, BUDGET),
        (Mode.SORT, "work", BUDGET),
        (Mode.PROCESS, "work", "budget-report.pdf"),
    ],
)
def test_project_can_be_chosen_in_every_command(review, project_roots, mode, project_name, name):
    """Verify one file goes to another project, and the other files keep what they had."""
    state = review(BUDGET, OTHER_BUDGET, mode=mode, project_name=project_name)
    before = state.decisions

    choose_project(state, "home")

    assert state.files[0].destination == project_roots["home"].resolve() / "Budget" / name
    assert state.decisions[1] == before[1]
    assert state.plan.sorts
    assert "home" in selected_line(state)


def test_choices_stay_when_the_project_changes(review):
    """Verify only the settings nobody chose follow the next project."""
    state = review(BUDGET, OTHER_BUDGET)
    choose_project(state, "home")
    state.press("c")
    state.press("down")
    choose_project(state, "home")

    choose_project(state, "work")
    state.press("up")
    choose_project(state, "work")

    names = [decision.name for decision in state.decisions]
    assert names == [BUDGET, "2024-03-01_budget_summary.pdf"]


def test_file_taken_out_of_its_project_keeps_only_what_was_chosen(review, inbox):
    """Verify a file without a project changes only when a person cleaned or named it."""
    state = review(BUDGET, OTHER_BUDGET, "budget third.pdf", project_name="home")
    choose_project(state, NO_PROJECT_LABEL)
    press_all(state, "down", "c", "c")
    choose_project(state, NO_PROJECT_LABEL)
    state.press("down")
    rename(state, "mine.pdf")
    choose_project(state, NO_PROJECT_LABEL)

    assert [file.changes for file in state.files] == [False, False, True]
    assert state.files[2].destination == inbox / "mine.pdf"


def test_typed_name_stays_when_the_project_changes(review):
    """Verify a name somebody typed is used wherever the file ends up."""
    state = review(BUDGET)
    rename(state, "mine.pdf")

    names = []
    for project in ("home", "work", NO_PROJECT_LABEL):
        choose_project(state, project)
        names.append(state.decisions[0].name)

    assert names == ["mine.pdf"] * 3


def test_c_replaces_a_typed_name_and_e_offers_it_again(review):
    """Verify a person can compare a typed name with the clean one and lose neither."""
    state = review(BUDGET)
    rename(state, "mine.pdf")

    state.press("c")
    assert state.decisions[0].name == "budget report.pdf"

    press_all(state, "e", "enter")
    assert state.decisions[0].name == "mine.pdf"


def test_picked_folder_stays_when_the_name_changes(review, project_roots):
    """Verify cleaning and renaming never send a file to another folder."""
    (project_roots["home"] / "Travel").mkdir()
    state = review(BUDGET, project_name="home")
    press_all(state, "f", *"travel", "enter", "c")
    rename(state, "mine.pdf")

    assert state.files[0].destination == project_roots["home"].resolve() / "Travel/mine.pdf"


def test_folder_for_an_unmatched_file_cleans_its_name(review, project_roots):
    """Verify filing a file that matched nothing gives it the name of any other filed file."""
    state = review(UNMATCHED, project_name="home")

    press_all(state, "f", *"budget", "enter")

    assert state.files[0].destination == project_roots["home"].resolve() / "Budget/zzz-qqq.pdf"


@pytest.mark.parametrize("key", ["c", "p"])
def test_deleted_file_keeps_its_state(review, inbox, key):
    """Verify a file that is gone is explained, and the other files can still change."""
    state = review("budget one!.pdf", "budget two!.pdf")
    before = state.decisions
    (inbox / "budget one!.pdf").unlink()
    change = (key,) if key == "c" else (key, *"home", "enter")

    press_all(state, *change)

    assert "No such file" in details(state)
    assert state.decisions == before
    press_all(state, *(("down",) if key == "c" else ("escape", "down")), *change)
    assert "No such file" not in details(state)
    assert [file.changes for file in state.files] == [False, True]


@pytest.mark.parametrize("keys", [("c",), ("e", "enter")])
def test_shown_name_is_the_one_a_file_gets(review, keys):
    """Verify a file without a folder gets the name it is offered, also with `--date-only`."""
    state = review("Zebra THING! 2024-02-01.pdf", project_name="work", date_only=True)
    assert state.files[0].decision.left is LeftReason.NO_FOLDER
    offered = "2024-02-01_zebra_thing.pdf"
    assert offered in selected_line(state)

    press_all(state, *keys)

    assert state.decisions[0].name == offered


def test_p_does_nothing_without_projects(review):
    """Verify a person without projects is not offered any."""
    state = review(BUDGET, mode=Mode.CLEAN, project_names=())

    assert CHOOSE_PROJECT_HINT not in key_line(state)
    state.press("p")

    # The list still has the keys
    assert state.press("q") is ScreenOutcome.CLOSE


def test_key_line_says_what_c_does(review):
    """Verify a person sees whether the key cleans the name or keeps it."""
    state = review(BUDGET)
    assert CLEAN_HINT in key_line(state)

    state.press("c")

    assert KEEP_NAME_HINT in key_line(state)


@pytest.mark.parametrize("keys", [("p", "enter"), ("c",)], ids=["project", "clean"])
def test_changing_a_file_does_not_repeat_work_per_file(review, keys):
    """Verify a choice stays fast in a large run."""

    def calls_with(file_count: int) -> int:
        state = review(*(f"budget {number}.pdf" for number in range(file_count)))
        choose_project(state, "home")
        press_all(state, "down", *keys[:-1])
        draw(state)
        return count_calls(lambda: (state.press(keys[-1]), draw(state)))

    assert calls_per_added_file(calls_with) < MAX_CALLS_PER_ADDED_FILE


def test_enter_hint_names_what_happens(review):
    """Verify a person is told that files are filed only when files go to a project."""
    state = review(BUDGET, OTHER_BUDGET)
    state.press("c")
    assert RENAME_FILES_HINT.format(count=1) in key_line(state)

    state.press("down")
    choose_project(state, "home")
    assert APPLY_HINT.format(count=2) in key_line(state)

    press_all(state, "up", "c")
    assert FILE_HINT.format(count=1) in key_line(state)
