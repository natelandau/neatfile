"""Execute the commands that work with the undo journal."""

from collections.abc import Sequence
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import cappa
from nclutils import pp

from neatfile.approval import (
    CLOSED_WITHOUT_CHANGES_MESSAGE,
    approve_on_screen,
    ask_whether_to_apply,
    messages_on_stderr,
)
from neatfile.features import (
    JournalContents,
    JournalEntry,
    JournalReadError,
    JournalWriteError,
    RunSummary,
    UndoError,
    UndoInterruptedError,
    UndoOutcome,
    UndoResult,
    journal_lock,
    journal_path,
    list_runs,
    newest_run,
    preview_newest_run,
    read_journal,
    undo_newest_run,
)
from neatfile.utils.interrupts import stop_between_files
from neatfile.utils.paths import shorten_home
from neatfile.utils.text import display_text
from neatfile.views.history import print_history
from neatfile.views.messages import print_error
from neatfile.views.result_trees import ReportKind
from neatfile.views.script import write_history_lines, write_script_lines
from neatfile.views.terminal import ReviewMethod, Terminal, choose_review, detect_terminal
from neatfile.views.undo_results import (
    print_undo_result,
    print_undo_stopped,
)

JOURNAL_DAMAGED_LINES_IGNORED_MESSAGE = "Ignoring unreadable lines {line_numbers} in the undo journal at {path}. The next change to the journal, by undo or by a run that renames or moves files, removes them"
NOTHING_TO_UNDO_MESSAGE = "Nothing to undo"
NO_RUNS_MESSAGE = "No runs to list: the undo journal is empty"
NO_RUNS_JOURNAL_OFF_MESSAGE = "No runs to list: the undo journal is turned off by undo_history_runs = 0, so neatfile keeps no runs"
NO_TERMINAL_MESSAGE = "undo needs a terminal to ask which files go back"
NO_TERMINAL_HELP = "To put back every file that can go back without being asked, add --yes"
JOURNAL_CHANGED_MESSAGE = "The undo journal at {path} changed while undo waited for confirmation. No files were changed. Run neatfile undo again to see the newest run"
FILES_CHANGED_MESSAGE = "Files changed while undo waited, so more of them can go back or be removed from the undo journal than were shown"
FILES_CHANGED_HELP = "No files were changed. Run neatfile undo again to see them"


@dataclass(frozen=True)
class _ApprovedUndo:
    """Hold what a person agreed to.

    Attributes:
        run (tuple[JournalEntry, ...]): The entries of the run that was shown.
        kept (frozenset[JournalEntry]): The entries whose files the person keeps or lets go.
        shown (tuple[UndoResult, ...] | None): What the person saw for each file, or None when
            undo did not ask.
    """

    run: tuple[JournalEntry, ...]
    kept: frozenset[JournalEntry] = frozenset()
    shown: tuple[UndoResult, ...] | None = None


def _report_undo(
    results: Sequence[UndoResult], *, terminal: Terminal, kind: ReportKind = ReportKind.DONE
) -> int:
    """Print what happened to each file, with one line per restored file for a script.

    Args:
        results (Sequence[UndoResult]): The outcome of each entry, in the order of the run.
        terminal (Terminal): What the terminal can show and read.
        kind (ReportKind): Whether the files went back or the results are predictions.

    Returns:
        int: 1 when a file could not go back, otherwise 0.
    """
    is_terminal = terminal.output_is_terminal
    print_undo_result(results, console=pp.console(), kind=kind, show_restored=is_terminal)
    if not is_terminal:
        write_script_lines(
            (result.entry.destination, result.entry.source)
            for result in results
            if result.outcome is UndoOutcome.RESTORED
        )
    return 1 if any(result.outcome.is_failure for result in results) else 0


def _approve_undo(entries: Sequence[JournalEntry], *, review: ReviewMethod) -> _ApprovedUndo | None:
    """Show the newest run and let a person decide what goes back.

    Args:
        entries (Sequence[JournalEntry]): Every readable journal entry, in file order.
        review (ReviewMethod): How to ask. `ReviewMethod.SKIPPED` approves everything.

    Returns:
        _ApprovedUndo | None: What to undo, or None when the person said no.

    Raises:
        cappa.Exit: If the person closed the screen or cannot answer. No file has moved.
        UndoError: If a path cannot be checked. No file has moved.
        ValueError: If `review` is `ReviewMethod.NOBODY`, which the caller must stop first.
    """
    run = newest_run(entries)
    match review:
        case ReviewMethod.SCREEN:
            # Only a run that opens the screen pays for loading it
            from neatfile.review import UndoState  # noqa: PLC0415

            state = UndoState(entries)
            approve_on_screen(state)
            return _ApprovedUndo(run=run, kept=state.kept, shown=state.results)
        case ReviewMethod.QUESTION:
            shown = preview_newest_run(entries)
            print_undo_result(shown, console=pp.console(), kind=ReportKind.PREVIEW)
            if any(result.outcome.removes_entry for result in shown) and not ask_whether_to_apply():
                return None
            return _ApprovedUndo(run=run, shown=shown)
        case ReviewMethod.SKIPPED:
            return _ApprovedUndo(run=run)
        case ReviewMethod.NOBODY:
            msg = f"Expected a way to approve the undo, got {review}"
            raise ValueError(msg)


