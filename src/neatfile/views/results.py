"""Print what a run did, or would do, as trees of files."""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from rich.cells import cell_len
from rich.console import Console
from rich.text import Text
from rich.tree import Tree

from neatfile.models import (
    ChangedFile,
    DateSource,
    FailedFile,
    FilePlan,
    LeftReason,
    PlannedDate,
    Project,
    ResolvedFile,
    RunPlan,
    RunResult,
)
from neatfile.utils.paths import display_path, shell_command
from neatfile.utils.text import display_text

from .result_trees import (
    COLUMN_GAP,
    DRY_RUN_LABEL,
    LEVEL_WIDTH,
    ReportedFile,
    ReportKind,
    add_reported,
    count_files,
    folder_label,
    folder_name,
    new_tree,
    print_blocks,
    reported_name,
    shown_path,
)
from .text import UNICODE_SYMBOLS, Symbols, linked, shorten_middle, symbols_for

UNDO_HINT = "Change your mind? neatfile undo"
PUT_BACK_HINT = "Put {files} back: neatfile undo"
NAME_UNCHANGED_MESSAGE = "name unchanged"
RENAMED_LABEL = "renamed, not moved"
RENAMED_COUNT_LABEL = "{count} renamed"
LEFT_REASON_MESSAGES: dict[LeftReason, str] = {
    LeftReason.SKIPPED: "you skipped it",
    LeftReason.NO_FOLDER: "no folder matched",
    LeftReason.FOLDERS_TIED: "{count} folders match equally",
    LeftReason.NO_PROJECT: "you chose no project",
}
PERSON_SOURCE = "your choice"
NUMBERED_MESSAGE = "numbered, because {name} is taken"
DATE_SOURCE_MESSAGES: dict[DateSource, str] = {
    DateSource.NAME: "the name",
    DateSource.OPTION: "--date",
    DateSource.PHOTO: "the photo",
    DateSource.PDF: "the PDF",
    DateSource.DOCUMENT: "the document",
    DateSource.CREATED: "the file's creation time",
    DateSource.MODIFIED: "the file's last change",
    DateSource.PERSON: PERSON_SOURCE,
}

# Old names shorter than this tell the reader too little, so they get their own line
_MIN_OLD_NAME_WIDTH = 16


@dataclass(frozen=True)
class ChangeExplainer:
    """Hold the settings that explain each change when the user asks for detail.

    Attributes:
        case (str): The letter case names are changed to.
        case_source (str): Where the case setting comes from, to read after "from".
    """

    case: str
    case_source: str


@dataclass(frozen=True)
class _Report:
    """Hold what every tree of one report needs to draw itself."""

    console: Console
    symbols: Symbols
    projects: tuple[Project, ...]
    kind: ReportKind
    sorts: bool
    explain: Callable[[FilePlan], ChangeExplainer] | None
    planning_flags: Sequence[str]

    @property
    def verb(self) -> str:
        """Return the word for what happens to a file."""
        return "filed" if self.sorts else "renamed"


def _distinct_projects(plans: Iterable[FilePlan]) -> tuple[Project, ...]:
    """Return each project that files have, ordered by name."""
    by_name = {plan.project.name: plan.project for plan in plans if plan.project is not None}
    return tuple(by_name[name] for name in sorted(by_name, key=str.casefold))


def _date_reading_line(planned: PlannedDate, other: date, *, symbols: Symbols) -> str:
    """Say how an ambiguous date was read, with years only when the two readings differ in year."""
    year_format = "" if planned.value.year == other.year else " %Y"
    chosen, alternative = (
        f"{day:%b} {day.day}{day.strftime(year_format)}" for day in (planned.value, other)
    )
    written = display_text(planned.matched_text or planned.text)
    quoted = f"{symbols.open_quote}{written}{symbols.close_quote}"
    return f"{quoted} read as {chosen}, could be {alternative}"


