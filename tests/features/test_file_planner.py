"""Tests for planning one file from what a person chose for it."""

from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
from datefind import FoundDate

from neatfile.config import ConfigError, RunOptions, load_settings
from neatfile.constants import Mode, Separator, TransformCase
from neatfile.features import FilePlanner, build_run_plan, build_unassigned_plan
from neatfile.features.cleaning import clean_name, parse_date_option
from neatfile.models import ChangedSettings, DateSource, FileChoices, LeftReason, NoDate
from neatfile.projects import UnusableSettingsError, open_project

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


@pytest.mark.parametrize(
    ("settings", "flags"),
    [
        (ChangedSettings(transform_case=TransformCase.UPPER), {"transform_case": "upper"}),
        (ChangedSettings(separator=Separator.PERIOD), {"separator": "period"}),
        (ChangedSettings(date_format="%d.%m.%Y"), {"date_format": "%d.%m.%Y"}),
        (ChangedSettings(user_terms=("taxes",)), {"user_terms": ("taxes",)}),
    ],
    ids=["case", "separator", "date-format", "match-words"],
)
def test_changed_settings_match_the_command_line(
    open_planner, folder, project_roots, settings, flags
):
    """Verify changing an option of a file gives the name and folders that its flag gives."""
    (project_roots["work"] / "Taxes").mkdir()
    planner = open_planner(NAME)
    run_settings = load_settings(project_name="work", cli_overrides=flags)
    expected = build_run_plan(
        mode=Mode.PROCESS,
        config=run_settings.config,
        options=RunOptions(files=(folder / NAME,)),
        project=open_project(run_settings),
    ).files[0]

    plan = planner.plan(0, FileChoices(project_name="work", settings=settings)).plan

    assert (plan.name, plan.folders) == (expected.name, expected.folders)


@pytest.mark.parametrize(
    "settings",
    [
        ChangedSettings(transform_case=TransformCase.CAMELCASE),
        ChangedSettings(separator=Separator.NONE),
        ChangedSettings(date_format=""),
    ],
)
def test_name_settings_keep_the_folders(open_planner, settings):
    """Verify only a project or match words change the folders of a file."""
    planner = open_planner(NAME)
    choices = FileChoices(project_name="home")

    changed = planner.plan(0, replace(choices, settings=settings)).plan

    assert changed.folders
    assert changed.folders == planner.plan(0, choices).plan.folders


def test_changed_setting_stays_when_the_project_changes(open_planner):
    """Verify a setting a person chose counts as chosen, also when it equals the default."""
    planner = open_planner(NAME)
    choices = FileChoices(project_name="home", settings=ChangedSettings(separator=Separator.DASH))

    assert planner.plan(0, choices).decision.name == "budget-report.pdf"
    moved = planner.plan(0, replace(choices, project_name="work"))
    assert moved.decision.name == "2024-02-01-budget-report.pdf"


def test_match_words_match_only_that_file_again(open_planner):
    """Verify the words of one file leave the plan of every other file alone."""
    planner = open_planner(NAME, UNMATCHED)
    choices = FileChoices(project_name="home")
    other = planner.plan(1, choices).plan

    changed = planner.plan(
        0, replace(choices, settings=ChangedSettings(user_terms=("budget",)))
    ).plan

    assert changed.folders
    assert planner.plan(1, choices).plan is other


@pytest.mark.parametrize(
    ("date", "expected"),
    [(None, "budget_report.pdf"), (APRIL_3, "2025-04-03_budget_report.pdf")],
    ids=["default-date", "chosen-date"],
)
def test_empty_date_format_adds_only_a_chosen_date(open_planner, date, expected):
    """Verify a file without a date format gets a date only when a person chooses one."""
    planner = open_planner(NAME)
    choices = FileChoices(project_name="work", date=date, settings=ChangedSettings(date_format=""))

    assert planner.plan(0, choices).decision.name == expected


