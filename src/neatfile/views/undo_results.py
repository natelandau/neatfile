"""Print what an undo did, or would do, as trees of files."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from rich.console import Console
from rich.text import Text
from rich.tree import Tree

from neatfile.features import UndoOutcome, UndoResult

from .result_trees import (
    DRY_RUN_LABEL,
    ReportedFile,
    ReportKind,
    add_reported,
    count_files,
    folder_label,
    new_tree,
    print_blocks,
    reported_name,
    shown_path,
)
from .terminal import MIN_SCREEN_COLUMNS, MIN_SCREEN_ROWS
from .text import Symbols, linked, symbols_for

if TYPE_CHECKING:
    from pathlib import Path

KEPT_REASON = "you kept it"
LET_GO_REASON = "you let it go"
FOLDER_NOT_FOUND_NOTE = "folder not found: "
FILE_FOUND_NOTE = "the file itself was found"
FILE_NOT_FOUND_NOTE = "the file itself was not found"
ALREADY_BACK_REASON = "it has its old name already"
ENDED_UNDO_NOTE = (
    "undo can no longer put back {path} for an older run, so that entry leaves the undo journal"
)
UNDO_REASON_MESSAGES: dict[UndoOutcome, str] = {
    UndoOutcome.ORIGINAL_NAME_TAKEN: "another file has its old name",
    UndoOutcome.FOLDER_MISSING: "waits for a missing folder",
    UndoOutcome.NOT_FOUND: "moved or deleted since",
    UndoOutcome.REPLACED_BY_KEPT_FILE: "a file you kept replaced it, the next undo can put it back",
    UndoOutcome.LATER_CHANGE_STAYS: "a later change must go back first",
    UndoOutcome.LOST: "undo lost track of it after a move, deletion, or replacement",
}
FOLDER_HINT = "Bring the missing folder back or reconnect its drive, then undo again."
LET_GO_ON_SCREEN_HINT = (
    "To let a file go instead, run neatfile undo in a terminal of at least "
    f"{MIN_SCREEN_COLUMNS} columns by {MIN_SCREEN_ROWS} rows, select the file, and press space."
)
CONTINUE_UNDO_HINT = "Put the rest back: neatfile undo"


@dataclass(frozen=True)
class _UndoReport:
    """Hold what every tree of one report needs to draw itself."""

    console: Console
    symbols: Symbols
    kind: ReportKind


def _backup_note(report: _UndoReport, result: UndoResult) -> Text | None:
    """Say where the file that the run replaced returns to or stays, with a link to where it is now."""
    entry = result.entry
    if result.backup_stays and entry.backup is not None:
        return Text.assemble(
            "the file it replaced stays at ", linked(shown_path(entry.backup), entry.backup)
        )
    if not result.backup_restored or entry.backup is None:
        return None
    path = shown_path(entry.landing)
    if report.kind.is_prediction:
        return Text.assemble("the file it replaced would return to ", linked(path, entry.backup))
    return Text.assemble("the file it replaced is back at ", linked(path, entry.landing))


def _notes(report: _UndoReport, result: UndoResult) -> Text | None:
    """Build the lines on the folder that a file waits for, and on each other file its undo changes."""
    notes: list[Text] = []
    if result.outcome is UndoOutcome.FOLDER_MISSING and result.missing_folder is not None:
        is_found = result.missing_folder.file_path is not None
        notes.append(Text(f"{FOLDER_NOT_FOUND_NOTE}{shown_path(result.missing_folder.path)}/"))
        notes.append(Text(FILE_FOUND_NOTE if is_found else FILE_NOT_FOUND_NOTE))
    if (backup_note := _backup_note(report, result)) is not None:
        notes.append(backup_note)
    # No link, because the file is not there
    notes.extend(
        Text(ENDED_UNDO_NOTE.format(path=shown_path(path))) for path in result.ended_undo_of
    )
    return Text("\n").join(notes) if notes else None


def _restored_heading(report: _UndoReport, count: int) -> Text:
    """Build the line above the files that go back."""
    if report.kind is ReportKind.PREVIEW:
        return Text(f"{count_files(count)} would go back")
    if report.kind is ReportKind.DRY_RUN:
        divider = f" {report.symbols.divider} "
        return Text.assemble(
            (DRY_RUN_LABEL, "bold cyan"),
            f"{divider}{count_files(count)} would go back{divider}nothing changed",
        )
    return Text.assemble((report.symbols.success, "bold green"), f" {count_files(count)} put back")


def _restored_tree(report: _UndoReport, restored: Sequence[UndoResult]) -> Tree:
    """Build the tree of files that go back, each original name under its original folder."""
    by_folder: dict[Path, list[UndoResult]] = {}
    for result in restored:
        by_folder.setdefault(result.entry.source.parent, []).append(result)

    tree = new_tree(_restored_heading(report, len(restored)))
    for folder in sorted(by_folder):
        branch = tree.add(linked(f"{folder_label(folder, None)}/", folder))
        for result in by_folder[folder]:
            entry = result.entry
            node = branch.add(
                linked(
                    entry.source.name,
                    entry.destination if report.kind.is_prediction else entry.source,
                )
            )
            if (notes := _notes(report, result)) is not None:
                node.add(notes)
    return tree


def _reported_tree(
    report: _UndoReport,
    results: Sequence[UndoResult],
    *,
    heading: Text,
    name: Callable[[UndoResult], Text],
    reason: Callable[[UndoResult], str],
) -> Tree:
    """Build a tree of files that do not go back, each with why and its notes."""
    files = [
        ReportedFile(name=name(result), reason=reason(result), detail=_notes(report, result))
        for result in results
    ]
    return add_reported(new_tree(heading), files, width=report.console.width)


def _kept_tree(report: _UndoReport, kept: Sequence[UndoResult]) -> Tree:
    """Build the tree of files that a person kept as they are."""
    place = "where it was" if len(kept) == 1 else "where they were"
    return _reported_tree(
        report,
        kept,
        heading=Text.assemble(
            (report.symbols.attention, "bold yellow"), f" {len(kept)} left {place}"
        ),
        name=lambda result: reported_name(result.entry.destination, console=report.console),
        reason=lambda _: KEPT_REASON,
    )


def _let_go_tree(report: _UndoReport, let_go: Sequence[UndoResult]) -> Tree:
    """Build the tree of files that a person no longer waits for."""
    return _reported_tree(
        report,
        let_go,
        heading=Text.assemble((report.symbols.attention, "bold yellow"), f" {len(let_go)} let go"),
        name=lambda result: _blocked_name(report, result),
        reason=lambda _: LET_GO_REASON,
    )


def _already_back_tree(report: _UndoReport, results: Sequence[UndoResult]) -> Tree:
    """Build the tree of files that something else moved back before."""
    return _reported_tree(
        report,
        results,
        heading=Text.assemble(
            (report.symbols.success, "bold green"), f" {len(results)} already back"
        ),
        name=lambda result: reported_name(result.entry.source, console=report.console),
        reason=lambda _: ALREADY_BACK_REASON,
    )


def _blocked_name(report: _UndoReport, result: UndoResult) -> Text:
    """Name a file that cannot go back, with a link only when that file is there."""
    path = result.entry.destination
    if result.missing_folder is not None and result.missing_folder.file_path is not None:
        path = result.missing_folder.file_path
        return linked(shown_path(path), path)
    match result.outcome:
        case UndoOutcome.ORIGINAL_NAME_TAKEN:
            return reported_name(path, console=report.console)
        case UndoOutcome.REPLACED_BY_KEPT_FILE:
            # The name of a backup alone does not tell which folder it is in
            return linked(shown_path(path), path)
        case _:
            return Text(shown_path(path))


def _blocked_tree(report: _UndoReport, blocked: Sequence[UndoResult]) -> Tree:
    """Build the tree of files that cannot go back, each with why."""
    verb = "cannot" if report.kind.is_prediction else "could not"
    return _reported_tree(
        report,
        blocked,
        heading=Text.assemble(
            (report.symbols.attention, "bold yellow"), f" {len(blocked)} {verb} go back"
        ),
        name=lambda result: _blocked_name(report, result),
        reason=lambda result: UNDO_REASON_MESSAGES[result.outcome],
    )


def _unlisted_notes(report: _UndoReport, restored: Sequence[UndoResult]) -> Text | None:
    """Build the notes on files that went back, for a report without the restored tree."""
    lines = [
        Text.assemble(
            (report.symbols.attention, "bold yellow"),
            f" {shown_path(result.entry.source)}: ",
            note,
        )
        for result in restored
        if (note := _notes(report, result)) is not None
    ]
    return Text("\n").join(lines) if lines else None


def print_undo_result(
    results: Sequence[UndoResult],
    *,
    console: Console,
    kind: ReportKind,
    show_restored: bool = True,
) -> None:
    """Print one report of a finished or planned undo, listing every file that it covers.

    Args:
        results (Sequence[UndoResult]): What happened, or would happen, to each file, in the order
            to list them.
        console (Console): Where to print.
        kind (ReportKind): Whether the files went back, or would go back in a dry run or once a
            person approves.
        show_restored (bool): List the files that go back. Pass False when they are listed
            elsewhere, to print only a line for each one that returned a replaced file.
    """
    report = _UndoReport(console=console, symbols=symbols_for(console), kind=kind)
    restored = [result for result in results if result.outcome is UndoOutcome.RESTORED]
    already_back = [result for result in results if result.outcome is UndoOutcome.ALREADY_BACK]
    kept = [result for result in results if result.outcome is UndoOutcome.KEPT]
    let_go = [result for result in results if result.outcome is UndoOutcome.LET_GO]
    blocked = [result for result in results if result.outcome in UNDO_REASON_MESSAGES]

    blocks: list[Tree | Text] = []
    # A dry run always says that nothing changed, even when no file would go back
    if show_restored and (restored or kind.is_prediction):
        blocks.append(_restored_tree(report, restored))
    if not show_restored and (notes := _unlisted_notes(report, restored)):
        blocks.append(notes)
    if already_back:
        blocks.append(_already_back_tree(report, already_back))
    if kept:
        blocks.append(_kept_tree(report, kept))
    if let_go:
        blocks.append(_let_go_tree(report, let_go))
    if blocked:
        blocks.append(_blocked_tree(report, blocked))
    if any(result.outcome is UndoOutcome.FOLDER_MISSING for result in blocked):
        blocks.append(Text(f"{FOLDER_HINT}\n{LET_GO_ON_SCREEN_HINT}"))
    print_blocks(blocks, console=console)


def print_undo_stopped(*, restored_count: int, untouched_count: int, console: Console) -> None:
    """Say how far an undo came before Ctrl-C, and how to finish it.

    Args:
        restored_count (int): How many files are back.
        untouched_count (int): How many files undo did not reach.
        console (Console): Where to print.
    """
    symbols = symbols_for(console)
    verb = "is" if restored_count == 1 else "are"
    untouched_verb = "was" if untouched_count == 1 else "were"
    lines = [
        Text.assemble(
            (symbols.attention, "bold yellow"),
            f" Stopped. {count_files(restored_count)} {verb} back and "
            f"{untouched_count} {untouched_verb} not touched.",
        )
    ]
    if untouched_count:
        lines.append(Text(CONTINUE_UNDO_HINT))
    print_blocks(lines, console=console)
