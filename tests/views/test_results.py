"""Tests for the result and dry-run trees."""

import io
import re
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from rich.cells import cell_len
from rich.console import Console

from neatfile.constants import ProjectType
from neatfile.features.applying import NOT_FOUND_REASON
from neatfile.models import (
    ChangedFile,
    DateSource,
    Decision,
    FailedFile,
    FilePlan,
    FolderChoice,
    LeftReason,
    PlannedDate,
    Project,
    ResolvedFile,
    RunPlan,
    RunResult,
)
from neatfile.views.result_trees import ReportKind
from neatfile.views.results import (
    CLEANED_COUNT_LABEL,
    CLEANED_LABEL,
    LEFT_REASON_MESSAGES,
    NAME_UNCHANGED_MESSAGE,
    PUT_BACK_HINT,
    UNDO_HINT,
    ChangeExplainer,
    print_result,
    reason_lines,
)

LINK_PATTERN = re.compile(r"\x1b\]8;[^;]*;(?P<uri>[^\x1b]+)\x1b\\(?P<text>.*?)\x1b\]8;;\x1b\\")
STYLE_PATTERN = re.compile(r"\x1b\[[0-9;]*m")


def _resolved(
    source: Path,
    destination: Path,
    *,
    left: LeftReason | None = None,
    folders: tuple[Path, ...] = (),
    planned_date: PlannedDate | None = None,
    removed_words: tuple[str, ...] = (),
) -> ResolvedFile:
    plan = FilePlan(
        source=source,
        name=destination.name,
        separator="_",
        date=planned_date,
        date_text="",
        removed_words=removed_words,
        folders=tuple(FolderChoice(path=path, score=0.9, matched_terms=()) for path in folders),
        tied_count=len(folders),
        needs_folder=left is LeftReason.NO_FOLDER,
    )
    return ResolvedFile(
        plan=plan,
        decision=Decision(name=destination.name, folder=destination.parent, left=left),
        destination=source if left else destination,
        numbered_from=None,
        replaces_existing=False,
    )


def _changed(*files: ResolvedFile) -> RunResult:
    return RunResult(
        changed=tuple(ChangedFile(file=file, backup=None, replaced=False) for file in files),
        left=(),
        failed=(),
    )


def _with_backup(file: ResolvedFile, *, keep_backup: bool) -> ResolvedFile:
    """Return the file with another rule for what it replaces."""
    return replace(file, plan=replace(file.plan, keep_backup=keep_backup))


def _in_project(
    result: RunResult, *, project: Project | None, keep_backup: bool = True
) -> RunResult:
    """Return the result with every file matched to one project."""

    def assign(file: ResolvedFile) -> ResolvedFile:
        return replace(file, plan=replace(file.plan, project=project, keep_backup=keep_backup))

    return replace(
        result,
        changed=tuple(replace(change, file=assign(change.file)) for change in result.changed),
        left=tuple(assign(file) for file in result.left),
    )


def _render(
    result: RunResult,
    *,
    width: int = 100,
    project: Project | None = None,
    cleans: bool = True,
    file_count: int = 1,
    kind: ReportKind = ReportKind.DONE,
    keep_backup: bool = True,
    explain: ChangeExplainer | None = None,
    show_changed: bool = True,
    encoding: str = "utf-8",
    links: bool = False,
    sorts: bool = False,
) -> str:
    """Print a result to a console of the given width and return what it wrote.

    Files keep the projects they have when `sorts` is given instead of `project`.
    """
    if not sorts:
        result = _in_project(result, project=project, keep_backup=keep_backup)
    files = (*(change.file.plan for change in result.changed), *(left.plan for left in result.left))
    if not files:
        files = tuple(
            _resolved(Path(f"/x/{number}"), Path(f"/x/{number}")).plan
            for number in range(file_count)
        )
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding=encoding, newline="\n")
    console = Console(
        file=stream, width=width, force_terminal=links, color_system="standard" if links else None
    )
    print_result(
        result,
        plan=RunPlan(
            files=files,
            not_found=(),
            ignored_count=0,
            sorts=sorts or project is not None,
            cleans=cleans,
        ),
        console=console,
        kind=kind,
        explain=None if explain is None else lambda _: explain,
        show_changed=show_changed,
    )
    stream.flush()
    return buffer.getvalue().decode(encoding)


