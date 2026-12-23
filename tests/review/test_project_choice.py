"""Tests for choosing a project for each file on the review screen."""

import pytest

from neatfile.config import RunOptions, load_settings
from neatfile.constants import Mode
from neatfile.features import build_unassigned_plan
from neatfile.models import LeftReason
from neatfile.review import ReviewState, ScreenOutcome
from neatfile.review.project_picker import CLEAN_ONLY_LABEL, NO_PROJECT_LABEL
from neatfile.review.review_labels import (
    ALREADY_CLEAN_LABEL,
    APPLY_HINT,
    CHOOSE_PROJECT_HINT,
    CLEAN_ONLY_HINT,
    FILE_HINT,
    NO_FOLDER_LABEL,
)
from neatfile.views.text import UNICODE_SYMBOLS
from tests.conftest import HOME_SETTINGS
from tests.review.conftest import (
    details,
    draw,
    erase_all,
    key_line,
    list_pane,
    press_all,
    selected_line,
    type_text,
)
from tests.review.key_press_work import MAX_CALLS_PER_ADDED_FILE, calls_per_added_file, count_calls

BUDGET = "budget report 2024-02-01.pdf"
OTHER_BUDGET = "budget summary 2024-03-01.pdf"
UNMATCHED = "zzz qqq.pdf"


@pytest.fixture
def review(inbox, write_projects, open_catalog):
    """Return a function that opens a review of files without a project."""

    def _review(
        *names: str,
        sections: tuple[str, ...] = (),
        has_catalog: bool = True,
        mode: Mode = Mode.PROCESS,
        date: str | None = None,
    ) -> ReviewState:
        for name in names:
            (inbox / name).touch()
        write_projects(*sections)
        options = RunOptions(files=tuple(inbox / name for name in names), date=date)
        plan = build_unassigned_plan(
            config=load_settings().config, options=options, cleans=mode.cleans
        )
        catalog = open_catalog(options=options, mode=mode) if has_catalog else None
        return ReviewState(plan, catalog=catalog)

    return _review


def choose(state, name):
    """Give the selected file a project."""
    state.press("p")
    type_text(state, name)
    state.press("enter")


def rename(state, name):
    """Type a new name for the selected file."""
    state.press("e")
    erase_all(state)
    type_text(state, name)
    state.press("enter")


def test_files_start_unassigned_and_enter_does_nothing(review):
    """Verify nothing can change until somebody chooses a project."""
    state = review(BUDGET, OTHER_BUDGET)

    assert [decision.left for decision in state.decisions] == [LeftReason.NO_PROJECT] * 2
    assert state.press("enter") is None


def test_choosing_a_project_renames_and_files_the_file(review, project_roots):
    """Verify a file gets the name and folder of its project, and stays selected."""
    state = review(BUDGET, OTHER_BUDGET)

    choose(state, "home")

    assert (
        state.files[0].destination == project_roots["home"].resolve() / "Budget/budget-report.pdf"
    )
    assert not state.files[1].changes
    assert "budget-report.pdf" in selected_line(state)
    assert state.plan.files[0] == state.files[0].plan
    assert state.press("enter") is ScreenOutcome.APPLY


@pytest.mark.parametrize(
    ("mode", "key"),
    [
        *((Mode.PROCESS, key) for key in ("f", "left", "right")),
        *((Mode.SORT, key) for key in ("space", "e", "f", "left", "right")),
    ],
)
def test_file_keys_do_nothing_without_a_project(review, mode, key):
    """Verify no key that needs a project, or a run that cleans, changes a file without one."""
    state = review(BUDGET, OTHER_BUDGET, mode=mode)
    before = state.decisions

    state.press(key)

    assert state.decisions == before
    # A key that opened a field would take these keys as text
    state.press("down")
    choose(state, "home")
    assert [file.changes for file in state.files] == [False, True]


