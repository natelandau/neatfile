"""Tests for planning one file from what a person chose for it."""

from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
from datefind import FoundDate

from neatfile.config import RunOptions, load_settings
from neatfile.constants import Mode
from neatfile.features import FilePlanner, build_run_plan, build_unassigned_plan
from neatfile.features.cleaning import clean_name, parse_date_option
from neatfile.models import DateSource, FileChoices, LeftReason, NoDate
from neatfile.projects import UnusableSettingsError

APRIL_3 = FoundDate(datetime=datetime(2025, 4, 3), match="April 3 2025", span=(0, 12))  # noqa: DTZ001
NAME = "Budget_report!_2024-02-01.pdf"
UNMATCHED = "Zzz_qqq!_2024-02-01.pdf"


@pytest.fixture
def folder(tmp_path) -> Path:
    """Return the folder the files are in."""
    return (tmp_path / "originals").resolve()


@pytest.fixture
def open_planner(folder, write_projects, open_catalog):
    """Return a function that plans the files of a run that has not started with a project."""
    write_projects()

    def _open(
        *names: str, mode: Mode = Mode.PROCESS, project_name: str | None = None, **values: object
    ) -> FilePlanner:
        for name in names:
            (folder / name).touch()
        options = replace(RunOptions(files=tuple(folder / name for name in names)), **values)
        catalog = open_catalog(options=options, mode=mode)
        settings = load_settings(project_name=project_name)
        if mode is Mode.CLEAN:
            plan = build_run_plan(mode=mode, config=settings.config, options=options, project=None)
        else:
            # No project applies to a file before somebody chooses one
            plan = build_unassigned_plan(
                config=load_settings().config, options=options, cleans=mode.cleans
            )
        return FilePlanner(
            catalog=catalog, settings=settings, options=options, mode=mode, plans=plan.files
        )

    return _open


@pytest.mark.parametrize("date_text", [None, "2025-04-03"], ids=["own-date", "date-option"])
@pytest.mark.parametrize("cleans", [True, False], ids=["clean", "date-only"])
def test_name_matches_the_command_line(open_planner, folder, cleans, date_text):
    """Verify choices on the screen give the names that the same options give without it."""
    planner = open_planner(NAME, mode=Mode.CLEAN, project_name="work")
    config = load_settings(project_name="work").config
    override = parse_date_option(date_text or "2024-02-01", config=config)
    expected = clean_name(
        stem=NAME.removesuffix(".pdf"),
        suffix=".pdf",
        config=config,
        override_date=override,
        date_only=not cleans,
    )

    change = planner.plan(0, FileChoices(cleans=cleans, date=override))

    assert change.decision.name == f"{expected.stem}{expected.suffix}"
    assert change.decision.folder == folder
    assert change.plan.date is not None
    assert change.plan.date.source is DateSource.PERSON


@pytest.mark.parametrize(
    ("mode", "choices", "expected"),
    [
        (Mode.PROCESS, FileChoices(), NAME),
        (Mode.PROCESS, FileChoices(cleans=True), "Budget_report.pdf"),
        (Mode.PROCESS, FileChoices(date=NoDate.NO_DATE), "Budget_report!.pdf"),
        (Mode.PROCESS, FileChoices(date=APRIL_3), "2025-04-03_Budget_report!.pdf"),
        (Mode.PROCESS, FileChoices(typed_name="my own.pdf"), "my own.pdf"),
        (Mode.CLEAN, FileChoices(), "Budget_report.pdf"),
        (Mode.CLEAN, FileChoices(cleans=False), NAME),
        (Mode.SORT, FileChoices(project_name="home"), NAME),
        (Mode.SORT, FileChoices(project_name="home", cleans=True), "budget-report.pdf"),
        (Mode.PROCESS, FileChoices(project_name="home"), "budget-report.pdf"),
        (Mode.PROCESS, FileChoices(project_name="home", cleans=False), NAME),
    ],
)
def test_choices_give_the_name(open_planner, mode, choices, expected):
    """Verify each choice changes only its own part of the name."""
    change = open_planner(NAME, mode=mode).plan(0, choices)

    assert change.decision.name == expected


def test_untouched_file_stays_until_somebody_asks(open_planner, folder):
    """Verify a file with no project and no choice is left, and still offers its clean name."""
    planner = open_planner(NAME)

    untouched = planner.plan(0, FileChoices())
    cleaned = planner.plan(0, FileChoices(cleans=True))

    assert untouched.decision.left is LeftReason.NO_PROJECT
    assert untouched.plan.suggested_name == cleaned.decision.name
    assert cleaned.decision.left is None
    assert cleaned.decision.folder == folder


def test_date_option_leaves_an_untouched_file_alone(open_planner):
    """Verify `--date` changes a file without a project only once a person cleans it."""
    planner = open_planner(NAME, project_name="work", date="2025-04-03")
    work = FileChoices(project_name="work")

    assert planner.plan(0, FileChoices()).decision.name == NAME
    assert planner.plan(0, work).decision.name == "2025-04-03_budget_report.pdf"
    with pytest.raises(UnusableSettingsError):
        # Only the project says how to write a date
        planner.plan(0, FileChoices(cleans=True))
    assert planner.plan(0, FileChoices(date=APRIL_3)).decision.name.startswith("2025-04-03")