def _changes_more_than_shown(shown: Sequence[UndoResult], *, now: Sequence[UndoResult]) -> bool:
    """Report whether undo would act on a file in a way the person did not see.

    A file that was shown as going back and no longer can is not such a case: undo reports it and
    leaves it alone.

    Args:
        shown (Sequence[UndoResult]): What the person saw for each file.
        now (Sequence[UndoResult]): What undo would do with the same files now, in the same order.

    Returns:
        bool: True when undo must stop.
    """
    return any(
        after.outcome.removes_entry and before.outcome not in {after.outcome, UndoOutcome.RESTORED}
        for before, after in zip(shown, now, strict=True)
    )


def _undo_approved_run(
    approved: _ApprovedUndo, *, path: Path, until_reported: ExitStack
) -> tuple[UndoResult, ...]:
    """Revert the newest run while holding the journal lock, if it is still what the person saw.

    Another neatfile process can change the journal while the person decides, so the journal is
    read again under the lock before any file moves.

    Args:
        approved (_ApprovedUndo): What the person agreed to.
        path (Path): Journal file.
        until_reported (ExitStack): Gets the handling of Ctrl-C, which the caller ends once the
            results are reported. A second Ctrl-C can end the work after the moves.

    Returns:
        tuple[UndoResult, ...]: One result per entry of the run, in the order of the run.

    Raises:
        cappa.Exit: If the journal cannot be locked or read, or the newest run or its files
            changed so that undo would do more than was shown.
        UndoError: If a file or the journal cannot be checked or updated.
        UndoInterruptedError: If Ctrl-C stopped the undo.
    """
    try:
        with journal_lock(path):
            contents = read_journal(path)
            if newest_run(contents.entries) != approved.run:
                print_error(JOURNAL_CHANGED_MESSAGE.format(path=path))
                raise cappa.Exit(code=1)
            if approved.shown is not None and _changes_more_than_shown(
                approved.shown, now=preview_newest_run(contents.entries, kept=approved.kept)
            ):
                print_error(FILES_CHANGED_MESSAGE, FILES_CHANGED_HELP)
                raise cappa.Exit(code=1)
            # Not before the lock is held, so the first Ctrl-C ends the wait for another run
            interrupt = until_reported.enter_context(stop_between_files())
            try:
                return undo_newest_run(
                    contents.entries, path=path, kept=approved.kept, interrupt=interrupt
                )
            finally:
                interrupt.start_report()
    except (JournalReadError, JournalWriteError) as error:
        print_error(str(error))
        raise cappa.Exit(code=1) from None


def _preview_undo(entries: Sequence[JournalEntry], *, terminal: Terminal) -> int:
    """Show what undo would do with each file of the newest run, and change nothing.

    Args:
        entries (Sequence[JournalEntry]): Every readable journal entry, in file order.
        terminal (Terminal): What the terminal can show and read.

    Returns:
        int: 1 when a file could not go back or a path cannot be checked, otherwise 0.
    """
    try:
        results = preview_newest_run(entries)
    except UndoError as error:
        _report_undo(error.predicted, terminal=terminal, kind=ReportKind.DRY_RUN)
        print_error(str(error))
        return 1
    return _report_undo(results, terminal=terminal, kind=ReportKind.DRY_RUN)


