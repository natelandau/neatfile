"""Tests for changing the options of one file on the review screen."""

import pytest

from neatfile.constants import Mode
from neatfile.review.options_panel import (
    NO_MATCH_WARNING,
    NO_OPTIONS_MESSAGE,
    OPTION_LABELS,
    OVERWRITE_LABEL,
    FileOption,
)
from neatfile.utils.model_download import ModelDownloadError
from neatfile.views.terminal import MIN_SCREEN_COLUMNS, MIN_SCREEN_ROWS
from neatfile.views.text import UNICODE_SYMBOLS
from tests.review.conftest import (
    choose_project,
    details,
    draw,
    erase_all,
    press_all,
    rename,
    selected_line,
    type_text,
)

NAME = "Budget_report! 2024-02-01.pdf"
UNMATCHED = "Zzz qqq.pdf"
CASE, SEPARATOR, DATE_FORMAT, MATCH_WORDS, BACKUP = range(5)


def select_option(state, place):
    """Open the panel on one of its rows."""
    press_all(state, "o", *["down"] * place)


def set_text(state, place, text):
    """Type the value of an option, and leave the panel open."""
    select_option(state, place)
    state.press("right")
    erase_all(state)
    type_text(state, text)
    state.press("enter")


def change_option(state, place):
    """Give an option another value and close the panel."""
    if place in {DATE_FORMAT, MATCH_WORDS}:
        set_text(state, place, "%Y" if place == DATE_FORMAT else "budget")
    else:
        select_option(state, place)
        state.press("right")
    state.press("enter")


def add_target(project_roots, name="2024-02-01_budget_report.pdf"):
    """Put a different file where the file is going."""
    (project_roots["work"] / "Budget").mkdir(exist_ok=True)
    (project_roots["work"] / "Budget" / name).touch()


def make_taxes_folder(project_roots):
    """Add a folder that the name of the file does not match."""
    folder = project_roots["work"] / "Taxes"
    folder.mkdir()
    return folder


@pytest.mark.parametrize("mode", [Mode.CLEAN, Mode.PROCESS])
def test_changed_option_shows_in_the_list_at_once(review, mode):
    """Verify a person sees the new name while the panel is open, and keeps it after Enter."""
    state = review(NAME, mode=mode, project_name="work")
    select_option(state, SEPARATOR)
    before = state.decisions[0].name

    state.press("right")
    changed = state.decisions[0].name

    assert changed != before
    assert changed in selected_line(state)
    state.press("enter")
    assert state.decisions[0].name == changed


def test_values_go_round_in_both_directions(review):
    """Verify Left undoes Right, and every value can be reached with either key."""
    state = review(NAME, project_name="work")
    before = state.decisions
    select_option(state, CASE)

    press_all(state, "right", "left")
    assert state.decisions == before

    names = []
    for _ in range(6):
        state.press("left")
        names.append(state.decisions[0].name)
    assert "2024-02-01_BUDGET_REPORT.pdf" in names
    assert state.decisions == before


@pytest.mark.parametrize("place", [CASE, SEPARATOR, DATE_FORMAT, MATCH_WORDS, BACKUP])
def test_r_returns_an_option_to_its_default(review, project_roots, place):
    """Verify each option can follow the settings again, also those of another project."""
    add_target(project_roots)
    state = review(NAME, project_name="work")
    before = state.plan.files[0], state.decisions
    change_option(state, place)

    select_option(state, place)
    press_all(state, "r", "enter")

    assert (state.plan.files[0], state.decisions) == before
    choose_project(state, "home")
    assert state.decisions[0].name == "budget-report.pdf"


def test_unusable_date_format_stays_in_the_field(review):
    """Verify a person can correct a date format that `--date` cannot use."""
    state = review(NAME, project_name="work", date="2025-04-03")
    before = state.decisions

    set_text(state, DATE_FORMAT, "")

    assert "--date" in details(state)
    assert state.decisions == before
    # Letters still go to the open field
    press_all(state, *"%Y", "enter")
    assert state.decisions[0].name == "2025_budget_report.pdf"


def test_escape_closes_the_field_before_the_panel(review):
    """Verify Esc gives up the typed text and leaves the panel open for another option."""
    state = review(NAME, project_name="work")
    before = state.decisions
    select_option(state, DATE_FORMAT)
    press_all(state, "right", "x", "escape")
    assert state.decisions == before

    press_all(state, "up", "right")

    assert state.decisions != before


def test_letters_are_text_in_an_open_field(review):
    """Verify keys that act elsewhere are typed into the field."""
    state = review(NAME, project_name="work")

    set_text(state, DATE_FORMAT, "qr/ %Y")

    # A slash cannot be in a name, so only the letters say that the text arrived
    assert "qr" in state.decisions[0].name


