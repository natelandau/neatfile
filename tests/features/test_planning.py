"""Tests for planning a run."""

from dataclasses import replace
from pathlib import Path

import pytest

from neatfile.config import Config, RunOptions
from neatfile.constants import FolderType, Mode, ProjectType, Separator, TransformCase
from neatfile.features import (
    build_run_plan,
    build_unassigned_plan,
    resolve_files,
    sorting,
    starting_decisions,
)
from neatfile.models import Decision, FilePlan, Folder, LeftReason, MatchResult, Project, RunPlan


@pytest.fixture
def sort_folders(tmp_path: Path) -> tuple[Project, tuple[Folder, Folder, Folder]]:
    """Create three folders to sort into.

    Returns:
        tuple: The project and its three folders.
    """
    root = tmp_path / "sorted"
    folders = []
    for name in ("alpha", "beta", "gamma"):
        (root / name).mkdir(parents=True)
        folders.append(Folder(path=root / name, folder_type=FolderType.OTHER, strip_stopwords=True))
    project = Project(
        name="sorted",
        path=root,
        depth=1,
        project_type=ProjectType.FOLDER,
        strip_stopwords=True,
    )
    return project, (folders[0], folders[1], folders[2])


def _folder_project(tmp_path: Path, *, folders: tuple[str, ...] = ("alpha",)) -> Project:
    """Build a project over `tmp_path / "sorted"` with the given folders.

    Returns:
        Project: The project.
    """
    root = tmp_path / "sorted"
    for folder in folders:
        (root / folder).mkdir(parents=True, exist_ok=True)
    return Project(
        name="sorted", path=root, depth=1, project_type=ProjectType.FOLDER, strip_stopwords=True
    )


@pytest.fixture
def incoming(tmp_path: Path) -> Path:
    """Create one file to sort.

    Returns:
        Path: The file.
    """
    file = tmp_path / "originals" / "The Tax Return.txt"
    file.touch()
    return file


def _plan_sort(
    scores: tuple[float, ...],
    *,
    folders: tuple[Folder, Folder, Folder],
    project: Project,
    file: Path,
    config: Config,
    monkeypatch: pytest.MonkeyPatch,
    mode: Mode = Mode.SORT,
) -> RunPlan:
    """Plan a sort run where the matcher returns the given scores for the folders in order.

    Returns:
        RunPlan: The plan.
    """
    matches = [
        MatchResult(folder, score, {"tax"}) for folder, score in zip(folders, scores, strict=False)
    ]
    monkeypatch.setattr(sorting, "_find_matching_folders", lambda **_: matches)
    return build_run_plan(
        mode=mode, config=config, options=RunOptions(files=(file,)), project=project
    )


@pytest.mark.parametrize(
    ("scores", "tied_count"),
    [
        pytest.param((0.90, 0.895, 0.80), 2, id="two-within-margin"),
        pytest.param((0.90, 0.895, 0.891), 3, id="three-within-margin"),
        pytest.param((0.967, 0.933), 0, id="clear-best"),
        pytest.param((0.91, 0.90), 2, id="exactly-at-margin"),
    ],
)
def test_tied_folders_are_counted(
    scores, tied_count, sort_folders, incoming, default_config, monkeypatch
):
    """Verify folders within the margin of the best score count as a tie."""
    project, folders = sort_folders

    plan = _plan_sort(
        scores,
        folders=folders,
        project=project,
        file=incoming,
        config=default_config,
        monkeypatch=monkeypatch,
    )

    assert plan.files[0].tied_count == tied_count
    assert len(plan.files[0].folders) == len(scores)


def test_file_already_in_a_tied_folder_stays(sort_folders, default_config, monkeypatch, tmp_path):
    """Verify a file already in one of the tied folders lists that folder first and has no tie."""
    project, folders = sort_folders
    file = folders[1].path / "The Tax Return.txt"
    file.touch()

    plan = _plan_sort(
        (0.90, 0.895, 0.80),
        folders=folders,
        project=project,
        file=file,
        config=default_config,
        monkeypatch=monkeypatch,
    )

    file_plan = plan.files[0]
    assert file_plan.folders[0].path == file_plan.source.parent
    assert file_plan.tied_count == 0


def test_unmatched_file_keeps_its_name(sort_folders, incoming, default_config, monkeypatch):
    """Verify a file no folder matches is planned with its cleaned name and left in place."""
    project, folders = sort_folders
    plan = _plan_sort(
        (),
        folders=folders,
        project=project,
        file=incoming,
        config=replace(default_config, date_format=""),
        monkeypatch=monkeypatch,
        mode=Mode.PROCESS,
    )

    file_plan = plan.files[0]
    (decision,) = starting_decisions(plan, attended=True)

    assert file_plan.needs_folder
    assert file_plan.name != incoming.name
    assert decision.left == LeftReason.NO_FOLDER
    assert decision.name == incoming.name
    assert decision.folder == file_plan.source.parent