def reason_lines(file: ResolvedFile, *, symbols: Symbols = UNICODE_SYMBOLS) -> tuple[str, ...]:
    """List the reasons to look closer at a planned change before it is applied.

    Folders that match equally are no reason here, because the review screen shows them to choose.

    Args:
        file (ResolvedFile): The planned change.
        symbols (Symbols): The symbols the console can print.

    Returns:
        tuple[str, ...]: One line per reason, safe to print. Empty when nothing is uncertain.
    """
    plan = file.plan
    lines: list[str] = []
    if plan.date is not None and plan.date.other_reading is not None and file.holds_planned_date:
        lines.append(_date_reading_line(plan.date, plan.date.other_reading, symbols=symbols))
    if file.numbered_from is not None:
        lines.append(NUMBERED_MESSAGE.format(name=display_text(file.numbered_from)))
    if file.replaces_existing:
        fate = "backed up" if plan.keep_backup else "overwritten"
        lines.append(f"a file with this name exists and will be {fate}")
    return tuple(lines)


def _outcome_lines(change: ChangedFile) -> tuple[str, ...]:
    """List what a finished change did beyond the rename or move itself."""
    lines: list[str] = []
    if change.file.numbered_from is not None:
        lines.append(f"numbered, because {display_text(change.file.numbered_from)} was taken")
    if change.backup is not None:
        lines.append("replaced a file with this name, backup kept")
    elif change.replaced:
        lines.append("replaced a file with this name, no backup kept")
    return tuple(lines)


def _explanation(file: ResolvedFile, explain: ChangeExplainer) -> Text:
    """Build the lines that say how the new name came about."""
    rows: list[tuple[str, str]] = []
    if (planned := file.plan.date) is not None:
        day = planned.value
        rows.append(
            ("date", f"{day:%b} {day.day} {day.year}, from {DATE_SOURCE_MESSAGES[planned.source]}")
        )
    if file.plan.removed_words:
        rows.append(("removed", ", ".join(file.plan.removed_words)))
    rows.append(("case", f"{explain.case}, from {explain.case_source}"))
    return Text(
        "\n".join(f"{label:<7}{COLUMN_GAP}{display_text(value)}" for label, value in rows),
        style="dim",
    )


def _count_renamed(report: _Report, changes: Sequence[ChangedFile]) -> int:
    """Return how many files of a run that files were only renamed."""
    return sum(change.file.plan.is_renamed_only for change in changes) if report.sorts else 0


def _changed_heading(
    report: _Report,
    *,
    count: int,
    renamed_count: int,
    projects: Sequence[Project],
    folder: Path | None,
) -> Text:
    """Build the line above the changed files, naming the project or the one folder they are in."""
    place = Text()
    if len(projects) > 1:
        place = Text(f" in {len(projects)} projects")
    elif projects:
        place = Text(" in ").append_text(linked(projects[0].name, projects[0].path))
    elif folder is not None:
        place = Text(" in ").append_text(linked(folder_name(folder), folder))
    if renamed_count:
        # Joining keeps the link on the project's name from covering the count
        place = Text.assemble(place, f", {RENAMED_COUNT_LABEL.format(count=renamed_count)}")

    if report.kind is ReportKind.PREVIEW:
        return Text.assemble(f"{count_files(count)} would be {report.verb}", place)
    if report.kind is ReportKind.DRY_RUN:
        divider = f" {report.symbols.divider} "
        return Text.assemble(
            (DRY_RUN_LABEL, "bold cyan"),
            divider,
            f"{count_files(count)} would be {report.verb}",
            place,
            f"{divider}nothing changed",
        )
    return Text.assemble(
        (report.symbols.success, "bold green"),
        f" {count_files(count)} {report.verb}",
        place,
    )


def _change_notes(report: _Report, change: ChangedFile) -> tuple[str, ...]:
    """List what to know about a change beyond its new name, before or after it is made."""
    if report.kind.is_prediction:
        # Without a screen, only this line says that another folder matches as well
        plan = change.file.plan
        tie = LEFT_REASON_MESSAGES[LeftReason.FOLDERS_TIED].format(count=plan.tied_count)
        reasons = reason_lines(change.file, symbols=report.symbols)
        return (tie, *reasons) if plan.tied_count else reasons
    return _outcome_lines(change)