def _joined(output: str) -> str:
    """Remove whitespace and tree guides, so a wrapped name reads as one piece."""
    return re.sub(r"[\s│├└─|`+-]", "", output)


def _links(output: str) -> dict[str, str]:
    """Map each linked text to the address it opens."""
    plain = STYLE_PATTERN.sub("", output)
    return {match["text"]: match["uri"] for match in LINK_PATTERN.finditer(plain)}


@pytest.fixture
def project(tmp_path) -> Project:
    """Return a project named work, rooted at the resolved temporary project folder."""
    return Project(
        name="work",
        path=tmp_path.resolve() / "project",
        depth=3,
        project_type=ProjectType.FOLDER,
        strip_stopwords=False,
    )


@pytest.mark.parametrize("width", [40, 80, 200])
def test_every_file_and_full_new_name_is_printed(tmp_path, width):
    """Verify a long run lists each file with its whole new name, and no line exceeds the width."""
    files = [
        _resolved(
            tmp_path / f"Old Quarterly Name number {number}.PDF",
            tmp_path / f"2024_01_{number:02}_a_rather_long_quarterly_report_name_報告書.pdf",
        )
        for number in range(60)
    ]

    output = _render(_changed(*files), width=width)

    joined = _joined(output)
    assert all(file.destination.name in joined for file in files)
    console = Console(width=width)
    assert max(console.measure(line).maximum for line in output.splitlines()) <= width


@pytest.mark.parametrize("kind", [ReportKind.DONE, ReportKind.DRY_RUN])
def test_links_open_the_current_path(tmp_path, project, kind):
    """Verify links open a file where it is now, and a planned name that does not exist has none."""
    folder = project.path / "Taxes"
    file = _resolved(tmp_path / "Old.PDF", folder / "new.pdf")

    links = _links(_render(_changed(file), project=project, kind=kind, links=True))

    if kind.is_prediction:
        assert links["Old.PDF"] == file.plan.source.as_uri()
        assert "new.pdf" not in links
    else:
        assert links["new.pdf"] == file.destination.as_uri()
        assert file.plan.source.as_uri() not in links.values()
    assert links["Taxes/"] == folder.as_uri()


def test_shortened_name_links_to_the_full_path(tmp_path):
    """Verify a name cut to fit still opens the whole path."""
    source = tmp_path / f"{'very long ' * 12}name.PDF"
    file = _resolved(source, tmp_path / "new.pdf")

    output = _render(_changed(file), width=60, kind=ReportKind.DRY_RUN, links=True)

    assert source.name not in output
    assert source.as_uri() in _links(output).values()


def test_folders_show_relative_to_the_project(tmp_path, project):
    """Verify folders read from the project root, with the root shown as the project name."""
    files = [
        _resolved(tmp_path / "a.txt", project.path / "a1.txt"),
        _resolved(tmp_path / "b.txt", project.path / "Finance" / "Budgets" / "b1.txt"),
        _resolved(tmp_path / "c.txt", tmp_path.resolve() / "c1.txt"),
    ]

    lines = [
        line.strip("│├└─ ")
        for line in _render(_changed(*files), project=project, width=500).splitlines()
    ]

    assert "work/" in lines
    assert "Finance/Budgets/" in lines
    assert any(line.endswith(f"{tmp_path.name}/") for line in lines)


