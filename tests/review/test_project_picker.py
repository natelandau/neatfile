"""Tests for choosing a project from a list."""

import io
from pathlib import Path

import pytest
from rich.console import Console

from neatfile.features import ProjectListing
from neatfile.review.project_picker import ProjectChoice, ProjectPicker
from tests.review.conftest import press_all

LISTINGS = (
    ProjectListing(name="home", path=Path("~/home")),
    ProjectListing(name="old", path=None),
    ProjectListing(name="work", path=Path("~/work")),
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
    assert ProjectPicker(LISTINGS, current=current).selected == ProjectChoice(expected)


def test_last_entry_clears_the_project():
    """Verify a person can take a project away again."""
    picker = ProjectPicker(LISTINGS, current="home")
    _drawn(picker)

    picker.press("pagedown")

    assert picker.selected == ProjectChoice(None)


@pytest.mark.parametrize("key", ["left", "right", "home", "end", "backspace", "delete"])
def test_key_that_changes_no_text_keeps_the_selection(key):
    """Verify a key that edits nothing never makes Enter choose another project."""
    picker = ProjectPicker(LISTINGS, current="work")

    picker.press(key)

    assert picker.selected == ProjectChoice("work")


@pytest.mark.parametrize(("text", "expected"), [("wo", ProjectChoice("work")), ("zzz", None)])
def test_typing_narrows_the_projects(text, expected):
    """Verify typed letters leave only the projects whose names have them."""
    picker = ProjectPicker(LISTINGS, current="home")

    press_all(picker, *text)

    assert picker.selected == expected


def test_whole_name_wins_over_a_longer_name():
    """Verify typing a project's full name selects it, also when an earlier name contains it."""
    listings = tuple(ProjectListing(name=name, path=None) for name in ("homework", "work"))
    picker = ProjectPicker(listings, current=None)

    press_all(picker, *"work")

    assert picker.selected == ProjectChoice("work")


def test_project_name_prints_as_plain_text():
    """Verify a name that looks like markup is shown as it is."""
    assert "[red]x" in _drawn(
        ProjectPicker((ProjectListing(name="[red]x", path=Path("~/x")),), current=None)
    )
