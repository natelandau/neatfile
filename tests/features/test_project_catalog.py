"""Tests for planning files against projects that are loaded on demand."""

import shutil
from pathlib import Path

import pytest

from neatfile import constants
from neatfile.config import RunOptions, Settings, load_settings
from neatfile.constants import Mode
from neatfile.features import ProjectCatalog
from neatfile.projects import UnusableProjectError

WORK_SETTINGS = {
    "separator": "underscore",
    "date_format": "%Y-%m-%d",
    "transform_case": "lower",
}
HOME_SETTINGS = {
    "separator": "dash",
    "date_format": "",
    "transform_case": "lower",
    "overwrite_existing": True,
}


@pytest.fixture
def roots(tmp_path) -> dict[str, Path]:
    """Return the folders of the projects `home` and `work`, which each have a Budget folder."""
    roots = {name: tmp_path / name for name in ("home", "work")}
    for root in roots.values():
        (root / "Budget").mkdir(parents=True)
    return roots


@pytest.fixture
def file(tmp_path) -> Path:
    """Return a file that matches the Budget folders."""
    path = (tmp_path / "originals").resolve() / "budget report 2024-02-01.pdf"
    path.touch()
    return path


@pytest.fixture
def write_projects(roots, render_project_section):
    """Return a function that configures `home`, `work`, and any further projects as text."""

    def _write(*sections: str, names: tuple[str, ...] = ("home", "work")) -> None:
        settings = {"home": HOME_SETTINGS, "work": WORK_SETTINGS}
        constants.DEV_CONFIG_PATH.write_text(
            "".join(
                [
                    *(
                        render_project_section(name, path=roots[name], settings=settings[name])
                        for name in names
                    ),
                    *sections,
                ]
            )
        )

    return _write


@pytest.fixture
def open_catalog():
    """Return a function that opens a catalog over the configured projects."""

    def _open(
        *,
        options: RunOptions | None = None,
        mode: Mode = Mode.PROCESS,
        cli_overrides: dict[str, object] | None = None,
        loaded: list[str] | None = None,
    ) -> ProjectCatalog:
        def load(name: str) -> Settings:
            if loaded is not None:
                loaded.append(name)
            return load_settings(project_name=name, cli_overrides=cli_overrides)

        return ProjectCatalog(
            settings=load_settings(cli_overrides=cli_overrides),
            load_project_settings=load,
            options=options or RunOptions(),
            mode=mode,
        )

    return _open


def test_each_project_plans_with_its_own_settings(roots, file, write_projects, open_catalog):
    """Verify the project decides the name, the folder, and what happens to a replaced file."""
    write_projects()
    catalog = open_catalog()

    work = catalog.plan_file(file, project_name="work")
    home = catalog.plan_file(file, project_name="home")

    assert (work.name, home.name) == ("2024-02-01_budget_report.pdf", "budget-report.pdf")
    assert home.folders[0].path == (roots["home"] / "Budget").resolve()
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


def test_project_loads_once(roots, file, write_projects, open_catalog):
    """Verify later files use what the first one loaded, also when the folder is gone."""
    write_projects()
    loaded: list[str] = []
    catalog = open_catalog(loaded=loaded)

    first = catalog.plan_file(file, project_name="work")
    shutil.rmtree(roots["work"])
    second = catalog.plan_file(file, project_name="work")

    assert second == first
    assert loaded == ["work"]


@pytest.mark.parametrize(
    "problem", ["missing folder", "file as path", "invalid setting", "invalid depth"]
)
def test_unusable_project_raises_and_others_still_plan(
    tmp_path, roots, file, write_projects, open_catalog, render_project_section, problem
):
    """Verify one bad project never stops a run that uses another."""
    path, settings = {
        "missing folder": (tmp_path / "gone", {}),
        "file as path": (file, {}),
        "invalid setting": (roots["home"], {"separator": "tilde"}),
        "invalid depth": (roots["home"], {"depth": 0}),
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