@pytest.mark.parametrize("project_name", [None, "work"])
def test_empty_date_format_is_refused_with_a_date_option(open_planner, project_name):
    """Verify `--date` never silently does nothing for a file."""
    planner = open_planner(NAME, date="2025-04-03")

    with pytest.raises(UnusableSettingsError):
        planner.plan(
            0, FileChoices(project_name=project_name, settings=ChangedSettings(date_format=""))
        )


def test_date_format_that_leaves_no_room_for_words_is_refused(open_planner, capsys):
    """Verify a person hears why a long date format is not used, instead of keeping the old name."""
    planner = open_planner(NAME)

    with pytest.raises(UnusableSettingsError):
        planner.plan(0, FileChoices(cleans=True, settings=ChangedSettings(date_format="%Y" * 60)))

    assert capsys.readouterr().err == ""


def test_date_format_that_the_system_cannot_write_is_refused(open_planner, mocker):
    """Verify a format such as `%Q` on Windows is reported and never stops the program."""
    planner = open_planner(NAME)
    sample = mocker.patch("neatfile.config._SAMPLE_DATE", autospec=True)
    sample.strftime.side_effect = ValueError("Invalid format string")

    with pytest.raises(UnusableSettingsError):
        planner.plan(0, FileChoices(cleans=True, settings=ChangedSettings(date_format="%Q")))
    with pytest.raises(ConfigError, match="date_format"):
        load_settings(cli_overrides={"date_format": "%Q"})


def test_date_format_that_cannot_read_the_date_option_is_refused(open_planner):
    """Verify `--date` stays in effect when only the old date format could read its digits."""
    planner = open_planner(NAME, date="051224")
    choices = FileChoices(cleans=True, settings=ChangedSettings(date_format="%m%d%y"))
    assert planner.plan(0, choices).decision.name == "051224_Budget_report.pdf"

    with pytest.raises(UnusableSettingsError, match="051224"):
        planner.plan(0, replace(choices, settings=ChangedSettings(date_format="%Y-%m-%d")))


def test_date_format_of_one_file_makes_the_date_option_usable(open_planner):
    """Verify a file without a date format can use `--date` once it has one."""
    planner = open_planner(NAME, date="2025-04-03")
    choices = FileChoices(cleans=True, settings=ChangedSettings(date_format="%Y"))

    assert planner.plan(0, choices).decision.name == "2025_Budget_report.pdf"


@pytest.mark.parametrize(
    ("project_name", "name"), [(None, NAME), ("home", NAME), ("home", UNMATCHED)]
)
def test_backup_follows_the_changed_setting(open_planner, project_name, name):
    """Verify a person decides for each file whether a replaced file is backed up."""
    planner = open_planner(name)

    kept = [
        planner.plan(
            0,
            FileChoices(
                project_name=project_name, settings=ChangedSettings(overwrite_existing=overwrites)
            ),
        ).plan.keep_backup
        for overwrites in (True, False)
    ]

    assert kept == [False, True]


@pytest.mark.parametrize(
    ("project_name", "name"), [(None, NAME), ("home", UNMATCHED)], ids=["no-project", "no-folder"]
)
def test_untouched_file_offers_the_name_that_cleaning_gives(open_planner, project_name, name):
    """Verify changed settings alone rename nothing, and show in the name on offer."""
    planner = open_planner(name)
    choices = FileChoices(
        project_name=project_name, settings=ChangedSettings(separator=Separator.PERIOD)
    )

    untouched = planner.plan(0, choices)
    cleaned = planner.plan(0, replace(choices, cleans=True))

    assert untouched.decision.name == name
    assert untouched.decision.left in {LeftReason.NO_PROJECT, LeftReason.NO_FOLDER}
    assert untouched.plan.suggested_name == cleaned.decision.name
    assert "." in cleaned.decision.name.removesuffix(".pdf")


def test_setting_source_names_the_project_until_a_person_changes_it(open_planner):
    """Verify a value a person chose no longer counts as coming from the settings."""
    planner = open_planner(NAME)
    choices = FileChoices(project_name="work")

    source = planner.setting_source("separator", choices=choices)
    changed = replace(choices, settings=ChangedSettings(separator=Separator.DASH))

    assert source is not None
    assert source.project_name == "work"
    assert planner.setting_source("separator", choices=changed) is None