def test_turning_cleaning_off_keeps_the_date_from_the_command(open_planner):
    """Verify the date a person asked for on the command line stays in the name."""
    planner = open_planner(NAME, mode=Mode.CLEAN, project_name="work", date="2025-04-03")

    change = planner.plan(0, FileChoices(cleans=False))

    assert change.decision.name == "2025-04-03_Budget_report!.pdf"


def test_date_only_starts_with_cleaning_off(open_planner):
    """Verify `--date-only` keeps the words of a file until a person cleans it."""
    planner = open_planner(NAME, mode=Mode.CLEAN, project_name="work", date_only=True)

    assert planner.plan(0, FileChoices()).decision.name == "2024-02-01_Budget_report!.pdf"
    assert planner.plan(0, FileChoices(cleans=True)).decision.name == "2024-02-01_budget_report.pdf"


def test_name_choices_never_change_the_matches(open_planner):
    """Verify the folders of a file depend on its project alone."""
    planner = open_planner(NAME)
    choices = FileChoices(project_name="home")

    folders = [
        planner.plan(0, changed).plan.folders
        for changed in (
            choices,
            replace(choices, cleans=False),
            replace(choices, date=APRIL_3),
            replace(choices, typed_name="zzz.pdf"),
        )
    ]

    assert folders[0]
    assert folders == [folders[0]] * 4


def test_chosen_date_in_a_typed_name_follows_the_project(open_planner):
    """Verify each project writes the date its own way and leaves the typed words alone."""
    planner = open_planner(NAME)
    choices = FileChoices(typed_name="my own.PDF", date=APRIL_3)

    names = {
        name: planner.plan(0, replace(choices, project_name=name)).decision.name
        for name in ("home", "work")
    }

    assert names == {"home": "2025-04-03-my own.PDF", "work": "2025-04-03_my own.PDF"}


def test_file_without_a_match_starts_unchanged_and_can_be_cleaned(
    open_planner, folder, project_roots
):
    """Verify a file that no folder matches changes only once a person asks."""
    planner = open_planner(UNMATCHED)
    choices = FileChoices(project_name="home")
    budget = project_roots["home"] / "Budget"

    waiting = planner.plan(0, choices)
    cleaned = planner.plan(0, replace(choices, cleans=True))
    filed = planner.plan(0, replace(choices, folder=budget, found_folders=(budget,)))
    staying = planner.plan(0, replace(choices, folder=folder, found_folders=(budget,)))

    assert waiting.decision.left is LeftReason.NO_FOLDER
    assert waiting.decision.name == UNMATCHED
    assert (cleaned.decision.name, cleaned.decision.folder) == ("zzz-qqq.pdf", folder)
    assert (filed.decision.name, filed.decision.folder) == ("zzz-qqq.pdf", budget)
    assert (staying.decision.name, staying.decision.folder) == ("zzz-qqq.pdf", folder)


def test_clean_keeps_the_clean_name_when_no_folder_matches(open_planner, folder):
    """Verify choosing a project never undoes the cleaning a run of `clean` starts with."""
    planner = open_planner(UNMATCHED, mode=Mode.CLEAN)

    decision = planner.plan(0, FileChoices(project_name="home")).decision

    assert (decision.name, decision.folder, decision.left) == ("zzz-qqq.pdf", folder, None)


@pytest.mark.parametrize(
    ("mode", "expected", "keeps_backup"),
    [(Mode.CLEAN, "budget-report.pdf", False), (Mode.PROCESS, "Budget_report.pdf", True)],
)
def test_file_without_a_project_uses_the_right_settings(open_planner, mode, expected, keeps_backup):
    """Verify `clean --project` keeps that project's settings, and a sorting run does not."""
    planner = open_planner(NAME, mode=mode, project_name="home")

    plan = planner.plan(0, FileChoices(cleans=True)).plan

    assert (plan.name, plan.keep_backup) == (expected, keeps_backup)


def test_skipped_file_keeps_its_choices(open_planner):
    """Verify a skipped file is left, and comes back with the name it had."""
    planner = open_planner(NAME)
    choices = FileChoices(cleans=True, is_skipped=True)

    skipped = planner.plan(0, choices)

    assert skipped.decision.left is LeftReason.SKIPPED
    assert (
        planner.plan(0, replace(choices, is_skipped=False)).decision.name == skipped.decision.name
    )


def test_failed_plan_is_tried_again(open_planner, folder):
    """Verify a file that could not be read can be planned once it is back."""
    planner = open_planner(NAME, project_name="work", mode=Mode.CLEAN)
    undated = folder / "undated.pdf"
    undated.touch()
    planner = open_planner("undated.pdf", mode=Mode.PROCESS, project_name="work")
    undated.unlink()

    with pytest.raises(OSError, match="No such file"):
        planner.plan(0, FileChoices(project_name="work"))
    undated.touch()

    assert planner.plan(0, FileChoices(project_name="work")).decision.name.endswith("undated.pdf")