def _unlisted_change_notes(report: _Report, changes: Sequence[ChangedFile]) -> Text | None:
    """Build one line per changed file that has notes, for a report without the changed tree.

    Returns:
        Text | None: The lines, or None when no file has a note.
    """
    lines = [
        Text.assemble(
            (report.symbols.attention, "bold yellow"),
            f" {shown_path(change.file.destination)}: {'; '.join(notes)}",
        )
        for change in changes
        if (notes := _change_notes(report, change))
    ]
    return Text("\n").join(lines) if lines else None


def _changed_tree(report: _Report, changes: Sequence[ChangedFile]) -> Tree:
    """Build the tree of files that changed, each new name with its old name beside or below it."""
    # Two projects can share a folder, so each folder belongs to the project of its files
    by_folder: dict[tuple[str, Path], list[ChangedFile]] = {}
    for change in changes:
        project = change.file.plan.project
        project_name = "" if project is None else project.name
        by_folder.setdefault((project_name, change.file.destination.parent), []).append(change)
    # Without a change, the heading still says which project the files were matched to
    projects = (
        _distinct_projects(change.file.plan for change in changes) if changes else report.projects
    )
    has_folder_level = bool(projects) or len(by_folder) > 1
    renamed_count = _count_renamed(report, changes)
    has_renamed_folder_level = sum(not project_name for project_name, _ in by_folder) > 1

    arrow = f"{report.symbols.old_name} "
    filed_depth = 1 + has_folder_level + (len(projects) > 1)
    renamed_depth = 2 + has_renamed_folder_level if renamed_count else 0
    indent = LEVEL_WIDTH * max(filed_depth, renamed_depth)
    name_width = max(
        (cell_len(display_text(change.file.destination.name)) for change in changes), default=0
    )
    beside_width = report.console.width - indent - name_width - len(COLUMN_GAP) - cell_len(arrow)
    is_beside = beside_width >= _MIN_OLD_NAME_WIDTH
    old_name_width = (
        beside_width if is_beside else max(report.console.width - indent - cell_len(arrow), 1)
    )

    def label(file: ResolvedFile) -> Text:
        name = file.destination.name
        # The planned name does not exist yet, so on a dry run only the current name is a link
        shown_name = (
            Text(display_text(name))
            if report.kind.is_prediction
            else linked(name, file.destination)
        )
        padding = " " * (name_width - shown_name.cell_len) + COLUMN_GAP
        # Appending to the linked text itself would extend its link over the old name
        text = Text().append_text(shown_name)
        current_path = file.plan.source if report.kind.is_prediction else file.destination
        text.append(padding if is_beside else "\n")
        if not file.renames:
            return text.append_text(linked(NAME_UNCHANGED_MESSAGE, current_path, style="dim"))
        old_name = shorten_middle(
            display_text(file.plan.source.name), old_name_width, ellipsis=report.symbols.ellipsis
        )
        return text.append(arrow, style="dim").append_text(
            linked(old_name, current_path, style="dim")
        )

    only_folder = None if len(by_folder) != 1 else next(iter(by_folder))[1]
    tree = new_tree(
        _changed_heading(
            report,
            count=len(changes) - renamed_count,
            renamed_count=renamed_count,
            projects=projects,
            folder=only_folder,
        )
    )
    project_branches = (
        {one.name: tree.add(linked(f"{one.name}/", one.path, style="bold")) for one in projects}
        if len(projects) > 1
        else {}
    )
    renamed_branch: Tree | None = None
    # Files without a project come after every project
    for project_name, folder in sorted(by_folder, key=lambda key: (not key[0], key)):
        folder_changes = by_folder[project_name, folder]
        if renamed_count and not project_name:
            renamed_branch = renamed_branch or tree.add(Text(RENAMED_LABEL))
            branch, shows_folder = renamed_branch, has_renamed_folder_level
        else:
            branch, shows_folder = project_branches.get(project_name, tree), has_folder_level
        if shows_folder:
            label_text = folder_label(folder, folder_changes[0].file.plan.project)
            branch = branch.add(linked(f"{label_text}/", folder))
        for change in folder_changes:
            node = branch.add(label(change.file))
            for line in _change_notes(report, change):
                node.add(Text(line, style="yellow" if report.kind.is_prediction else "dim"))
            if report.explain is not None:
                node.add(_explanation(change.file, report.explain(change.file.plan)))
    return tree