def test_picker_starts_on_the_last_project_chosen(review):
    """Verify giving the next file the same project takes two keys."""
    state = review(BUDGET, OTHER_BUDGET)
    choose(state, "work")

    press_all(state, "down", "p", "enter")

    assert [file.plan.project.name for file in state.files] == ["work", "work"]


def test_picker_starts_on_the_files_own_project(review):
    """Verify opening the list and accepting it never changes a file's project."""
    state = review(BUDGET, OTHER_BUDGET)
    choose(state, "home")
    state.press("down")
    choose(state, "work")

    press_all(state, "up", "p", "enter")

    assert [file.plan.project.name for file in state.files] == ["home", "work"]


def test_clearing_the_project_leaves_the_file_untouched(review):
    """Verify a file can go back to having no project."""
    state = review(BUDGET)
    before = state.decisions
    choose(state, "home")

    choose(state, NO_PROJECT_LABEL)

    assert state.decisions == before
    assert state.press("enter") is None


def test_choosing_a_project_includes_a_skipped_file(review):
    """Verify a choice of project says that the file must move."""
    state = review(BUDGET)
    choose(state, "home")
    state.press("space")
    assert not state.files[0].changes

    choose(state, "home")

    assert state.files[0].changes


def test_picked_folder_is_dropped_when_the_project_changes(review, project_roots, inbox):
    """Verify a file never goes to a folder of the project it had before."""
    (project_roots["home"] / "Travel").mkdir()
    state = review(BUDGET)
    choose(state, "home")
    press_all(state, "f", *"travel", "enter")
    assert state.decisions[0].folder == project_roots["home"].resolve() / "Travel"

    choose(state, "work")
    assert state.decisions[0].folder == project_roots["work"].resolve() / "Budget"

    # The only other choice is to stay
    press_all(state, "right", "right", "right")
    assert state.decisions[0].folder == inbox


@pytest.mark.parametrize("last_choice", ["work", CLEAN_ONLY_LABEL])
def test_typed_name_survives_project_changes(review, last_choice):
    """Verify a name somebody typed is used wherever the file ends up."""
    state = review(BUDGET)
    choose(state, "home")
    rename(state, "mine.pdf")

    choose(state, NO_PROJECT_LABEL)
    assert state.decisions[0].name == BUDGET
    choose(state, last_choice)

    assert state.decisions[0].name == "mine.pdf"


def test_name_accepted_unedited_follows_the_next_project(review):
    """Verify opening the name field and pressing Enter does not count as typing a name."""
    state = review(BUDGET)
    choose(state, "home")
    press_all(state, "e", "enter")

    choose(state, "work")

    assert state.decisions[0].name == "2024-02-01_budget_report.pdf"


def test_typed_name_waits_when_no_folder_matches(review, inbox, tmp_path, render_project_section):
    """Verify a project choice alone never renames a file that has no folder."""
    (tmp_path / "empty").mkdir()
    state = review(
        BUDGET, sections=(render_project_section("empty", path=tmp_path / "empty", settings={}),)
    )
    choose(state, "home")
    rename(state, "mine.pdf")

    choose(state, "empty")
    assert state.decisions[0].left is LeftReason.NO_FOLDER
    assert not state.files[0].changes

    state.press("space")
    assert state.files[0].destination == inbox / "mine.pdf"


def test_unusable_project_keeps_the_earlier_one_and_says_why(
    review, tmp_path, render_project_section
):
    """Verify choosing a broken project explains the problem and changes nothing."""
    state = review(
        BUDGET, sections=(render_project_section("old", path=tmp_path / "gone", settings={}),)
    )
    choose(state, "home")
    before = state.decisions

    choose(state, "old")

    shown = "".join(line.strip() for line in details(state).splitlines())
    assert "was not found" in shown
    state.press("escape")
    assert state.decisions == before