def test_clean_groups_files_only_when_they_are_in_different_folders(tmp_path, monkeypatch):
    """Verify one folder is named in the heading, and several get a branch each."""
    monkeypatch.chdir(tmp_path)
    one = _resolved(tmp_path / "in" / "A.txt", tmp_path / "in" / "a.txt")
    other = _resolved(tmp_path / "out" / "B.txt", tmp_path / "out" / "b.txt")

    single = _render(_changed(one))
    several = _render(_changed(one, other))

    assert len(single.splitlines()) == 2
    assert "in" in single.splitlines()[0].split()
    assert {"in/", "out/"} <= set(several.split())


def test_left_and_failed_files_name_a_reason(tmp_path, project, monkeypatch):
    """Verify every file that did not change is listed with why."""
    monkeypatch.chdir(tmp_path)
    folders = (project.path / "Taxes", project.path / "Budgets")
    result = RunResult(
        changed=(),
        left=(
            _resolved(tmp_path / "a.txt", tmp_path / "a.txt", left=LeftReason.NO_FOLDER),
            _resolved(tmp_path / "b.txt", tmp_path / "b.txt", left=LeftReason.SKIPPED),
            _resolved(
                tmp_path / "c.txt",
                folders[0] / "c.txt",
                left=LeftReason.FOLDERS_TIED,
                folders=folders,
            ),
        ),
        failed=(
            FailedFile(path=tmp_path / "d.txt", reason="permission denied"),
            FailedFile(path=tmp_path / "e.txt", reason=NOT_FOUND_REASON, is_missing=True),
        ),
    )

    output = _render(result, project=project)

    lines = output.splitlines()
    for name, reason in [
        ("a.txt", LEFT_REASON_MESSAGES[LeftReason.NO_FOLDER]),
        ("b.txt", LEFT_REASON_MESSAGES[LeftReason.SKIPPED]),
        ("d.txt", "permission denied"),
        ("e.txt", NOT_FOUND_REASON),
    ]:
        assert any(name in line and reason in line for line in lines)
    assert "Taxes/" in output
    assert "Budgets/" in output


def test_tied_file_gets_a_command_that_can_be_pasted(tmp_path, project, monkeypatch):
    """Verify the command for a tied file is one unbroken line with the path quoted."""
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "in" / f"it's {'long ' * 20}budget.pdf"
    file = _resolved(
        source,
        project.path / "Taxes" / "x.pdf",
        left=LeftReason.FOLDERS_TIED,
        folders=(project.path / "Taxes",),
    )

    output = _render(RunResult(changed=(), left=(file,), failed=()), project=project, width=40)

    command = next(line for line in output.splitlines() if "neatfile process" in line)
    assert "-p work" in command
    assert command.endswith("budget.pdf'")


@pytest.mark.parametrize("recorded", [True, False])
def test_undo_hint_only_when_recorded(tmp_path, recorded):
    """Verify undo is offered only when it can reverse something."""
    result = replace(_changed(_resolved(tmp_path / "A.txt", tmp_path / "a.txt")), recorded=recorded)

    assert (UNDO_HINT in _render(result)) is recorded


def test_replaced_file_says_what_happened_to_it(tmp_path):
    """Verify a replaced file is never silent, whether a backup exists or not."""
    file = replace(_resolved(tmp_path / "A.txt", tmp_path / "b.txt"), replaces_existing=True)
    plain = _render(_changed(replace(file, replaces_existing=False)))
    backed_up = RunResult(
        changed=(ChangedFile(file=file, backup=tmp_path / "b.bak", replaced=True),),
        left=(),
        failed=(),
    )

    kept = _render(backed_up)
    overwritten = _render(
        replace(backed_up, changed=(ChangedFile(file=file, backup=None, replaced=True),))
    )

    assert len({plain, kept, overwritten}) == 3