def _undo_run(entries: Sequence[JournalEntry], *, terminal: Terminal, yes: bool, path: Path) -> int:
    """Ask, put the files of the newest run back, and report every file.

    Args:
        entries (Sequence[JournalEntry]): Every readable journal entry, in file order.
        terminal (Terminal): What the terminal can show and read.
        yes (bool): Restore without asking.
        path (Path): Journal file.

    Returns:
        int: The exit code.

    Raises:
        cappa.Exit: If the person closed the screen, or the journal or files changed meanwhile.
    """
    review = choose_review(terminal, yes=yes)
    if review is ReviewMethod.NOBODY:
        print_error(NO_TERMINAL_MESSAGE, NO_TERMINAL_HELP)
        return 1

    try:
        approved = _approve_undo(entries, review=review)
    except UndoError as error:
        print_error(str(error))
        return 1
    if approved is None:
        pp.info(CLOSED_WITHOUT_CHANGES_MESSAGE)
        return 0

    with ExitStack() as until_reported:
        try:
            results = _undo_approved_run(approved, path=path, until_reported=until_reported)
        except UndoError as error:
            _report_undo(error.results, terminal=terminal)
            print_error(str(error))
            return 1
        except UndoInterruptedError as interruption:
            _report_undo(interruption.results, terminal=terminal)
            print_undo_stopped(
                restored_count=sum(
                    result.outcome is UndoOutcome.RESTORED for result in interruption.results
                ),
                untouched_count=interruption.untouched_count,
                console=pp.console(),
            )
            return 1
        return _report_undo(results, terminal=terminal)


def _read_journal_or_exit(
    path: Path, *, skip_unfinished_last_line: bool = False
) -> JournalContents:
    """Read the journal without locking it, and warn that its damaged lines are ignored.

    Args:
        path (Path): Journal file.
        skip_unfinished_last_line (bool): Leave out a last line that another process may still be
            writing.

    Returns:
        JournalContents: The readable entries and the numbers of damaged lines.

    Raises:
        cappa.Exit: If the journal cannot be read.
    """
    try:
        contents = read_journal(path, skip_unfinished_last_line=skip_unfinished_last_line)
    except JournalReadError as error:
        print_error(str(error))
        raise cappa.Exit(code=1) from None

    if contents.damaged_line_numbers:
        pp.warning(
            JOURNAL_DAMAGED_LINES_IGNORED_MESSAGE.format(
                line_numbers=", ".join(str(number) for number in contents.damaged_line_numbers),
                path=display_text(shorten_home(str(path))),
            )
        )
    return contents


def execute_undo(*, dry_run: bool, yes: bool) -> None:
    """Revert the newest run in the undo journal after a person approves it.

    Undo asks unless `yes` is set, because it can move as many files as the run did. When standard
    output is not a terminal, it gets only one line per restored file, and every message goes to
    standard error.

    Args:
        dry_run (bool): Show what undo would do and change nothing. Wins over `yes`.
        yes (bool): Restore without asking.

    Raises:
        cappa.Exit: Always. The code is non-zero when the journal cannot be read or written, a file
            cannot go back, or nobody can approve the undo.
    """
    path = journal_path()
    terminal = detect_terminal()
    with nullcontext() if terminal.output_is_terminal else messages_on_stderr():
        contents = _read_journal_or_exit(path)
        if not contents.entries:
            pp.info(NOTHING_TO_UNDO_MESSAGE)
            exit_code = 0
        elif dry_run:
            exit_code = _preview_undo(contents.entries, terminal=terminal)
        else:
            exit_code = _undo_run(contents.entries, terminal=terminal, yes=yes, path=path)
    raise cappa.Exit(code=exit_code)


def _read_runs_to_list(*, keeps_journal: bool) -> tuple[RunSummary, ...]:
    """Read the journal without locking it, and say on standard error why there may be nothing to list.

    Args:
        keeps_journal (bool): Whether the settings keep an undo journal at all.

    Returns:
        tuple[RunSummary, ...]: The runs, newest first. Empty after a message that says why.

    Raises:
        cappa.Exit: If the journal cannot be read.
    """
    if not keeps_journal:
        pp.info(NO_RUNS_JOURNAL_OFF_MESSAGE)
        return ()

    contents = _read_journal_or_exit(journal_path(), skip_unfinished_last_line=True)
    if not contents.entries:
        pp.info(NO_RUNS_MESSAGE)
    return list_runs(contents.entries)


def execute_history(*, keeps_journal: bool) -> None:
    """List the runs in the undo journal, newest first, so a person sees what `undo` can still revert.

    It only reads, so it never waits for a running command. In a terminal each run is one aligned
    row. Otherwise standard output gets one line per run, and every message goes to standard error.

    Args:
        keeps_journal (bool): Whether the settings keep an undo journal. When False, nothing is
            listed even if an older journal is still on disk.

    Raises:
        cappa.Exit: If the journal cannot be read.
    """
    with messages_on_stderr():
        runs = _read_runs_to_list(keeps_journal=keeps_journal)
    if not runs:
        return

    if detect_terminal().output_is_terminal:
        print_history(runs, console=pp.console(), now=datetime.now().astimezone())
    else:
        write_history_lines(runs)