def test_files_keep_their_order_when_assigned(review):
    """Verify a choice never moves a file to another place in the list."""
    state = review("a budget.pdf", "b zzz.pdf", "c budget.pdf")
    state.press("down")
    state.press("down")

    choose(state, "home")

    press_all(state, "up", "up")
    assert "a budget.pdf" in selected_line(state)
    state.press("down")
    assert "b zzz.pdf" in selected_line(state)


def test_filtered_file_stays_selected_after_its_name_changes(review):
    """Verify the next key changes the same file, also when no name of it matches the filter now."""
    state = review(BUDGET, OTHER_BUDGET)
    choose(state, "home")
    # Only the name that the first file gets in this project has this text
    press_all(state, "/", *"budget-r", "enter")

    choose(state, "work")

    assert "2024-02-01_budget_report.pdf" in selected_line(state)
    choose(state, NO_PROJECT_LABEL)
    assert BUDGET in selected_line(state)


def test_same_destination_from_two_projects_gets_a_number(
    review, project_roots, render_project_section
):
    """Verify names are settled across the run, whatever project each file has."""
    twin = render_project_section("twin", path=project_roots["home"], settings=HOME_SETTINGS)
    state = review("budget report.pdf", "Budget-Report.pdf", sections=(twin,))
    choose(state, "home")
    state.press("down")

    choose(state, "twin")

    destinations = [file.destination for file in state.files]
    assert {path.parent for path in destinations} == {project_roots["home"].resolve() / "Budget"}
    assert len(set(destinations)) == 2


def test_p_does_nothing_without_a_catalog(review):
    """Verify a run with a fixed project neither offers nor takes another one."""
    state = review(BUDGET, has_catalog=False)
    before = state.decisions

    choose(state, "home")

    assert state.decisions == before
    assert CHOOSE_PROJECT_HINT not in key_line(state)


@pytest.mark.parametrize("width", [60, 80, 120, 160])
def test_row_names_the_project_at_every_width(review, width):
    """Verify a person always sees which files have a project, and which one."""
    state = review(BUDGET, OTHER_BUDGET, UNMATCHED)
    choose(state, "home")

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

    choose(state, long_name)

    row = next(line for line in draw(state, width=60) if "○" in line)
    assert "budget.pdf" in row
    assert "ppp" in selected_line(state)


def test_tied_file_needs_attention(review, project_roots):
    """Verify a file that two folders match equally well is marked."""
    (project_roots["home"] / "Archive/Budget").mkdir(parents=True)
    state = review(BUDGET, OTHER_BUDGET)
    assert UNICODE_SYMBOLS.attention not in selected_line(state)

    choose(state, "home")

    assert state.files[0].plan.tied_count
    assert UNICODE_SYMBOLS.attention in selected_line(state)


def test_choosing_a_project_does_not_repeat_work_per_file(review):
    """Verify a choice stays fast in a large run."""

    def calls_with(file_count: int) -> int:
        state = review(*(f"budget {number}.pdf" for number in range(file_count)))
        choose(state, "home")
        press_all(state, "down", "p")
        draw(state)
        return count_calls(lambda: (state.press("enter"), draw(state)))

    assert calls_per_added_file(calls_with) < MAX_CALLS_PER_ADDED_FILE


def test_deleted_file_is_explained_on_the_screen(
    review, inbox, project_roots, render_project_section
):
    """Verify a file that is gone keeps its state, and the other files can still get projects."""
    settings = {"date_format": "%Y-%m-%d", "date_fallback": "modified"}
    dated = render_project_section("dated", path=project_roots["home"], settings=settings)
    state = review("budget one.pdf", "budget two.pdf", sections=(dated,))
    before = state.decisions
    (inbox / "budget one.pdf").unlink()

    choose(state, "dated")
    assert state.decisions == before
    press_all(state, "escape", "down")
    choose(state, "dated")

    assert [file.changes for file in state.files] == [False, True]