def _tied_folders(report: _Report, file: ResolvedFile) -> Text:
    """Name the folders that match equally, on one line when they fit."""
    folders = [choice.path for choice in file.plan.folders[: file.plan.tied_count]]
    labels = [linked(f"{folder_label(folder, file.plan.project)}/", folder) for folder in folders]
    one_line = Text(COLUMN_GAP).join(labels)
    if one_line.cell_len <= report.console.width - 2 * LEVEL_WIDTH:
        return one_line
    return Text("\n").join(labels)


def _left_reason(report: _Report, file: ResolvedFile, *, reason: LeftReason) -> str:
    """Say why a file stays, with its project when the files of the run have different ones."""
    message = LEFT_REASON_MESSAGES[reason].format(count=file.plan.tied_count)
    if reason is LeftReason.NO_FOLDER and len(report.projects) > 1 and file.plan.project:
        return f"{message} in {display_text(file.plan.project.name)}"
    return message


def _left_tree(report: _Report, left: Sequence[ResolvedFile]) -> Tree:
    """Build the tree of files that stay where they are, each with why."""
    count = len(left)
    place = "where it is" if count == 1 else "where they are"
    past_place = "where it was" if count == 1 else "where they were"
    summary = (
        f"{count} would stay {place}" if report.kind.is_prediction else f"{count} left {past_place}"
    )
    tree = new_tree(Text.assemble((report.symbols.attention, "bold yellow"), f" {summary}"))
    files: list[ReportedFile] = []
    for file in left:
        reason = file.decision.left
        if reason is None:
            msg = f"Expected a left file, got one that is included: {file.plan.source}"
            raise ValueError(msg)
        files.append(
            ReportedFile(
                name=reported_name(file.plan.source, console=report.console),
                reason=_left_reason(report, file, reason=reason),
                detail=(_tied_folders(report, file) if reason is LeftReason.FOLDERS_TIED else None),
            )
        )
    return add_reported(tree, files, width=report.console.width)


def _failed_tree(report: _Report, failed: Sequence[FailedFile]) -> Tree:
    """Build the tree of files that could not change, each with why."""
    summary = f"{len(failed)} would fail" if report.kind.is_prediction else f"{len(failed)} failed"
    tree = new_tree(Text.assemble((report.symbols.failure, "bold red"), f" {summary}"))
    files = [
        ReportedFile(
            # A missing file has nothing to open, and its path shows where neatfile looked
            name=Text(shown_path(file.path))
            if file.is_missing
            else reported_name(file.path, console=report.console),
            reason=display_text(file.reason),
        )
        for file in failed
    ]
    return add_reported(tree, files, width=report.console.width)


def _nothing_changed_line(report: _Report, count: int) -> Text:
    if not report.sorts:
        message = (
            "The name is already clean" if count == 1 else f"All {count} names are already clean"
        )
    else:
        message = (
            "The file is already in place"
            if count == 1
            else f"All {count} files are already in place"
        )
    return Text.assemble((report.symbols.success, "bold green"), f" {message}")


def _stopped_line(report: _Report, result: RunResult) -> Text:
    """Say how far a stopped run came, and how to put back what it changed."""
    count = len(result.changed)
    verb = "was" if count == 1 else "were"
    change_verb = "changed" if _count_renamed(report, result.changed) else report.verb
    untouched_verb = "was" if result.untouched_count == 1 else "were"
    line = Text.assemble(
        (report.symbols.attention, "bold yellow"),
        f" Stopped. {count_files(count)} {verb} {change_verb} and "
        f"{result.untouched_count} {untouched_verb} not touched.",
    )
    if result.recorded:
        hint = PUT_BACK_HINT.format(files="it" if count == 1 else "them")
        line.append(f"{COLUMN_GAP}{hint}")
    return line