def test_moved_file_that_keeps_its_name_says_so(tmp_path, project):
    """Verify a file that only moves does not repeat its name."""
    file = _resolved(tmp_path / "same.txt", project.path / "Taxes" / "same.txt")

    output = _render(_changed(file), project=project)

    assert NAME_UNCHANGED_MESSAGE in output
    assert output.count("same.txt") == 1


@pytest.mark.parametrize("cleans", [True, False])
def test_nothing_to_change_counts_the_files(tmp_path, project, cleans):
    """Verify a run with nothing to do prints one line with the number of files checked."""
    output = _render(
        RunResult(changed=(), left=(), failed=()),
        project=None if cleans else project,
        cleans=cleans,
        file_count=9,
    )

    assert len(output.splitlines()) == 1
    assert "9" in output


def test_interrupted_run_counts_both_groups(tmp_path):
    """Verify an interrupted run says how many files changed and how many did not, with the way back."""
    result = replace(
        _changed(_resolved(tmp_path / "A.txt", tmp_path / "a.txt")),
        untouched_count=7,
        interrupted=True,
        recorded=True,
    )

    output = _render(result)

    last_line = output.splitlines()[-1]
    assert re.search(r"\b1\b.*\b7\b", last_line)
    assert PUT_BACK_HINT.format(files="it") in last_line


def test_journal_error_prints_after_the_trees(tmp_path):
    """Verify the journal problem follows the changed files, with how many were not touched."""
    result = replace(
        _changed(_resolved(tmp_path / "A.txt", tmp_path / "zzz.txt")),
        journal_error="journal is full",
        untouched_count=7,
    )

    output = _render(result)

    assert output.index("journal is full") > output.index("zzz.txt")
    assert re.search(r"\b7\b", output.partition("journal is full")[2])


def test_changed_files_can_be_left_out(tmp_path):
    """Verify a caller that lists changed files elsewhere still gets the rest of the report."""
    result = replace(
        _changed(_resolved(tmp_path / "A.txt", tmp_path / "zzz.txt")),
        failed=(FailedFile(path=tmp_path / "bad.txt", reason="permission denied"),),
    )

    output = _render(result, show_changed=False)

    assert "zzz.txt" not in output
    assert "bad.txt" in output


@pytest.mark.parametrize("kind", [ReportKind.DONE, ReportKind.DRY_RUN])
def test_notes_survive_when_changed_files_are_left_out(tmp_path, kind):
    """Verify a replaced or numbered file gets one line with its path when no tree lists it."""
    plain = _resolved(tmp_path / "A.txt", tmp_path / "plain.txt")
    replaced = replace(
        _resolved(tmp_path / "B.txt", tmp_path / "replaced.txt"), replaces_existing=True
    )
    numbered = replace(_resolved(tmp_path / "C.txt", tmp_path / "c_2.txt"), numbered_from="c.txt")
    result = RunResult(
        changed=tuple(
            ChangedFile(file=file, backup=None, replaced=file.replaces_existing)
            for file in (plain, replaced, numbered)
        ),
        left=(),
        failed=(),
    )

    lines = _render(result, show_changed=False, kind=kind).splitlines()

    assert len(lines) == 2
    assert str(replaced.destination) in lines[0]
    assert str(numbered.destination) in lines[1]


def test_reported_files_show_their_path_outside_a_terminal(tmp_path, monkeypatch):
    """Verify a log names the folder of each left and failed file, which a terminal links instead."""
    monkeypatch.chdir(tmp_path)
    left = _resolved(tmp_path / "in" / "a", tmp_path / "in" / "a", left=LeftReason.SKIPPED)
    failed = FailedFile(path=tmp_path / "out" / "b", reason="permission denied")
    result = RunResult(changed=(), left=(left,), failed=(failed,))

    logged = _render(result)
    on_terminal = STYLE_PATTERN.sub("", _render(result, links=True))

    assert "in/a " in logged
    assert "out/b " in logged
    assert set(_links(on_terminal)) == {"a", "b"}