def test_choosing_the_same_project_again_keeps_the_folder(review, project_roots):
    """Verify opening the list and accepting its first entry loses nothing a person chose."""
    (project_roots["home"] / "Travel").mkdir()
    state = review(BUDGET)
    choose(state, "home")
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

    choose(state, "old")

    pane = "".join(line.strip("│ ") for line in draw(state, width=60, height=16))
    assert "Fix path" in pane


def test_clean_only_renames_the_file_in_its_folder(review, inbox):
    """Verify a file without a project gets the global settings and is not moved."""
    state = review(BUDGET, OTHER_BUDGET)

    choose(state, CLEAN_ONLY_LABEL)

    assert state.files[0].destination == inbox / "budget report.pdf"
    assert not state.files[1].changes
    assert CLEAN_ONLY_LABEL in selected_line(state)
    assert state.press("enter") is ScreenOutcome.APPLY


def test_picker_starts_on_clean_only_after_it_was_chosen(review):
    """Verify cleaning the next file from the list takes two keys."""
    state = review(BUDGET, OTHER_BUDGET)
    choose(state, CLEAN_ONLY_LABEL)

    press_all(state, "down", "p", "enter")

    assert [file.plan.is_clean_only for file in state.files] == [True, True]


def test_clean_only_replaces_the_project(review, inbox):
    """Verify nothing of the earlier project stays, neither its folder nor its name."""
    state = review(BUDGET)
    choose(state, "home")

    choose(state, CLEAN_ONLY_LABEL)

    assert state.files[0].destination == inbox / "budget report.pdf"


def test_clean_only_file_with_a_clean_name_says_so(review):
    """Verify a person sees why the file they chose does not change."""
    state = review(UNMATCHED)

    choose(state, CLEAN_ONLY_LABEL)

    assert CLEAN_ONLY_LABEL in selected_line(state)
    assert ALREADY_CLEAN_LABEL in selected_line(state)
    assert state.press("enter") is None


def test_space_cleans_a_file_and_space_again_leaves_it_untouched(review, inbox):
    """Verify one key cleans a file in place, and the same key takes it back."""
    state = review(BUDGET)
    before = state.decisions

    state.press("space")
    assert state.files[0].destination == inbox / "budget report.pdf"

    state.press("space")
    assert state.decisions == before
    assert state.plan.files[0].needs_project


def test_space_does_not_change_where_the_list_starts(review):
    """Verify cleaning one file never changes the project offered for the next."""
    state = review(BUDGET, OTHER_BUDGET, UNMATCHED)
    choose(state, "work")

    press_all(state, "down", "space", "down", "p", "enter")

    assert state.files[2].plan.project.name == "work"


def test_typing_a_name_makes_the_file_clean_only(review, inbox):
    """Verify a typed name is used without a project, and stays through every later change."""
    state = review(BUDGET)

    rename(state, "mine.pdf")
    assert state.files[0].destination == inbox / "mine.pdf"

    press_all(state, "space", "space")
    assert state.files[0].destination == inbox / "mine.pdf"

    choose(state, "home")
    assert state.files[0].destination.name == "mine.pdf"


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


def test_clean_only_files_with_one_name_get_a_number(review):
    """Verify two files cleaned to the same name both stay, and the numbered one is marked."""
    state = review(BUDGET, "budget report 2024-03-01.pdf")

    press_all(state, "space", "down", "space")

    assert len({file.destination for file in state.files}) == 2
    assert UNICODE_SYMBOLS.attention in selected_line(state)


def test_clean_only_file_backs_up_the_file_it_replaces(review, inbox):
    """Verify a name taken by a file on disk is marked, and that file is not lost."""
    (inbox / "budget report.pdf").touch()
    state = review(BUDGET)

    state.press("space")

    assert state.files[0].replaces_existing
    assert state.files[0].plan.keep_backup
    assert UNICODE_SYMBOLS.attention in selected_line(state)


