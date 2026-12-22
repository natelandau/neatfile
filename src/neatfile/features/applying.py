"""Move the planned files, record each move for undo, and report every failure."""

from collections.abc import Sequence
from contextlib import nullcontext
from pathlib import Path

from neatfile.models import ChangedFile, FailedFile, ResolvedFile, RunResult
from neatfile.utils.interrupts import InterruptFlag, stop_between_files
from neatfile.utils.paths import path_exists
from neatfile.views.progress import track

from .committing import MoveError, move_file, system_reason, with_backup_location
from .journal import JournalWriteError, RunRecorder
from .resolving import holds_other_file

NOT_FOUND_REASON = "not found"
JOURNAL_WRITE_FAILED_MESSAGE = "{error}. {source} was moved to {destination} but not recorded, so undo cannot reverse it. No more files were changed."


def _failure_reason(error: OSError | ValueError | RuntimeError) -> str:
    """Describe a failed move in words for the person running neatfile.

    Args:
        error (OSError | ValueError | RuntimeError): The error the move raised.

    Returns:
        str: The full text for a move that left files behind and for a refused move. The lower-case
            system message for an error from the operating system.
    """
    if isinstance(error, MoveError | ValueError | RuntimeError):
        return str(error)
    return system_reason(error)


def _is_missing(path: Path) -> bool:
    """Report whether nothing, not even a broken symbolic link, exists at `path`."""
    try:
        path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


def _not_found_failures(not_found: Sequence[Path]) -> list[FailedFile]:
    return [FailedFile(path=path, reason=NOT_FOUND_REASON, is_missing=True) for path in not_found]


def planned_result(files: Sequence[ResolvedFile], *, not_found: Sequence[Path]) -> RunResult:
    """Build the result a run would have, for a dry run, without touching any file.

    Args:
        files (Sequence[ResolvedFile]): Every resolved file of the run.
        not_found (Sequence[Path]): Paths named on the command line that do not exist.

    Returns:
        RunResult: Every file that would change, with no backups, the files left, and the paths
            not found.
    """
    return RunResult(
        changed=tuple(
            ChangedFile(file=file, backup=None, replaced=file.replaces_existing)
            for file in files
            if file.changes
        ),
        left=tuple(file for file in files if not file.included),
        failed=tuple(_not_found_failures(not_found)),
    )


def apply_changes(
    files: Sequence[ResolvedFile],
    *,
    not_found: Sequence[Path],
    recorder: RunRecorder | None,
    keep_backup: bool,
    progress_label: str = "Moving",
    interrupt: InterruptFlag | None = None,
) -> RunResult:
    """Move every file that changes, record each move, and report each failure.

    A file that cannot move never stops the others. Ctrl-C finishes the current file and stops
    before the next. A second Ctrl-C ends a slow copy, and that file counts as untouched. A change
    that cannot be recorded stops the run, because undo could not reverse later moves. The caller
    opens, closes, and trims the journal.

    Args:
        files (Sequence[ResolvedFile]): Every resolved file of the run, in the order to move them.
        not_found (Sequence[Path]): Paths named on the command line that do not exist.
        recorder (RunRecorder | None): The open journal, or None to record nothing.
        keep_backup (bool): Back up a different file that a move would replace.
        progress_label (str): What the line that shows the progress of a slow run calls the moves.
        interrupt (InterruptFlag | None): The flag of a `stop_between_files` block that the caller
            keeps open until the result is reported, or None to handle Ctrl-C only here.

    Returns:
        RunResult: What happened to every file.
    """
    to_move = [file for file in files if file.changes]
    changed: list[ChangedFile] = []
    failed: list[FailedFile] = []
    journal_error: str | None = None
    recorded = False
    tried = 0

    with (
        stop_between_files() if interrupt is None else nullcontext(interrupt) as flag,
        track(to_move, label=progress_label) as tracked,
    ):
        for file in tracked:
            if flag.raised or journal_error is not None:
                break
            tried += 1
            source = file.plan.source
            if _is_missing(source):
                failed.append(FailedFile(path=source, reason=NOT_FOUND_REASON, is_missing=True))
                continue
            try:
                # Only the folders are resolved: resolving the name would follow a symbolic link
                destination = file.destination.parent.resolve() / file.destination.name
            except (OSError, RuntimeError) as error:
                failed.append(FailedFile(path=source, reason=_failure_reason(error)))
                continue
            # A file can appear here after planning, so ask the disk rather than the plan
            replaced = holds_other_file(destination, source=source, exists=path_exists)
            try:
                backup = move_file(source=source, destination=destination, keep_backup=keep_backup)
            except (OSError, ValueError) as error:
                failed.append(FailedFile(path=source, reason=_failure_reason(error)))
                continue
            except KeyboardInterrupt:
                # Raised only while the file is still at its old path
                flag.raised = True
                tried -= 1
                break

            changed.append(ChangedFile(file=file, backup=backup, replaced=replaced))
            if recorder is None:
                continue
            try:
                recorder.record(source=source, destination=destination, backup=backup)
            except JournalWriteError as error:
                journal_error = with_backup_location(
                    message=JOURNAL_WRITE_FAILED_MESSAGE.format(
                        error=error, source=source, destination=destination
                    ),
                    destination=destination,
                    backup=backup,
                )
            else:
                recorded = True

    return RunResult(
        changed=tuple(changed),
        left=tuple(file for file in files if not file.included),
        failed=(*failed, *_not_found_failures(not_found)),
        untouched_count=len(to_move) - tried,
        interrupted=flag.raised,
        journal_error=journal_error,
        recorded=recorded,
    )