def test_attended_and_unattended_decisions_differ_on_ties(
    sort_folders, incoming, default_config, monkeypatch
):
    """Verify a tie is left when unattended and goes to the best folder when attended."""
    project, folders = sort_folders
    plan = _plan_sort(
        (0.90, 0.895),
        folders=folders,
        project=project,
        file=incoming,
        config=default_config,
        monkeypatch=monkeypatch,
    )

    (unattended,) = starting_decisions(plan, attended=False)
    (attended,) = starting_decisions(plan, attended=True)

    assert unattended.left == LeftReason.FOLDERS_TIED
    assert attended.left is None
    assert attended.folder == plan.files[0].folders[0].path


def test_sort_keeps_the_current_name(sort_folders, incoming, default_config, monkeypatch):
    """Verify a run that does not clean plans the current name with no date or removed words."""
    project, folders = sort_folders
    plan = _plan_sort(
        (0.9,),
        folders=folders,
        project=project,
        file=incoming,
        config=default_config,
        monkeypatch=monkeypatch,
    )

    file_plan = plan.files[0]
    assert file_plan.name == incoming.name
    assert file_plan.date is None
    assert file_plan.removed_words == ()
    assert not plan.cleans


def test_same_file_reached_twice_is_planned_once(tmp_path, default_config):
    """Verify a file named directly, through its folder, and through a link is planned once."""
    folder = tmp_path / "docs"
    folder.mkdir()
    file = folder / "Quarterly Report.txt"
    file.touch()
    link = tmp_path / "docs_link"
    link.symlink_to(folder)
    roundabout = folder / ".." / "docs" / file.name
    through_link = link / file.name

    plan = build_run_plan(
        mode=Mode.CLEAN,
        config=default_config,
        options=RunOptions(files=(folder, file, link, roundabout, through_link)),
        project=None,
    )

    assert [planned.source for planned in plan.files] == [file.parent.resolve() / file.name]


def test_folder_choice_path_is_resolved_for_a_linked_project(tmp_path, default_config, monkeypatch):
    """Verify a project reached through a symbolic link offers folders by their real path."""
    real_root = tmp_path / "real_sorted"
    (real_root / "alpha").mkdir(parents=True)
    link_root = tmp_path / "linked_sorted"
    link_root.symlink_to(real_root)
    project = Project(
        name="sorted",
        path=link_root,
        depth=1,
        project_type=ProjectType.FOLDER,
        strip_stopwords=True,
    )
    folder = Folder(path=link_root / "alpha", folder_type=FolderType.OTHER, strip_stopwords=True)
    monkeypatch.setattr(
        sorting, "_find_matching_folders", lambda **_: [MatchResult(folder, 0.9, {"tax"})]
    )
    file = tmp_path / "originals" / "The Tax Return.txt"
    file.touch()

    plan = build_run_plan(
        mode=Mode.SORT, config=default_config, options=RunOptions(files=(file,)), project=project
    )

    assert [choice.path for choice in plan.files[0].folders] == [(real_root / "alpha").resolve()]


def test_file_in_its_folder_through_a_link_is_not_moved(tmp_path, default_config, monkeypatch):
    """Verify a file already in its matching folder stays when both are reached through a link."""
    real_root = tmp_path / "real_sorted"
    (real_root / "alpha").mkdir(parents=True)
    link_root = tmp_path / "linked_sorted"
    link_root.symlink_to(real_root)
    folder = Folder(path=link_root / "alpha", folder_type=FolderType.OTHER, strip_stopwords=True)
    monkeypatch.setattr(
        sorting, "_find_matching_folders", lambda **_: [MatchResult(folder, 0.9, {"tax"})]
    )
    file = link_root / "alpha" / "tax.txt"
    file.touch()

    plan = build_run_plan(
        mode=Mode.SORT,
        config=default_config,
        options=RunOptions(files=(file,)),
        project=_folder_project(tmp_path),
    )
    (resolved,) = resolve_files(plan.files, starting_decisions(plan, attended=False))

    assert not resolved.changes


def test_johnny_decimal_number_gives_one_perfect_choice(tmp_path, default_config):
    """Verify a Johnny Decimal number among the terms picks that folder alone with a score of 1.0."""
    root = tmp_path / "jd"
    (root / "10-19 Money" / "11 Taxes").mkdir(parents=True)
    (root / "10-19 Money" / "12 Banking").mkdir(parents=True)
    project = Project(
        name="jd", path=root, depth=3, project_type=ProjectType.JD, strip_stopwords=True
    )
    file = tmp_path / "originals" / "The Tax Return.txt"
    file.touch()

    plan = build_run_plan(
        mode=Mode.SORT,
        config=replace(default_config, user_terms=("11",)),
        options=RunOptions(files=(file,)),
        project=project,
    )

    (choice,) = plan.files[0].folders
    assert choice.path == (root / "10-19 Money" / "11 Taxes").resolve()
    assert choice.score == 1.0
    assert choice.matched_terms == ("11",)