@pytest.mark.parametrize("types_a_name", [False, True])
def test_unreadable_file_stays_untouched_and_says_why(review, inbox, monkeypatch, types_a_name):
    """Verify a file deleted while the screen is open never ends the review."""
    # With a date format and no date in the name, the date comes from the file itself
    monkeypatch.setenv("NEATFILE_DATE_FORMAT", "%Y-%m-%d")
    state = review(UNMATCHED)
    before = state.decisions
    (inbox / UNMATCHED).unlink()

    if types_a_name:
        rename(state, "mine.pdf")
    else:
        state.press("space")

    assert any("No such file" in line for line in draw(state))
    state.press("escape")
    assert state.decisions == before


def test_missing_date_format_blocks_only_clean_only(review):
    """Verify a project with a date format still works when the global settings have none."""
    state = review(BUDGET, date="2025-01-02")
    before = state.decisions

    state.press("space")
    assert state.decisions == before
    assert any("--date" in line for line in draw(state))

    state.press("escape")
    choose(state, "work")
    assert state.files[0].destination.name == "2025-01-02_budget_report.pdf"


def test_filtered_file_stays_selected_after_cleaning(review):
    """Verify the same file stays selected when no name of it matches the filter any more."""
    state = review(BUDGET, OTHER_BUDGET)
    state.press("space")
    # Only the clean name has this text
    press_all(state, "/", *"report.pdf", "enter")

    state.press("space")

    assert BUDGET in selected_line(state)
    assert state.plan.files[0].needs_project


def test_key_line_says_what_space_and_enter_do(review):
    """Verify a person can find the key, and is not told that a cleaned file is filed."""
    state = review(BUDGET, OTHER_BUDGET)
    assert CLEAN_ONLY_HINT in key_line(state)
    assert CLEAN_ONLY_HINT not in key_line(review(UNMATCHED, mode=Mode.SORT))

    choose(state, "home")
    assert FILE_HINT.format(count=1) in key_line(state)

    press_all(state, "down", "space")
    assert APPLY_HINT.format(count=2) in key_line(state)


def test_remembered_name_is_offered_for_an_untouched_file(review, inbox):
    """Verify the name field shows the name that Space would give the file."""
    state = review(BUDGET)
    rename(state, "mine.pdf")
    state.press("space")
    assert not state.files[0].changes

    press_all(state, "e", "enter")

    assert state.files[0].destination == inbox / "mine.pdf"


def test_typing_the_current_name_forgets_the_remembered_one(review, inbox):
    """Verify a person can take back a typed name, so Space cleans the name again."""
    state = review(BUDGET)
    rename(state, "mine.pdf")
    state.press("space")

    rename(state, BUDGET)
    assert not state.files[0].changes
    state.press("space")

    assert state.files[0].destination == inbox / "budget report.pdf"


@pytest.mark.parametrize("width", [60, 80, 120])
def test_reason_a_file_stays_is_readable_beside_its_project(review, width):
    """Verify the reason is never cut, because the details show the project as well."""
    state = review(UNMATCHED)

    choose(state, "work")

    row = next(line for line in draw(state, width=width) if UNICODE_SYMBOLS.selected in line)
    assert NO_FOLDER_LABEL in row


def test_original_name_typed_in_a_project_does_not_stop_cleaning(review, inbox):
    """Verify keeping the name in a project does not make it count as clean without one."""
    state = review(BUDGET)
    choose(state, "home")
    rename(state, BUDGET)

    choose(state, NO_PROJECT_LABEL)
    assert "budget report.pdf" in selected_line(state)
    state.press("space")

    assert state.files[0].destination == inbox / "budget report.pdf"


def test_original_name_kept_in_another_project_is_not_called_clean(review):
    """Verify the list tells a name a person kept from a name that needs no cleaning."""
    state = review(BUDGET)
    choose(state, "home")
    rename(state, BUDGET)

    choose(state, "work")

    assert ALREADY_CLEAN_LABEL not in selected_line(state)