def test_explanation_names_the_date_removed_words_and_case(tmp_path):
    """Verify each change is explained with values from the plan and the case setting's source."""
    file = _resolved(
        tmp_path / "The IMG.jpg",
        tmp_path / "2024-06-11_img.jpg",
        planned_date=PlannedDate(
            text="2024-06-11", value=date(2024, 6, 11), source=DateSource.PHOTO
        ),
        removed_words=("The",),
    )

    explained = _render(
        _changed(file), explain=ChangeExplainer(case="lower", case_source="project work")
    )

    for value in ("Jun 11 2024", "The", "lower", "project work"):
        assert value in explained


@pytest.mark.parametrize("encoding", ["utf-8", "ascii"])
def test_unsafe_names_never_reach_the_terminal(tmp_path, project, encoding):
    """Verify control characters and undecodable bytes in any name or reason print as safe text."""
    bad = "a\x1b[2J\n\udcffb"
    tied = _resolved(
        tmp_path / f"{bad}2",
        tmp_path / "x",
        left=LeftReason.FOLDERS_TIED,
        folders=(project.path / bad,),
    )
    result = RunResult(
        changed=(
            ChangedFile(
                file=replace(
                    _resolved(
                        tmp_path / f"{bad}1",
                        project.path / bad / bad,
                        removed_words=(bad,),
                    ),
                    numbered_from=bad,
                ),
                backup=None,
                replaced=True,
            ),
        ),
        left=(tied,),
        failed=(FailedFile(path=tmp_path / bad, reason=f"cannot move {bad}"),),
        journal_error=bad,
    )
    buffer = io.TextIOWrapper(io.BytesIO(), encoding=encoding, errors="backslashreplace")
    console = Console(file=buffer, width=80)

    for kind in (ReportKind.DONE, ReportKind.DRY_RUN):
        print_result(
            _in_project(result, project=project),
            plan=RunPlan(
                files=(tied.plan,), not_found=(), ignored_count=0, sorts=True, cleans=True
            ),
            console=console,
            kind=kind,
            explain=lambda _: ChangeExplainer(case="lower", case_source="CLI flag"),
        )

    buffer.flush()
    assert isinstance(buffer.buffer, io.BytesIO)
    assert b"\x1b" not in buffer.buffer.getvalue()


@pytest.mark.parametrize("keep_backup", [True, False])
def test_every_reason_to_look_closer_is_listed(tmp_path, project, keep_backup):
    """Verify ties, dates with two readings, numbers, and replaced files each give one reason."""
    plain = _resolved(tmp_path / "a.txt", tmp_path / "b.txt")
    unsure = _resolved(
        tmp_path / "a.txt",
        tmp_path / "b.txt",
        folders=(project.path / "Taxes", project.path / "Budgets"),
        planned_date=PlannedDate(
            text="2025-04-03",
            value=date(2025, 4, 3),
            source=DateSource.NAME,
            matched_text="4 3 25",
            other_reading=date(2025, 3, 4),
        ),
    )

    assert reason_lines(_with_backup(plain, keep_backup=keep_backup)) == ()
    assert len(reason_lines(_with_backup(unsure, keep_backup=keep_backup))) == 2
    assert (
        len(
            reason_lines(
                _with_backup(replace(plain, numbered_from="b.txt"), keep_backup=keep_backup)
            )
        )
        == 1
    )
    assert (
        len(
            reason_lines(
                _with_backup(replace(plain, replaces_existing=True), keep_backup=keep_backup)
            )
        )
        == 1
    )


def test_replacing_a_file_says_whether_a_backup_is_kept(tmp_path):
    """Verify a planned overwrite reads differently from a planned backup."""
    file = replace(_resolved(tmp_path / "a.txt", tmp_path / "b.txt"), replaces_existing=True)

    assert reason_lines(_with_backup(file, keep_backup=True)) != reason_lines(
        _with_backup(file, keep_backup=False)
    )


