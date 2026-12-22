"""Tests for planning files against projects that are loaded on demand."""

import shutil
from pathlib import Path

import pytest

from neatfile.config import RunOptions
from neatfile.constants import Mode
from neatfile.projects import UnusableProjectError, UnusableSettingsError


@pytest.fixture
def file(tmp_path) -> Path:
    """Return a file that matches the Budget folders."""
    path = (tmp_path / "originals").resolve() / "budget report 2024-02-01.pdf"
    path.touch()
    return path


def test_each_project_plans_with_its_own_settings(
    project_roots, file, write_projects, open_catalog
):
    """Verify the project decides the name, the folder, and what happens to a replaced file."""
    write_projects()
    catalog = open_catalog()

    work = catalog.plan_file(file, project_name="work")
    home = catalog.plan_file(file, project_name="home")

    assert (work.name, home.name) == ("2024-02-01_budget_report.pdf", "budget-report.pdf")
    assert home.folders[0].path == (project_roots["home"] / "Budget").resolve()
    assert home.project is not None
    assert home.project.name == "home"
    assert (work.keep_backup, home.keep_backup) == (True, False)


def test_sorting_keeps_the_name(file, write_projects, open_catalog):
    """Verify a run that only sorts takes nothing but the folders from the project."""
    write_projects()
    catalog = open_catalog(mode=Mode.SORT, options=RunOptions(date="2025-01-02"))

    plan = catalog.plan_file(file, project_name="home")

    assert plan.name == file.name
    assert plan.folders


def test_command_line_flags_win_over_every_project(file, write_projects, open_catalog):
    """Verify a flag beats the same setting in a project chosen later."""
    write_projects()
    catalog = open_catalog(cli_overrides={"separator": "space"})

    assert catalog.plan_file(file, project_name="work").name == "2024-02-01 budget report.pdf"


def test_clean_only_file_gets_the_global_settings(file, write_projects, open_catalog):
    """Verify a file without a project is cleaned in its folder, with no project's settings."""
    write_projects()

    plan = open_catalog().clean_file(file)

    assert plan.name == "budget report.pdf"
    assert plan.is_clean_only
    assert not plan.folders
    assert plan.keep_backup


def test_command_line_flags_apply_to_a_clean_only_file(file, write_projects, open_catalog):
    """Verify a flag of the run also decides the name of a file without a project."""
    write_projects()

    plan = open_catalog(cli_overrides={"separator": "underscore"}).clean_file(file)

    assert plan.name == "budget_report.pdf"


def test_project_loads_once(project_roots, file, write_projects, open_catalog):
    """Verify later files use what the first one loaded, also when the folder is gone."""
    write_projects()
    loaded: list[str] = []
    catalog = open_catalog(loaded=loaded)

    first = catalog.plan_file(file, project_name="work")
    shutil.rmtree(project_roots["work"])
    second = catalog.plan_file(file, project_name="work")

    assert second == first
    assert loaded == ["work"]


@pytest.mark.parametrize(
    "problem",
    [
        "missing folder",
        "file as path",
        "folder of an unknown user",
        "link loop",
        "invalid setting",
        "invalid depth",
    ],
)
def test_unusable_project_raises_and_others_still_plan(
    tmp_path, project_roots, file, write_projects, open_catalog, render_project_section, problem
):
    """Verify one bad project never stops a run that uses another."""
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    path, settings = {
        "missing folder": (tmp_path / "gone", {}),
        "file as path": (file, {}),
        "folder of an unknown user": ("~no_such_user_here/files", {}),
        "link loop": (loop, {}),
        "invalid setting": (project_roots["home"], {"separator": "tilde"}),
        "invalid depth": (project_roots["home"], {"depth": 0}),
    }[problem]
    write_projects(render_project_section("broken", path=path, settings=settings))
    loaded: list[str] = []
    catalog = open_catalog(loaded=loaded)

    for _ in range(2):
        with pytest.raises(UnusableProjectError) as error:
            catalog.plan_file(file, project_name="broken")
        assert error.value.problem

    assert loaded == ["broken"]
    assert "broken" in [listing.name for listing in catalog.listings]
    assert catalog.plan_file(file, project_name="work").folders


def test_project_in_a_locked_folder_never_hides_the_others(
    tmp_path, write_projects, open_catalog, render_project_section
):
    """Verify a project that cannot be reached counts as unusable, so a run can still start."""
    locked = tmp_path / "locked"
    (locked / "project").mkdir(parents=True)
    # The first project by name is the first one tried
    write_projects(render_project_section("a", path=locked / "project", settings={}))
    catalog = open_catalog()
    locked.chmod(0)

    try:
        with pytest.raises(UnusableProjectError, match="Permission denied"):
            catalog.settings_for("a")
        assert catalog.find_problems() == ()
    finally:
        locked.chmod(0o700)


@pytest.mark.parametrize("options", [RunOptions(date="2025-01-02"), RunOptions(date_only=True)])
def test_date_option_needs_a_date_format_in_the_chosen_project(
    file, write_projects, open_catalog, options
):
    """Verify a date option works with a project that has a format, and is refused by one without."""
    write_projects()
    catalog = open_catalog(options=options)

    with pytest.raises(UnusableProjectError):
        catalog.plan_file(file, project_name="home")
    with pytest.raises(UnusableSettingsError):
        catalog.clean_file(file)
    assert catalog.plan_file(file, project_name="work").date is not None


@pytest.mark.parametrize(
    ("names", "problem_count"),
    [pytest.param(("work",), 0, id="one-works"), pytest.param((), 1, id="none-works")],
)
def test_problems_matter_only_when_no_project_works(
    tmp_path, write_projects, open_catalog, render_project_section, names, problem_count
):
    """Verify a broken project is a problem for the run only when no other can be chosen."""
    write_projects(
        render_project_section("broken", path=tmp_path / "gone", settings={}), names=names
    )

    assert len(open_catalog().find_problems()) == problem_count
