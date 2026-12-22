"""Tests for choosing a project from a list."""

import io
from pathlib import Path

import pytest
from rich.console import Console

from neatfile.features import ProjectListing
from neatfile.review.project_picker import ProjectChoice, ProjectPicker, WithoutProject
from tests.review.conftest import press_all

LISTINGS = (
    ProjectListing(name="home", path=Path("~/home")),
    ProjectListing(name="old", path=None),
    ProjectListing(name="work", path=Path("~/work")),
)


def _picker(listings=LISTINGS, *, current=None, offers_clean_only=True) -> ProjectPicker:
    """Return a list of projects that starts on the named one."""
    return ProjectPicker(
        listings,
        current=None if current is None else ProjectChoice(current),
        offers_clean_only=offers_clean_only,
    )


def _drawn(picker: ProjectPicker) -> str:
    """Return what the list shows."""
    console = Console(file=io.StringIO(), width=80, color_system=None)
    with console.capture() as captured:
        console.print(picker)
    return captured.get()


@pytest.mark.parametrize(("current", "expected"), [("work", "work"), (None, "home")])
def test_picker_starts_on_the_current_project(current, expected):
    """Verify Enter alone repeats the current project, or takes the first when there is none."""
    assert _picker(current=current).selected == ProjectChoice(expected)


def test_last_entry_clears_the_project():
    """Verify a person can take a project away again."""
    picker = _picker(current="home")
    _drawn(picker)

    picker.press("pagedown")

    assert picker.selected is WithoutProject.UNTOUCHED


@pytest.mark.parametrize("key", ["left", "right", "home", "end", "backspace", "delete"])
def test_key_that_changes_no_text_keeps_the_selection(key):
    """Verify a key that edits nothing never makes Enter choose another project."""
    picker = _picker(current="work")

    picker.press(key)

    assert picker.selected == ProjectChoice("work")


@pytest.mark.parametrize(("text", "expected"), [("wo", ProjectChoice("work")), ("zzz", None)])
def test_typing_narrows_the_projects(text, expected):
    """Verify typed letters leave only the projects whose names have them."""
    picker = _picker(current="home")

    press_all(picker, *text)

    assert picker.selected == expected


def test_whole_name_wins_over_a_longer_name():
    """Verify typing a project's full name selects it, also when an earlier name contains it."""
    listings = tuple(ProjectListing(name=name, path=None) for name in ("homework", "work"))
    picker = _picker(listings)

    press_all(picker, *"work")

    assert picker.selected == ProjectChoice("work")


def test_project_name_prints_as_plain_text():
    """Verify a name that looks like markup is shown as it is."""
    assert "[red]x" in _drawn(_picker((ProjectListing(name="[red]x", path=Path("~/x")),)))


@pytest.mark.parametrize("offers_clean_only", [True, False])
def test_clean_only_is_listed_only_when_it_can_be_done(offers_clean_only):
    """Verify a run that keeps names never offers to clean one."""
    picker = _picker(offers_clean_only=offers_clean_only)

    press_all(picker, *"clean")

    assert picker.selected == (WithoutProject.CLEAN_ONLY if offers_clean_only else None)