def test_match_words_change_the_folders(review, project_roots):
    """Verify typed words send the file to the folder they name."""
    taxes = make_taxes_folder(project_roots)
    state = review(NAME, project_name="work")
    assert state.decisions[0].folder != taxes

    set_text(state, MATCH_WORDS, "  taxes   taxes ")

    assert state.decisions[0].folder == taxes


@pytest.mark.parametrize("words", ["xqzzy", "xqzzy wvvkp jjqqz"])
def test_words_that_match_nothing_say_so(review, words):
    """Verify a person learns that the words found no folder, also when long words leave less room."""
    state = review(UNMATCHED, project_name="work")

    set_text(state, MATCH_WORDS, words)

    assert not state.plan.files[0].folders
    assert NO_MATCH_WARNING in "\n".join(draw(state, width=80, height=24))


def test_chosen_folder_stays_when_the_words_change(review, project_roots, inbox):
    """Verify a folder a person chose stays the selected choice, also when it matches no more."""
    taxes = make_taxes_folder(project_roots)
    state = review(UNMATCHED, project_name="work")
    press_all(state, "f", *"taxes", "enter")
    assert state.decisions[0].folder == taxes

    change_option(state, MATCH_WORDS)
    assert state.decisions[0].folder == taxes
    state.press("left")
    assert state.decisions[0].folder == project_roots["work"] / "Budget"
    press_all(state, "right", "right")
    assert state.decisions[0].folder == inbox


def test_matched_folder_a_person_chose_stays_a_choice(review, project_roots):
    """Verify a chosen match stays selected after `r` takes away the words that found it."""
    state = review(UNMATCHED, project_name="work")
    change_option(state, MATCH_WORDS)
    press_all(state, "right", "left")
    budget = project_roots["work"] / "Budget"
    assert state.decisions[0].folder == budget

    select_option(state, MATCH_WORDS)
    press_all(state, "r", "enter")

    assert state.decisions[0].folder == budget
    state.press("right")
    assert state.decisions[0].folder != budget
    state.press("left")
    assert state.decisions[0].folder == budget


@pytest.mark.parametrize("place", [CASE, SEPARATOR, DATE_FORMAT])
def test_name_option_drops_a_typed_name_and_e_offers_it_again(review, place):
    """Verify an option that changes names replaces a typed one without losing it."""
    state = review(NAME, project_name="work")
    rename(state, "my own.pdf")

    change_option(state, place)
    assert state.decisions[0].name != "my own.pdf"

    press_all(state, "e", "enter")
    assert state.decisions[0].name == "my own.pdf"


@pytest.mark.parametrize("place", [MATCH_WORDS, BACKUP])
def test_other_options_keep_a_typed_name(review, project_roots, place):
    """Verify an option that does not change names leaves a typed one alone."""
    add_target(project_roots, "my own.pdf")
    state = review(NAME, project_name="work")
    rename(state, "my own.pdf")

    change_option(state, place)

    assert state.decisions[0].name == "my own.pdf"


@pytest.mark.parametrize("keys", [("r",), ("down", "down", "right", "enter")])
def test_keeping_a_value_keeps_a_typed_name(review, keys):
    """Verify looking at the options, without a change, drops nothing."""
    state = review(NAME, project_name="work")
    rename(state, "my own.pdf")

    press_all(state, "o", *keys, "enter")

    assert state.decisions[0].name == "my own.pdf"


def test_changed_option_includes_a_skipped_file(review):
    """Verify a choice includes the file again, as every other key that makes one does."""
    state = review(NAME, project_name="work")
    state.press("space")

    change_option(state, SEPARATOR)

    assert state.decisions[0].left is None


def test_changed_option_leaves_an_untouched_file_alone(review):
    """Verify an option alone renames nothing, and `c` then gives the name on offer."""
    state = review(NAME)

    change_option(state, CASE)
    offered = state.plan.files[0].suggested_name
    assert state.decisions[0].name == NAME
    assert offered in selected_line(state)

    state.press("c")
    assert state.decisions[0].name == offered


@pytest.mark.parametrize(
    ("mode", "project_name", "keys", "expected"),
    [
        (Mode.PROCESS, None, (), {CASE, SEPARATOR, DATE_FORMAT}),
        (Mode.PROCESS, "work", (), {CASE, SEPARATOR, DATE_FORMAT, MATCH_WORDS}),
        (Mode.SORT, "work", (), {MATCH_WORDS}),
        (Mode.SORT, "work", ("c",), {CASE, SEPARATOR, DATE_FORMAT, MATCH_WORDS}),
        (Mode.CLEAN, None, (), {CASE, SEPARATOR, DATE_FORMAT}),
    ],
)
def test_panel_lists_only_options_with_an_effect(review, mode, project_name, keys, expected):
    """Verify a person sees every option that can change the file, and no other."""
    state = review(NAME, mode=mode, project_name=project_name)

    press_all(state, *keys, "o")

    shown = details(state)
    labels = [OPTION_LABELS[option] for option in FileOption]
    assert {place for place, label in enumerate(labels) if label in shown} == expected