def _in_two_projects(project: Project, *, first_name: str = "home") -> RunResult:
    """Return a result with one file in each of two projects, both in a folder named Finance."""
    first = Project(
        name=first_name,
        path=project.path.parent / "first",
        depth=3,
        project_type=ProjectType.FOLDER,
        strip_stopwords=False,
    )
    projects = (project, first)
    results = [
        _in_project(
            _changed(_resolved(Path(f"/x/{one.name}.txt"), one.path / "Finance" / f"{number}.txt")),
            project=one,
        )
        for number, one in enumerate(projects)
    ]
    return _changed(*(result.changed[0].file for result in results))


def test_summary_groups_files_by_project(project):
    """Verify each file is below its own project, also when both have a folder of one name."""
    lines = _render(_in_two_projects(project), sorts=True).splitlines()

    places = [
        next(place for place, line in enumerate(lines) if text in line)
        for text in ("home/", "1.txt", "work/", "0.txt")
    ]
    assert places == sorted(places)
    assert sum("Finance/" in line for line in lines) == 2


@pytest.mark.parametrize("width", [40, 80])
def test_summary_of_two_projects_fits_the_width(project, width):
    """Verify the level for the project leaves less room for the names below it."""
    result = _in_two_projects(project)
    long_named = _resolved(Path("/x") / f"{'old name ' * 20}.txt", project.path / "Finance/new.txt")
    moved = _in_project(_changed(long_named), project=project)
    cleaned = _changed(_resolved(Path("/x") / f"{'other name ' * 20}.txt", Path("/x/tidy.txt")))
    result = replace(result, changed=(*result.changed, *moved.changed, *cleaned.changed))

    output = _render(result, sorts=True, width=width)

    assert all(cell_len(line) <= width for line in output.splitlines())
    assert "new.txt" in output


def test_summary_of_one_project_has_no_project_level(tmp_path, project):
    """Verify a file left without a project changes nothing about the tree of the others."""
    result = _in_project(
        _changed(
            _resolved(tmp_path / "a.txt", project.path / "Finance/b.txt"),
            _resolved(tmp_path / "c.txt", project.path / "Meetings/d.txt"),
        ),
        project=project,
    )
    left = _resolved(tmp_path / "e.txt", tmp_path / "e.txt", left=LeftReason.NO_PROJECT)

    alone = _render(result, sorts=True)
    with_left = _render(replace(result, left=(left,)), sorts=True)

    assert with_left.startswith(alone)
    assert LEFT_REASON_MESSAGES[LeftReason.NO_PROJECT] in with_left


def test_unmatched_file_names_its_project_when_a_run_has_several(tmp_path, project):
    """Verify a person sees in which of the projects no folder matched."""
    unmatched = _in_project(
        RunResult(
            changed=(),
            left=(
                _resolved(
                    tmp_path / "unmatched.pdf",
                    tmp_path / "unmatched.pdf",
                    left=LeftReason.NO_FOLDER,
                ),
            ),
            failed=(),
        ),
        project=project,
    )

    output = _render(replace(_in_two_projects(project), left=unmatched.left), sorts=True, width=400)

    assert project.name in next(line for line in output.splitlines() if "unmatched.pdf" in line)


def test_project_name_prints_as_plain_text(project):
    """Verify a project name that looks like markup is shown as it is."""
    assert "[red]x/" in _render(_in_two_projects(project, first_name="[red]x"), sorts=True)


def test_dry_run_that_files_nothing_names_the_project(tmp_path, project):
    """Verify a person sees which project had no folder for any file."""
    left = _resolved(tmp_path / "a.txt", tmp_path / "a.txt", left=LeftReason.NO_FOLDER)

    output = _render(
        RunResult(changed=(), left=(left,), failed=()), project=project, kind=ReportKind.DRY_RUN
    )

    assert f"in {project.name}" in output.splitlines()[0]


