"""Shared helpers for the tests of the review screens."""

import io

import pytest
from rich.console import Console

from neatfile.config import RunOptions, load_settings
from neatfile.constants import Mode
from neatfile.features import FilePlanner, build_run_plan, build_unassigned_plan
from neatfile.projects import open_project
from neatfile.review import ReviewState
from neatfile.review.layout import DETAILS_TITLE
from neatfile.views.text import UNICODE_SYMBOLS


@pytest.fixture
def inbox(tmp_path):
    """Return the folder the planned files are in."""
    folder = tmp_path / "inbox"
    folder.mkdir()
    return folder.resolve()


@pytest.fixture
def review(inbox, write_projects, open_catalog):
    """Return a function that opens a review of files, without a project unless one is named."""

    def _review(
        *names: str,
        sections: tuple[str, ...] = (),
        project_names: tuple[str, ...] = ("home", "work"),
        mode: Mode = Mode.PROCESS,
        date: str | None = None,
        date_only: bool = False,
        project_name: str | None = None,
        touches: bool = True,
    ) -> ReviewState:
        if touches:
            for name in names:
                (inbox / name).touch()
        write_projects(*sections, names=project_names)
        options = RunOptions(
            files=tuple(inbox / name for name in names), date=date, date_only=date_only
        )
        settings = load_settings(project_name=project_name)
        if mode.sorts and project_name is None:
            plan = build_unassigned_plan(
                config=settings.config, options=options, cleans=mode.cleans
            )
        else:
            plan = build_run_plan(
                mode=mode,
                config=settings.config,
                options=options,
                project=open_project(settings) if mode.sorts else None,
            )
        planner = FilePlanner(
            catalog=open_catalog(options=options, mode=mode, project_name=project_name),
            settings=settings,
            options=options,
            mode=mode,
            plans=plan.files,
        )
        return ReviewState(plan, planner=planner)

    return _review


def press_all(state, *keys: str):
    """Press keys in order and return the outcome of the last one."""
    outcome = None
    for key in keys:
        outcome = state.press(key)
    return outcome


def type_text(state, text):
    """Type text one character at a time."""
    press_all(state, *("space" if character == " " else character for character in text))


def erase_all(state):
    """Empty a text field, from any cursor position."""
    press_all(state, "end", *["backspace"] * 300)


def rename(state, name):
    """Type a new name for the selected file."""
    state.press("e")
    erase_all(state)
    type_text(state, name)
    state.press("enter")


def choose_project(state, name):
    """Give the selected file a project."""
    state.press("p")
    type_text(state, name)
    state.press("enter")


def draw(state, *, width=120, height=40):
    """Return the lines of the screen."""
    drawn = io.StringIO()
    console = Console(file=drawn, width=width, height=height, color_system=None)
    console.print(state.render(width=width, height=height))
    return drawn.getvalue().splitlines()


def list_pane(state):
    """Return the lines of the file list on a wide screen."""
    lines = draw(state)
    right_border = lines[0].index("╮")
    bottom = next(place for place, line in enumerate(lines) if line.startswith("╰"))
    return [line[1:right_border] for line in lines[1:bottom]]


def details(state, *, width=120, height=40):
    """Return the text of the details below the file list."""
    lines = draw(state, width=width, height=height)
    top = next(place for place, line in enumerate(lines) if DETAILS_TITLE in line)
    return "\n".join(line[2:-2] for line in lines[top + 1 : -2])


def selected_line(state):
    """Return the selected line of the list."""
    return next(
        line for line in list_pane(state) if line.startswith(f" {UNICODE_SYMBOLS.selected} ")
    )


def key_line(state):
    """Return the line that names the keys."""
    return draw(state, width=200)[-1]


def group_of(state, text):
    """Return the heading above the listed file whose line contains some text."""
    heading = ""
    for line in list_pane(state):
        if text in line:
            return heading
        if line.strip() and line[3:4] not in {"●", "○"}:
            heading = line.strip().rsplit(" ", 1)[0]
    return None