def test_target_option_shows_only_for_a_file_that_would_be_replaced(review, project_roots):
    """Verify a person is asked about an existing target only when there is one."""
    add_target(project_roots)
    state = review(NAME, project_name="work")
    state.press("o")
    assert OPTION_LABELS[FileOption.BACKUP] in details(state)

    # Another separator gives a name that is free
    press_all(state, "down", "right")

    assert OPTION_LABELS[FileOption.BACKUP] not in details(state)


def test_target_choice_shows_whole_on_the_narrowest_screen(review, project_roots):
    """Verify a person can always read whether the replaced file is kept."""
    add_target(project_roots)
    state = review(NAME, project_name="work")
    select_option(state, BACKUP)

    state.press("right")

    drawn = draw(state, width=MIN_SCREEN_COLUMNS, height=MIN_SCREEN_ROWS)
    assert OVERWRITE_LABEL in "\n".join(drawn)


def test_file_without_options_says_so(review):
    """Verify a file that no option can change opens no empty panel."""
    state = review(NAME, mode=Mode.CLEAN)
    press_all(state, "c", "o")

    assert NO_OPTIONS_MESSAGE in details(state)
    # The list still has the keys
    before = state.decisions
    state.press("c")
    assert state.decisions != before


def test_escape_drops_every_change_of_the_visit(review, project_roots):
    """Verify Esc gives back all that the options changed, and nothing from before."""
    make_taxes_folder(project_roots)
    state = review(NAME, project_name="work")
    change_option(state, CASE)
    rename(state, "my own.pdf")
    press_all(state, "right", "space")
    before = state.plan.files, state.decisions, state.choices

    set_text(state, MATCH_WORDS, "taxes")
    press_all(state, "up", "up", "right")
    assert state.decisions != before[1]
    state.press("escape")

    assert (state.plan.files, state.decisions, state.choices) == before
    state.press("left")
    assert state.decisions[0].folder == project_roots["work"] / "Budget"


def test_chosen_date_brings_the_date_options(review):
    """Verify the format and separator can be changed once a date is added to a name."""
    state = review(NAME, mode=Mode.SORT, project_name="work")
    press_all(state, "d", "enter", "o")

    shown = details(state)

    assert OPTION_LABELS[FileOption.DATE_FORMAT] in shown
    assert OPTION_LABELS[FileOption.SEPARATOR] in shown
    assert OPTION_LABELS[FileOption.CASE] not in shown


@pytest.mark.parametrize("key", ["left", "right"])
def test_every_change_key_opens_a_typed_option(review, key):
    """Verify no key that changes other options does nothing on one that takes text."""
    state = review(NAME, project_name="work")
    select_option(state, DATE_FORMAT)

    state.press(key)
    erase_all(state)
    press_all(state, *"%Y", "enter")

    assert state.decisions[0].name == "2024_budget_report.pdf"


def test_failed_download_shows_in_the_panel(review, mocker):
    """Verify a person learns why new words cannot be used, and the file keeps its folders."""
    state = review(NAME, project_name="work")
    before = state.plan.files, state.decisions
    mocker.patch(
        "neatfile.utils.model_download.fetch_model",
        autospec=True,
        side_effect=ModelDownloadError("No model", "Connect"),
    )

    set_text(state, MATCH_WORDS, "taxes")

    assert "No model" in details(state)
    assert (state.plan.files, state.decisions) == before


@pytest.mark.parametrize("place", [CASE, BACKUP])
def test_selected_option_is_visible_on_the_smallest_screen(review, project_roots, place):
    """Verify a person always sees the option that the keys change."""
    add_target(project_roots)
    state = review(NAME, project_name="work")

    select_option(state, place)

    assert UNICODE_SYMBOLS.selected in details(
        state, width=MIN_SCREEN_COLUMNS, height=MIN_SCREEN_ROWS
    )


def test_problem_and_field_are_visible_on_the_smallest_screen(review):
    """Verify a long problem never hides the field it is about."""
    state = review(NAME, project_name="work", date="2025-04-03")

    set_text(state, DATE_FORMAT, "")

    shown = details(state, width=MIN_SCREEN_COLUMNS, height=MIN_SCREEN_ROWS)
    assert "--date" in shown
    assert UNICODE_SYMBOLS.selected in shown