def test_planning_changes_nothing_on_disk(tmp_path, default_config):
    """Verify planning leaves every file and folder as it was."""
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "Quarterly Report.txt").touch()
    (folder / "other_file.txt").touch()
    before = sorted(tmp_path.rglob("*"))

    build_run_plan(
        mode=Mode.CLEAN,
        config=default_config,
        options=RunOptions(files=(folder,)),
        project=None,
    )

    assert sorted(tmp_path.rglob("*")) == before


def test_missing_path_is_reported_without_exiting(tmp_path, default_config):
    """Verify a missing path ends up in the plan instead of stopping the run."""
    missing = tmp_path / "nowhere.txt"

    plan = build_run_plan(
        mode=Mode.CLEAN,
        config=default_config,
        options=RunOptions(files=(missing,)),
        project=None,
    )

    assert plan.files == ()
    assert plan.not_found == (missing,)


def test_date_text_is_the_date_written_in_the_planned_name(tmp_path, default_config):
    """Verify cleaning runs record the formatted date and sort-only runs the date found in the name."""
    file = tmp_path / "originals" / "tax 2024-02-01.pdf"
    file.touch()
    plain = tmp_path / "originals" / "notes.pdf"
    plain.touch()

    config = replace(default_config, date_format="%Y-%m-%d")

    def plan_of(mode: Mode, path: Path, project: Project | None = None) -> FilePlan:
        return build_run_plan(
            mode=mode, config=config, options=RunOptions(files=(path,)), project=project
        ).files[0]

    sorted_only = plan_of(Mode.SORT, file, _folder_project(tmp_path))
    cleaned = plan_of(Mode.CLEAN, file)

    assert cleaned.date is not None
    assert cleaned.date_text == cleaned.date.text
    assert sorted_only.date is None
    assert sorted_only.date_text == "2024-02-01"
    assert plan_of(Mode.SORT, plain, _folder_project(tmp_path)).date_text == ""


def test_sort_only_clash_keeps_the_date_last(tmp_path, default_config, monkeypatch):
    """Verify a sorted file that clashes gets its number before the date in its name."""
    root = tmp_path / "sorted"
    (root / "alpha").mkdir(parents=True)
    project = Project(
        name="sorted", path=root, depth=1, project_type=ProjectType.FOLDER, strip_stopwords=True
    )
    folder = Folder(path=root / "alpha", folder_type=FolderType.OTHER, strip_stopwords=True)
    monkeypatch.setattr(
        sorting, "_find_matching_folders", lambda **_: [MatchResult(folder, 0.9, {"tax"})]
    )
    (tmp_path / "other").mkdir()
    files = (
        tmp_path / "originals" / "tax_2024-02-01.pdf",
        tmp_path / "other" / "tax_2024-02-01.pdf",
    )
    for file in files:
        file.touch()

    plan = build_run_plan(
        mode=Mode.SORT, config=default_config, options=RunOptions(files=files), project=project
    )
    resolved = resolve_files(plan.files, starting_decisions(plan, attended=True))

    assert sorted(file.destination.name for file in resolved) == [
        "tax_2024-02-01.pdf",
        "tax_2_2024-02-01.pdf",
    ]


def test_unassigned_files_are_left_untouched(incoming, default_config):
    """Verify a file without a project keeps its name and folder until somebody chooses one."""
    plan = build_unassigned_plan(
        config=default_config, options=RunOptions(files=(incoming,)), cleans=True
    )

    (decision,) = starting_decisions(plan, attended=True)

    assert decision == Decision(
        name=incoming.name, folder=incoming.resolve().parent, left=LeftReason.NO_PROJECT
    )
    assert plan.files[0].needs_project


@pytest.mark.parametrize(
    ("cleans", "options", "expected"),
    [
        (True, {}, "invoice.txt"),
        (False, {}, ""),
        # Without a date format, a clean name with this date cannot be made
        (True, {"date": "2024-02-01"}, ""),
    ],
    ids=["process", "sort", "no-date-format"],
)
def test_unassigned_files_carry_a_suggested_clean_name(
    tmp_path, default_config, cleans, options, expected
):
    """Verify a person can see the clean name before asking for it, when there is one."""
    file = tmp_path / "invoice  2024-02-01.txt"
    file.touch()

    plan = build_unassigned_plan(
        config=default_config, options=RunOptions(files=(file,), **options), cleans=cleans
    )

    assert plan.files[0].suggested_name == expected


