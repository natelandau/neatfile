"""Tests for planning files against projects that are loaded on demand."""

import os
import shutil
from pathlib import Path

import pytest

from neatfile import constants
from neatfile.config import RunOptions
from neatfile.constants import Mode, Separator
from neatfile.projects import UnusableProjectError, UnusableSettingsError
from neatfile.utils.model_download import ModelDownloadError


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


def test_command_line_flags_win_over_every_setting(file, write_projects, open_catalog):
    """Verify a flag beats the settings of a project chosen later, and those of no project."""
    write_projects()
    catalog = open_catalog(cli_overrides={"separator": "dash"})

    assert catalog.plan_file(file, project_name="work").name == "2024-02-01-budget-report.pdf"
    assert catalog.settings_without_project().config.separator is Separator.DASH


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


def test_failed_download_makes_the_project_unusable_until_it_works(
    file, write_projects, open_catalog, mocker, monkeypatch, tmp_path
):
    """Verify a person can choose the project again once the matching model can be downloaded."""
    write_projects()
    catalog = open_catalog()
    model_folder = os.environ["NEATFILE_MODEL_DIR"]
    monkeypatch.setenv("NEATFILE_MODEL_DIR", str(tmp_path / "no-model"))
    failing_download = mocker.patch(
        "neatfile.utils.model_download.fetch_model",
        autospec=True,
        side_effect=ModelDownloadError("No model", "Connect"),
    )

    assert catalog.needs_download
    with pytest.raises(UnusableProjectError, match="No model"):
        catalog.plan_file(file, project_name="home")

    mocker.stop(failing_download)
    monkeypatch.setenv("NEATFILE_MODEL_DIR", model_folder)
    assert not catalog.needs_download
    assert catalog.plan_file(file, project_name="home").folders


def test_settings_without_the_project_load_only_when_needed(file, write_projects, open_catalog):
    """Verify a global setting that the project replaces can be wrong until a file leaves it."""
    write_projects()
    config = constants.DEV_CONFIG_PATH
    config.write_text(f'separator = "tilde"\n{config.read_text()}')

    catalog = open_catalog(project_name="home")

    assert catalog.plan_file(file, project_name="home").name == "budget-report.pdf"
    with pytest.raises(UnusableSettingsError, match="tilde"):
        catalog.settings_without_project()