def _choose_folder_line(report: _Report, result: RunResult, *, plan: RunPlan) -> Text | None:
    """Build the command that lets the user choose a folder for each file whose folders tie.

    The command repeats the run's planning flags, so it plans the names the person just saw.

    Returns:
        Text | None: The command, or None when no file is tied or no name can be shown exactly.
    """
    tied = [file for file in result.left if file.decision.left is LeftReason.FOLDERS_TIED]
    # Only a run with one project for every file leaves tied files
    project = tied[0].plan.project if tied else None
    if project is None:
        return None
    paths = [display_path(file.plan.source) for file in tied]
    # A name with replaced characters would make a command that finds no file
    typable = [path for path in paths if display_text(str(path)) == str(path)]
    if not typable:
        return None
    command = "process" if plan.cleans else "sort"
    words = ["neatfile", command, "-p", project.name, *report.planning_flags]
    return Text(f"Choose a folder: {shell_command(words, paths=typable)}")


def _closing_lines(report: _Report, result: RunResult, *, plan: RunPlan) -> list[Text]:
    """Build the lines after the trees: what stopped the run, then what the user can do next."""
    lines: list[Text] = []
    if result.journal_error is not None:
        lines.append(
            Text.assemble(
                (report.symbols.failure, "bold red"), f" {display_text(result.journal_error)}"
            )
        )
    is_stopped = result.interrupted or result.journal_error is not None
    if is_stopped:
        lines.append(_stopped_line(report, result))
    if (
        not report.kind.is_prediction
        and (choose := _choose_folder_line(report, result, plan=plan)) is not None
    ):
        lines.append(choose)
    if result.recorded and not is_stopped:
        lines.append(Text(UNDO_HINT))
    return lines


def print_result(
    result: RunResult,
    *,
    plan: RunPlan,
    console: Console,
    kind: ReportKind,
    explain: Callable[[FilePlan], ChangeExplainer] | None,
    show_changed: bool = True,
    planning_flags: Sequence[str] = (),
) -> None:
    """Print one report of a finished or planned run, listing every file that it covers.

    Args:
        result (RunResult): What happened, or would happen, to each file.
        plan (RunPlan): The plan the result came from.
        console (Console): Where to print.
        kind (ReportKind): Whether the files changed, or would change in a dry run or once a
            person approves.
        explain (Callable[[FilePlan], ChangeExplainer] | None): Explains the changed name of a
            file, or None for no explanation.
        show_changed (bool): List the changed files. Pass False when they are listed elsewhere, to
            print only a line for each one that replaced a file, was numbered, or needs a closer look.
        planning_flags (Sequence[str]): The run's flags that change what it plans, which a
            suggested command repeats.
    """
    # Files that are all only renamed read like a run of `clean`
    covered = [change.file.plan for change in result.changed] or plan.files
    only_renames = any(file.is_renamed_only for file in covered) and not _distinct_projects(covered)
    report = _Report(
        console=console,
        symbols=symbols_for(console),
        projects=_distinct_projects(plan.files),
        sorts=plan.sorts and not only_renames,
        kind=kind,
        explain=explain,
        planning_flags=planning_flags,
    )
    blocks: list[Tree | Text] = []
    has_unchanged_files = bool(result.left or result.failed)
    # A dry run always says that nothing changed, even when no file would change
    if show_changed and (result.changed or (kind.is_prediction and has_unchanged_files)):
        blocks.append(_changed_tree(report, result.changed))
    if not show_changed and (notes := _unlisted_change_notes(report, result.changed)):
        blocks.append(notes)
    if result.left:
        blocks.append(_left_tree(report, result.left))
    if result.failed:
        blocks.append(_failed_tree(report, result.failed))
    blocks.extend(_closing_lines(report, result, plan=plan))
    if not blocks and not result.changed:
        blocks.append(_nothing_changed_line(report, len(plan.files)))

    print_blocks(blocks, console=console)
