"""Tests for choosing the date of one file on the review screen."""

import os

import pytest

from neatfile.constants import Mode
from neatfile.models import LeftReason
from neatfile.views.text import UNICODE_SYMBOLS
from tests.review.conftest import choose_project, details, erase_all, press_all, rename, type_text

DATED = "Budget_report! 2024-02-01.pdf"
UNDATED = "Budget_report!.pdf"


def choose_date(state, text):
    """Type a date for the selected file."""
    state.press("d")
    type_text(state, text)
    state.press("enter")


def choose_from_end(state, *, steps_up):
    """Choose one of the last entries, which are no date and then the default."""
    press_all(state, "d", *["down"] * 20, *["up"] * steps_up, "enter")


def test_chosen_date_changes_only_the_date(review, inbox):
    """Verify an untouched file gets a date from the list, in its own folder, with its words kept."""
    (inbox / UNDATED).touch()
    os.utime(inbox / UNDATED, (1_743_681_600, 1_743_681_600))
    state = review(UNDATED, touches=False)

    # Before the entry for no date is the day of the file's last change
    choose_from_end(state, steps_up=2)

    assert state.files[0].destination == inbox / "2025-04-03_Budget_report!.pdf"


@pytest.mark.parametrize("mode", list(Mode))
def test_typed_date_is_shown_before_it_is_accepted(review, mode):
    """Verify a person sees how a typed date is read, in every command."""
    state = review(UNDATED, mode=mode)
    state.press("d")

    type_text(state, "April 3 2025")
    assert "2025-04-03" in details(state)
    state.press("enter")

    assert state.decisions[0].name.startswith("2025-04-03")
    assert state.files[0].changes


def test_list_starts_on_the_date_in_the_name(review):
    """Verify opening the list and accepting it keeps the date a file has."""
    state = review(DATED, project_name="work")
    before = state.decisions

    press_all(state, "d", "enter")

    assert state.decisions == before


def test_list_starts_on_a_typed_date(review):
    """Verify a typed date is in the list when it opens again, so accepting it changes nothing."""
    state = review(UNDATED, UNDATED.replace("report", "summary"))
    choose_date(state, "April 3 2025")
    before = state.decisions

    press_all(state, "d", "enter")

    assert state.decisions == before


@pytest.mark.parametrize("text", ["never", "q"])
def test_text_without_a_date_keeps_the_list_open(review, text):
    """Verify a person can correct what they typed, and no letter closes the screen."""
    state = review(DATED)
    before = state.decisions

    choose_date(state, text)

    assert state.decisions == before
    erase_all(state)
    type_text(state, "April 3 2025")
    state.press("enter")
    assert state.decisions[0].name.startswith("2025-04-03")


@pytest.mark.parametrize("name", [DATED, UNDATED])
def test_no_date_removes_the_date_that_the_settings_add(review, name):
    """Verify a project that dates every name can leave one file without a date."""
    state = review(name, project_name="work")
    # Without a date in the name the project uses the file's own only when it says so
    choose_date(state, "April 3 2025")

    choose_from_end(state, steps_up=1)

    assert state.decisions[0].name == "budget_report.pdf"


def test_default_gives_up_the_chosen_date(review):
    """Verify the last entry returns the file to what the settings say."""
    state = review(DATED, UNDATED, project_name="work")
    before = state.decisions
    choose_date(state, "April 3 2025")

    choose_from_end(state, steps_up=0)

    assert state.decisions == before


def test_untouched_file_goes_back_to_untouched(review):
    """Verify giving up the only choice of a file leaves it alone again."""
    state = review(UNDATED)
    choose_date(state, "April 3 2025")
    assert state.files[0].changes

    choose_from_end(state, steps_up=0)

    assert state.decisions[0].left is LeftReason.NO_PROJECT


def test_chosen_date_stays_when_the_project_changes(review):
    """Verify each project writes the chosen date in its own way."""
    state = review(DATED)
    choose_date(state, "April 3 2025")

    names = []
    for project in ("home", "work"):
        choose_project(state, project)
        names.append(state.decisions[0].name)

    assert names == ["2025-04-03-budget-report.pdf", "2025-04-03_budget_report.pdf"]


def test_date_in_a_typed_name_changes_and_the_words_stay(review):
    """Verify a date can be added to a typed name and taken back without losing the name."""
    state = review(DATED)
    rename(state, "My OWN!.pdf")

    choose_date(state, "April 3 2025")
    assert state.decisions[0].name == "2025-04-03 My OWN!.pdf"

    choose_from_end(state, steps_up=0)
    assert state.decisions[0].name == "My OWN!.pdf"


def test_name_typed_after_a_date_is_used_exactly(review):
    """Verify the last thing a person typed wins."""
    state = review(DATED)
    choose_date(state, "April 3 2025")

    rename(state, "plain.pdf")

    assert state.decisions[0].name == "plain.pdf"


def test_escape_keeps_the_date(review):
    """Verify closing the list changes nothing."""
    state = review(DATED, project_name="work")
    before = state.decisions

    press_all(state, "d", "down", "escape")

    assert state.decisions == before


def test_date_includes_a_skipped_file(review):
    """Verify asking for a date says that the file must change."""
    state = review(DATED, project_name="work")
    state.press("space")

    choose_date(state, "April 3 2025")

    assert state.files[0].changes


def test_deleted_file_keeps_its_state(review, inbox):
    """Verify a file that is gone is explained instead of ending the review."""
    state = review(DATED)
    before = state.decisions
    (inbox / DATED).unlink()

    state.press("d")

    assert "No such file" in details(state)
    assert state.decisions == before


def test_command_date_is_offered_first(review):
    """Verify the date from `--date` is one step away for an untouched file."""
    state = review(UNDATED, date="2025-06-01")

    press_all(state, "d", *["up"] * 20, "enter")

    assert state.decisions[0].name.startswith("2025-06-01")


def test_list_has_the_date_of_a_typed_name(review):
    """Verify the list is about the name a file gets, not the one it had."""
    state = review(DATED)
    rename(state, "plan 2020-05-06.pdf")

    state.press("d")

    assert "2020-05-06" in details(state)
    assert "2024-02-01" not in details(state).partition("Date")[2]
    press_all(state, "enter")
    assert state.decisions[0].name.startswith("2020-05-06")
    assert "plan" in state.decisions[0].name


def test_skipped_file_starts_on_the_same_date(review):
    """Verify skipping a file does not change the date its list starts on."""

    def starting_line() -> str:
        state.press("d")
        line = next(
            line
            for line in details(state).splitlines()
            if line.startswith(UNICODE_SYMBOLS.selected)
        )
        state.press("escape")
        return line

    state = review(UNDATED, project_name="work")
    included = starting_line()

    state.press("space")

    assert starting_line() == included


def test_month_and_its_first_day_are_different_choices(review):
    """Verify accepting the list again keeps a month a month."""
    state = review("Budget 2025-03-01.pdf", project_name="work")
    choose_date(state, "March 2025")
    before = state.decisions

    press_all(state, "d", "enter")

    assert state.decisions == before