def _plan_into(
    name: str, *, folders: tuple[str, ...], mode: Mode, config: Config, tmp_path: Path
) -> FilePlan:
    """Plan one file against real folders with the similarity model.

    Returns:
        FilePlan: The plan of the file.
    """
    project = _folder_project(tmp_path, folders=folders)
    file = tmp_path / "originals" / name
    file.touch()
    return build_run_plan(
        mode=mode, config=config, options=RunOptions(files=(file,)), project=project
    ).files[0]


@pytest.mark.parametrize(
    ("name", "mode", "settings", "best"),
    [
        pytest.param(
            "quarterly budget report.pdf",
            Mode.PROCESS,
            {"transform_case": TransformCase.CAMELCASE},
            "Budget Reports",
            id="camelcase-setting",
        ),
        pytest.param(
            "quarterly budget report.pdf",
            Mode.PROCESS,
            {"separator": Separator.NONE},
            "Budget Reports",
            id="no-separator",
        ),
        pytest.param(
            "quarterlyBudgetReport.pdf",
            Mode.PROCESS,
            {"transform_case": TransformCase.LOWER},
            "Budget Reports",
            id="arrives-joined",
        ),
        pytest.param(
            "quarterlyBudgetReport.pdf", Mode.SORT, {}, "Budget Reports", id="sort-keeps-the-name"
        ),
        pytest.param("YouTube upload.pdf", Mode.SORT, {}, "YouTube", id="folder-in-one-word"),
        pytest.param(
            "statement 2024-03-01.pdf",
            Mode.PROCESS,
            {"date_format": "%Y-%m-%d", "transform_case": TransformCase.CAMELCASE},
            "2024",
            id="year-folder",
        ),
    ],
)
def test_joined_words_match_folders(name, mode, settings, best, default_config, tmp_path):
    """Verify a file finds its folder however its words are joined."""
    plan = _plan_into(
        name,
        folders=("Budget Reports", "YouTube", "2024", "Recipes"),
        mode=mode,
        config=replace(default_config, **settings),
        tmp_path=tmp_path,
    )

    assert [folder.path.name for folder in plan.folders][:1] == [best]


@pytest.mark.parametrize(
    ("name", "folder"),
    [
        pytest.param("dentist bill March 2024.pdf", "March", id="removed-date"),
        pytest.param("the of.txt", "Budget Reports", id="filler-words"),
        pytest.param("TheOf.txt", "Budget Reports", id="joined-filler-words"),
    ],
)
def test_words_that_say_nothing_match_no_folder(name, folder, default_config, tmp_path):
    """Verify a removed date and filler words cannot choose a folder."""
    plan = _plan_into(
        name, folders=(folder,), mode=Mode.PROCESS, config=default_config, tmp_path=tmp_path
    )

    assert plan.folders == ()


def test_term_alone_is_no_perfect_match_for_joined_filler_words(default_config, tmp_path):
    """Verify a name that splits into filler words counts against the score of a term."""
    plan = _plan_into(
        "TheOf.txt",
        folders=("Budget",),
        mode=Mode.PROCESS,
        config=replace(default_config, user_terms=("budget",)),
        tmp_path=tmp_path,
    )

    assert plan.folders[0].score < 1.0


def test_folder_of_a_term_comes_first_for_a_joined_name(default_config, tmp_path):
    """Verify a tie puts the folder that only the term matches before one the joined name matches."""
    plan = _plan_into(
        "acmeInvoice final draft.pdf",
        folders=("Invoices", "Recipes"),
        mode=Mode.SORT,
        config=replace(default_config, user_terms=("recipe",)),
        tmp_path=tmp_path,
    )

    assert plan.tied_count == 2
    assert [folder.path.name for folder in plan.folders] == ["Recipes", "Invoices"]


@pytest.mark.parametrize(
    ("name", "mode", "settings", "folders"),
    [
        pytest.param(
            "QuickBooks export march.csv", Mode.SORT, {}, ("QuickBooks", "Books"), id="joined-name"
        ),
        pytest.param("MyTaxes.pdf", Mode.PROCESS, {}, ("MyTaxes", "Taxes"), id="filler-part"),
        pytest.param("tax returns.pdf", Mode.SORT, {}, ("TaxReturns", "Tax"), id="separate-words"),
        pytest.param(
            "tax returns.pdf",
            Mode.PROCESS,
            {"transform_case": TransformCase.CAMELCASE},
            ("TaxReturns", "Tax"),
            id="camelcase-setting",
        ),
    ],
)
def test_folder_in_one_word_wins_over_its_parts(
    name, mode, settings, folders, default_config, tmp_path
):
    """Verify a folder named for joined words gets the file, not a folder named for one of them."""
    plan = _plan_into(
        name,
        folders=folders,
        mode=mode,
        config=replace(default_config, **settings),
        tmp_path=tmp_path,
    )

    assert plan.tied_count == 0
    assert plan.folders[0].path.name == folders[0]