def test_summary_lists_cleaned_files_after_the_projects(tmp_path, project):
    """Verify files that were only cleaned are counted and listed apart from the filed ones."""
    filed = _in_two_projects(project)
    cleaned = _changed(_resolved(tmp_path / "A b.txt", tmp_path / "tidy.txt"))
    result = replace(filed, changed=(*cleaned.changed, *filed.changed))

    lines = _render(result, sorts=True).splitlines()

    places = [
        next(place for place, line in enumerate(lines) if text in line)
        for text in ("home/", "work/", CLEANED_LABEL, "tidy.txt")
    ]
    assert places == sorted(places)
    assert "2 files" in lines[0]
    assert CLEANED_COUNT_LABEL.format(count=1) in lines[0]


def test_cleaned_files_are_apart_from_the_folders_of_one_project(tmp_path, project):
    """Verify the heading names the project, and cleaned files show the folder each is in."""
    filed = _in_project(
        _changed(_resolved(tmp_path / "a.txt", project.path / "Finance/b.txt")), project=project
    )
    cleaned = _changed(
        _resolved(tmp_path / "in/C.txt", tmp_path / "in/c.txt"),
        _resolved(tmp_path / "out/D.txt", tmp_path / "out/d.txt"),
    )
    result = replace(filed, changed=(*filed.changed, *cleaned.changed))

    lines = _render(result, sorts=True, width=400).splitlines()

    assert project.name in lines[0]
    after_label = lines[next(i for i, line in enumerate(lines) if CLEANED_LABEL in line) :]
    assert sum(line.endswith(("in/", "out/")) for line in after_label) == 2
    assert not any("Finance/" in line for line in after_label)


def test_old_names_of_cleaned_files_in_several_folders_do_not_wrap(tmp_path, project):
    """Verify a long old name is shortened to fit below the folder it is in."""
    filed = _in_project(
        _changed(_resolved(tmp_path / "a.txt", project.path / "Finance/b.txt")), project=project
    )
    cleaned = _changed(
        _resolved(Path("/x/in") / f"{'other name ' * 20}.txt", Path("/x/in/tidy.txt")),
        _resolved(Path("/x/out/D.txt"), Path("/x/out/d.txt")),
    )
    result = replace(filed, changed=(*filed.changed, *cleaned.changed))

    lines = _render(result, sorts=True, width=80).splitlines()

    assert next(line for line in lines if "tidy.txt" in line).endswith("name .txt")


def test_summary_of_cleaned_files_alone_matches_clean(tmp_path, project):
    """Verify a run that only cleaned files never says that it filed them."""
    cleaned = _changed(_resolved(tmp_path / "A b.txt", tmp_path / "a-b.txt"))
    left = _in_project(
        RunResult(
            changed=(),
            left=(_resolved(tmp_path / "c.txt", tmp_path / "c.txt", left=LeftReason.NO_FOLDER),),
            failed=(),
        ),
        project=project,
    ).left

    output = _render(replace(cleaned, left=left), sorts=True)

    assert output.startswith(_render(cleaned))


def test_clean_only_run_stopped_before_its_first_change_matches_clean():
    """Verify a run that would only clean never says that it files, also when nothing changed."""
    result = RunResult(changed=(), left=(), failed=(), interrupted=True, untouched_count=1)

    assert _render(result, sorts=True) == _render(result)


def test_stopped_run_with_cleaned_files_counts_every_change(tmp_path, project):
    """Verify a stopped run never says that a cleaned file was filed."""
    filed = _in_two_projects(project)
    cleaned = _changed(_resolved(tmp_path / "A b.txt", tmp_path / "tidy.txt"))
    result = replace(filed, changed=(*filed.changed, *cleaned.changed), interrupted=True)

    stopped = next(line for line in _render(result, sorts=True).splitlines() if "Stopped" in line)

    assert "3 files" in stopped
    assert "filed" not in stopped
