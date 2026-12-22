"""Revert the newest run recorded in the undo journal.

The journal knows files only by path, so undo takes a file that a person put at the path of a missing
one for that file, unless the journal says that the path has another file.
"""

from collections import deque
from collections.abc import Generator, Sequence
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path

from neatfile.utils.interrupts import InterruptFlag, stop_between_files
from neatfile.utils.paths import PathMatcher, path_exists
from neatfile.views.progress import track

from .committing import move_file
from .file_history import FileHistory, UndoneEntries
from .journal import JournalEntry, JournalWriteError, WrittenJournal, write_journal

PUTTING_BACK_LABEL = "Putting back"
BOTH_COPIES_EXIST = "Copies now exist at both paths"


class UndoOutcome(StrEnum):
    """What happened, or would happen, to one journal entry during undo."""

    RESTORED = "restored"
    ALREADY_BACK = "already back"
    ORIGINAL_NAME_TAKEN = "original name taken"
    FOLDER_MISSING = "folder missing"
    NOT_FOUND = "not found"
    KEPT = "kept"
    LET_GO = "let go"
    REPLACED_BY_KEPT_FILE = "replaced by a kept file"
    LATER_CHANGE_STAYS = "later change stays"
    LOST = "lost"

    @property
    def removes_entry(self) -> bool:
        """Report whether the entry leaves the journal, because undo is done with it or can no longer act on it."""
        return self in {
            UndoOutcome.RESTORED,
            UndoOutcome.ALREADY_BACK,
            UndoOutcome.NOT_FOUND,
            UndoOutcome.KEPT,
            UndoOutcome.LET_GO,
            UndoOutcome.LOST,
        }

    @property
    def is_left_by_choice(self) -> bool:
        """Report whether the person chose that undo does nothing with the file and its backup."""
        return self in {UndoOutcome.KEPT, UndoOutcome.LET_GO}

    @property
    def returns_backup(self) -> bool:
        """Report whether undo also returns the file that the entry replaced."""
        return self in {
            UndoOutcome.RESTORED,
            UndoOutcome.ALREADY_BACK,
            UndoOutcome.NOT_FOUND,
            UndoOutcome.LOST,
        }

    @property
    def is_failure(self) -> bool:
        """Report whether the file is not where the person wanted it."""
        return not self.is_left_by_choice and self not in {
            UndoOutcome.RESTORED,
            UndoOutcome.ALREADY_BACK,
        }


@dataclass(frozen=True)
class MissingFolder:
    """A folder that undo did not find and needs before it can finish an entry.

    Attributes:
        path: The folder.
        file_path: Where the file of the entry is, or None when undo did not find it.
    """

    path: Path
    file_path: Path | None


@dataclass(frozen=True)
class UndoResult:
    """The outcome of undoing one journal entry.

    Attributes:
        entry: The entry, with the place its file has after a file of the same undo was kept.
        outcome: What happened to its file.
        backup_restored: Whether the file the run replaced was returned from its backup.
        backup_stays: Whether that file had to stay in its backup, because its path is taken.
        ended_undo_of: The original paths that older runs can no longer put a file back to.
        missing_folder: The folder that the entry waits for, or waited for until a person let its
            file go.
    """

    entry: JournalEntry
    outcome: UndoOutcome
    backup_restored: bool = False
    backup_stays: bool = False
    ended_undo_of: tuple[Path, ...] = ()
    missing_folder: MissingFolder | None = None


class UndoError(Exception):
    """Raise when a file, its backup, or the journal cannot be checked or updated, so undo stops before touching more files.

    `results` holds the entries handled before the failure, so the caller can report them.
    `predicted` holds what a preview predicted before the failure, while no file moved. Both are
    in the order of the run.
    """

    def __init__(self, message: str, *, entry: JournalEntry) -> None:
        super().__init__(message)
        self.entry = entry
        self.results: tuple[UndoResult, ...] = ()
        self.predicted: tuple[UndoResult, ...] = ()


class UndoInterruptedError(KeyboardInterrupt):
    """Raise when Ctrl-C stopped an undo, so the caller can report what is already done.

    Attributes:
        results (tuple[UndoResult, ...]): The entries handled before undo stopped, in the order
            of the run.
        untouched_count (int): How many entries of the run undo did not reach.
    """

    def __init__(
        self,
        *,
        results: Sequence[UndoResult],
        untouched_count: int,
    ) -> None:
        super().__init__()
        self.results = tuple(results)
        self.untouched_count = untouched_count


@contextmanager
def _undo_step(
    entry: JournalEntry,
    failure: str,
    *,
    errors: tuple[type[Exception], ...] = (OSError,),
    suffix: str = "",
) -> Generator[None]:
    """Turn a failed filesystem step into an `UndoError` naming what failed and why.

    Args:
        entry: The journal entry the step works on.
        failure: What could not be done, naming the paths involved.
        errors: The exception types that mean the step failed.
        suffix: Text appended after the cause.

    Raises:
        UndoError: If the step raises one of `errors`.
    """
    try:
        yield
    except errors as error:
        msg = f"{failure}: {error}{suffix}"
        raise UndoError(msg, entry=entry) from error


def newest_run(entries: Sequence[JournalEntry]) -> tuple[JournalEntry, ...]:
    """Select the entries of the most recent run, which is the one undo reverts next.

    Args:
        entries: Journal entries in file order.

    Returns:
        tuple[JournalEntry, ...]: Entries sharing the last entry's run ID, in file order. Empty when
            `entries` is empty.
    """
    return tuple(entries[index] for index in _newest_run_indexes(entries))


class _DiskChecks:
    """Remember what the disk said about each path, so many previews of one run ask only once."""

    def __init__(self) -> None:
        self.matcher = PathMatcher()
        self._existing: dict[Path, bool] = {}

    def exists(self, path: Path) -> bool:
        """Report whether a path existed at the first check.

        Raises:
            OSError: If `path` cannot be checked.
        """
        if path not in self._existing:
            self._existing[path] = path_exists(path)
        return self._existing[path]


class _Disk:
    """The real disk, for an undo that moves files."""

    def __init__(self, matcher: PathMatcher) -> None:
        self._matcher = matcher

    def exists(self, path: Path) -> bool:
        """Report whether a path exists.

        Raises:
            OSError: If `path` cannot be checked.
        """
        return path_exists(path)

    def is_out_of_reach(self, path: Path) -> bool:
        """Report whether the folder of a path is missing, so nobody can tell whether the path exists.

        The folder may be on a drive that is not connected.

        Raises:
            OSError: If `path` cannot be checked.
        """
        return not self.exists(path) and not self.exists(path.parent)

    def is_free(self, path: Path) -> bool:
        """Report whether the folder of a path is there and has nothing at that path.

        Raises:
            OSError: If `path` cannot be checked.
        """
        return not self.exists(path) and self.exists(path.parent)

    def is_same(self, path: Path, other: Path) -> bool:
        """Report whether the disk treats two paths as one."""
        return self._matcher.is_same(path, other)


class _PredictedDisk(_Disk):
    """The disk plus the moves a preview has already predicted, so each prediction sees the earlier ones."""

    def __init__(self, checks: _DiskChecks) -> None:
        super().__init__(checks.matcher)
        self._checks = checks
        self._place = checks.matcher.representative
        self._vacated: set[Path] = set()
        self._occupied: set[Path] = set()
        self._folders: set[Path] = set()

    def exists(self, path: Path) -> bool:
        """Report whether `path` exists once the predicted moves are applied.

        Raises:
            OSError: If `path` cannot be checked on disk.
        """
        place = self._place(path)
        if place in self._occupied or place in self._folders:
            return True
        if place in self._vacated:
            return False
        return self._checks.exists(path)

    def move(self, *, source: Path, destination: Path) -> None:
        """Record a predicted move so later predictions see `source` free and `destination` taken."""
        source, folder, destination = (
            self._place(path) for path in (source, destination.parent, destination)
        )
        self._occupied.discard(source)
        self._vacated.add(source)
        self._vacated.discard(destination)
        self._occupied.add(destination)
        # Undo creates the folders a file needs and never removes one
        if folder not in self._folders:
            self._folders.update({folder, *(self._place(parent) for parent in folder.parents)})


class _RunUndo:
    """Decide what happens to each entry of the newest run, for a preview and for the real undo.

    Call `decide` for each entry once, from the last to the first, and `remove` for each that
    leaves the journal.
    """

    def __init__(self, history: FileHistory, *, kept: frozenset[JournalEntry], disk: _Disk) -> None:
        self.undone = UndoneEntries(history)
        self._history = history
        self._disk = disk
        self._kept = kept
        for entry in history.entries:
            if entry.source_reused:
                # A path that cannot be checked stays marked, which only makes undo more careful
                with suppress(OSError):
                    if disk.is_free(entry.source):
                        self.undone.release(entry.source)

    def decide(self, index: int) -> UndoResult:
        """Say what undo does with one entry, without moving anything.

        Raises:
            UndoError: If a path of the entry cannot be checked.
        """
        entry = self.undone.entry(index)
        outcome = self._outcome(entry, index=index)
        missing_folder = self._missing_folder(outcome, index=index)
        if self._history.entries[index] in self._kept:
            outcome = UndoOutcome.KEPT if missing_folder is None else UndoOutcome.LET_GO
        elif missing_folder is not None:
            outcome = UndoOutcome.FOLDER_MISSING
        if entry.backup is None or not outcome.returns_backup:
            return UndoResult(entry=entry, outcome=outcome, missing_folder=missing_folder)
        with _undo_step(
            entry=entry, failure=f"Cannot check whether backup {entry.backup} still exists"
        ):
            # A later entry that stays can have moved the backup itself
            is_there = not self._stuck_changes(
                self._history.backed_up[index], index=index
            ) and self._disk.exists(entry.backup)
        returns = is_there and self._landing_is_free(entry, outcome=outcome)
        return UndoResult(
            entry=entry,
            outcome=outcome,
            backup_restored=returns,
            backup_stays=is_there and not returns,
        )

    def remove(self, index: int, result: UndoResult) -> UndoResult:
        """Take an entry out of the journal, and point older ones at the files it leaves behind.

        Returns:
            UndoResult: The result, with the files of older runs that this puts out of reach.

        Raises:
            UndoError: If a path of the entry cannot be checked.
        """
        is_missing = self._is_missing(result, index=index)
        is_back = result.outcome in {UndoOutcome.RESTORED, UndoOutcome.ALREADY_BACK} or (
            is_missing and self._is_already_back(result.entry, index=index)
        )
        lost = self.undone.remove(
            index,
            file_returned=is_back,
            file_is_missing=is_missing,
            may_be_at_source=is_missing and not is_back and self._source_exists(result.entry),
            backup_returns=result.backup_restored,
        )
        return replace(
            result,
            # An entry of the same run is reported by itself
            ended_undo_of=tuple(
                entry.source for entry in lost if entry.run_id != result.entry.run_id
            ),
        )

    def _is_already_back(self, entry: JournalEntry, *, index: int) -> bool:
        """Report whether a file that is not at its destination has its original path again.

        A person can move a file back, and undo can be cut off before it records a move. Any file
        at the original path counts, unless the journal says that it is another one.

        Raises:
            UndoError: If the path cannot be checked.
        """
        if entry.source_reused or self._disk.is_same(entry.source, entry.destination):
            return False
        return self._source_exists(entry) and not self.undone.is_taken_by_another(
            entry.source, index=index
        )

    def _source_exists(self, entry: JournalEntry) -> bool:
        """Report whether any file is at the original path of an entry.

        Raises:
            UndoError: If the path cannot be checked.
        """
        with _undo_step(entry=entry, failure=f"Cannot check whether {entry.source} exists"):
            return self._disk.exists(entry.source)

    def _is_missing(self, result: UndoResult, *, index: int) -> bool:
        """Report whether the file of an entry is gone from a folder that is there.

        Raises:
            UndoError: If the path cannot be checked.
        """
        if not result.outcome.is_left_by_choice:
            return result.outcome in {UndoOutcome.NOT_FOUND, UndoOutcome.LOST}
        if result.entry.is_lost:
            return True
        if self._stuck_changes(self._history.moved[index], index=index):
            return False
        path = result.entry.destination
        with _undo_step(entry=result.entry, failure=f"Cannot check whether {path} still exists"):
            return self._disk.is_free(path)

    def _stuck_changes(self, file: int, *, index: int) -> list[int]:
        """List the later entries about a file that are still in the journal."""
        later = self._history.later_changes(file, index=index)
        return [change for change in later if not self.undone.is_undone(change)]

    def _outcome(self, entry: JournalEntry, *, index: int) -> UndoOutcome:
        """Decide what would happen to the file of one entry if undo neither kept it nor waited.

        Raises:
            UndoError: If a path of the entry cannot be checked.
        """
        file = self._history.moved[index]
        if self._stuck_changes(file, index=index):
            return UndoOutcome.LATER_CHANGE_STAYS
        if entry.is_lost:
            outcome = UndoOutcome.LOST
        elif (held_by_kept := self._outcome_beside_kept_changes(file, index=index)) is not None:
            return held_by_kept
        else:
            outcome = self._outcome_on_disk(entry)
        if outcome in {UndoOutcome.LOST, UndoOutcome.NOT_FOUND} and self._is_already_back(
            entry, index=index
        ):
            return UndoOutcome.ALREADY_BACK
        return outcome

    def _missing_folder(self, outcome: UndoOutcome, *, index: int) -> MissingFolder | None:
        """Find a missing folder that could prove an outcome wrong, or that holds the replaced file.

        Undo would otherwise change the journal for good because a drive is not connected.

        Raises:
            UndoError: If a path cannot be checked.
        """
        entry = self.undone.entry(index)
        if outcome is UndoOutcome.FOLDER_MISSING:
            return MissingFolder(path=entry.destination.parent, file_path=None)
        file_path = {
            UndoOutcome.RESTORED: entry.destination,
            UndoOutcome.ALREADY_BACK: entry.source,
        }.get(outcome)
        with _undo_step(entry=entry, failure=f"Cannot check the folders of {entry.source}"):
            if (
                outcome.returns_backup
                and entry.backup is not None
                and self._disk.is_out_of_reach(entry.backup)
            ):
                return MissingFolder(path=entry.backup.parent, file_path=file_path)
            if self._disk.is_out_of_reach(entry.source) and self._must_know_source(
                outcome, index=index
            ):
                return MissingFolder(path=entry.source.parent, file_path=file_path)
        return None

    def _must_know_source(self, outcome: UndoOutcome, *, index: int) -> bool:
        """Report whether an outcome could be wrong when nobody can look at the original path."""
        entry = self.undone.entry(index)
        match outcome:
            case UndoOutcome.RESTORED:
                return self.undone.is_taken_by_another(entry.source, index=index)
            case UndoOutcome.NOT_FOUND | UndoOutcome.LOST:
                # Only an older entry of the file has something to lose
                return not entry.source_reused and self.undone.has_older_entry(index)
            case _:
                return False

    def _outcome_beside_kept_changes(self, file: int, *, index: int) -> UndoOutcome | None:
        """Decide what a later change that the person keeps in this undo means for a file, if any does."""
        kept_changes = [
            change
            for change in self._history.later_changes(file, index=index)
            if self._history.entries[change] in self._kept
        ]
        if not kept_changes:
            return None
        if any(self._history.moved[change] == file for change in kept_changes):
            return UndoOutcome.LATER_CHANGE_STAYS
        return UndoOutcome.REPLACED_BY_KEPT_FILE

    def _outcome_on_disk(self, entry: JournalEntry) -> UndoOutcome:
        """Decide whether a file that no other entry holds back can go back.

        Raises:
            UndoError: If a path cannot be checked, such as a folder without permission.
        """
        with _undo_step(
            entry=entry,
            failure=f"Cannot check whether {entry.destination} can be moved back to {entry.source}",
        ):
            if self._disk.is_free(entry.destination):
                return UndoOutcome.NOT_FOUND
            if self._disk.is_out_of_reach(entry.destination):
                return UndoOutcome.FOLDER_MISSING
            if self._disk.exists(entry.source) and not self._disk.is_same(
                entry.source, entry.destination
            ):
                return UndoOutcome.ORIGINAL_NAME_TAKEN
        return UndoOutcome.RESTORED

    def _landing_is_free(self, entry: JournalEntry, *, outcome: UndoOutcome) -> bool:
        """Report whether a replaced file could go back to its path once the entry is undone.

        Raises:
            UndoError: If the path cannot be checked.
        """
        if outcome is UndoOutcome.RESTORED:
            if self._disk.is_same(entry.source, entry.landing):
                return False
            if self._disk.is_same(entry.destination, entry.landing):
                return True
        with _undo_step(entry=entry, failure=f"Cannot check whether {entry.landing} is free"):
            return not self._disk.exists(entry.landing)


class UndoPreview:
    """Predict the undo of the newest run again after each choice, asking the disk about a path once."""

    def __init__(self, entries: Sequence[JournalEntry]) -> None:
        """Read what the journal says about each file.

        Args:
            entries: Every readable journal entry, in file order.
        """
        self._checks = _DiskChecks()
        self._history = FileHistory(entries, matcher=self._checks.matcher)
        self._run_indexes = _newest_run_indexes(entries)

    def is_same_path(self, path: Path, other: Path) -> bool:
        """Report whether the disk treats two paths as one, such as names in another letter case.

        Args:
            path: One absolute path.
            other: The other absolute path.

        Returns:
            bool: True when both name the same place.
        """
        return self._checks.matcher.is_same(path, other)

    def predict(self, *, kept: frozenset[JournalEntry]) -> tuple[UndoResult, ...]:
        """Say what undo would do with each entry of the newest run when some files are kept.

        Args:
            kept: Entries that leave the journal while their files stay as they are. Those of
                older runs are ignored.

        Returns:
            tuple[UndoResult, ...]: One predicted result per entry, in the order of the run. Undo
                handles them from the last, and each prediction sees the moves predicted after it
                in the run.

        Raises:
            UndoError: If a path cannot be checked. Its `predicted` lists the entries predicted
                before the failure.
        """
        disk = _PredictedDisk(self._checks)
        run = _RunUndo(self._history, kept=kept, disk=disk)
        # Undo works from the last file to the first, so each result goes before the earlier ones
        results: deque[UndoResult] = deque()
        try:
            for index in reversed(self._run_indexes):
                result = run.decide(index)
                if result.outcome.removes_entry:
                    result = run.remove(index, result)
                entry = result.entry
                if result.outcome is UndoOutcome.RESTORED:
                    disk.move(source=entry.destination, destination=entry.source)
                if result.backup_restored and entry.backup is not None:
                    disk.move(source=entry.backup, destination=entry.landing)
                results.appendleft(result)
        except UndoError as error:
            error.predicted = tuple(results)
            raise
        return tuple(results)


def _newest_run_indexes(entries: Sequence[JournalEntry]) -> list[int]:
    """Return the places of the entries of the most recent run, which shares the last entry's run ID."""
    if not entries:
        return []
    run_id = entries[-1].run_id
    return [index for index, entry in enumerate(entries) if entry.run_id == run_id]


def preview_newest_run(
    entries: Sequence[JournalEntry], *, kept: frozenset[JournalEntry] = frozenset()
) -> tuple[UndoResult, ...]:
    """Predict what undo would do with each entry of the newest run without moving anything, for dry runs.

    Args:
        entries: Every readable journal entry, in file order.
        kept: Entries that leave the journal while their files stay as they are. Those of
            older runs are ignored.

    Returns:
        tuple[UndoResult, ...]: One predicted result per entry of the newest run, in the order of
            the run.
    """
    return UndoPreview(entries).predict(kept=kept)


class _JournalUndo:
    """Move the files of the newest run back, and keep the journal true after every step."""

    def __init__(
        self,
        entries: Sequence[JournalEntry],
        *,
        path: Path,
        kept: frozenset[JournalEntry],
    ) -> None:
        matcher = PathMatcher()
        # Undo works from the last file to the first, so each result goes before the earlier ones
        self.results: deque[UndoResult] = deque()
        self._disk = _Disk(matcher)
        self._run = _RunUndo(FileHistory(entries, matcher=matcher), kept=kept, disk=self._disk)
        self._path = path
        self._written: WrittenJournal | None = None

    def _write_journal(self) -> None:
        """Write the entries that stay.

        Raises:
            JournalWriteError: If the journal cannot be written. It is then as it was before.
        """
        self._written = write_journal(
            path=self._path, entries=self._run.undone.remaining(), previous=self._written
        )

    def undo_entry(self, index: int) -> None:
        """Revert one entry, then return the file it replaced.

        The result joins `results` once the file is moved back and the journal line is removed, so a
        failure in a later step still reports it.

        The journal is rewritten before the backup returns. Otherwise a failed rewrite would leave
        an entry whose destination holds the backup, and the next undo would move that file instead.
        When the rewrite fails, the file moves to its destination again, where its entry says it is.

        Raises:
            UndoError: If a step fails.
        """
        result = self._run.decide(index)
        if not result.outcome.removes_entry:
            self.results.appendleft(result)
            return
        # Checked before the move, because both paths can be one file afterward
        result = self._run.remove(index, result)
        done = replace(result, backup_restored=False)
        was_moved = result.outcome is UndoOutcome.RESTORED and self._restore_file(result.entry)
        try:
            self._write_journal()
        except JournalWriteError as error:
            if was_moved:
                self._move_again(result.entry, done=done, journal_error=error)
            raise UndoError(str(error), entry=result.entry) from error
        self.results.appendleft(done)
        if result.backup_restored and self._restore_backup(index, entry=result.entry):
            self.results[0] = result

    def _restore_file(self, entry: JournalEntry) -> bool:
        """Move the file back to its original path, recreating the original folder if needed.

        Returns:
            bool: Whether the file moved. False when it had the original path already.

        Raises:
            UndoError: If the file cannot be moved.
        """
        # A kept change can have returned the file already, to a folder in another letter case
        if entry.source.name == entry.destination.name and self._disk.is_same(
            entry.source, entry.destination
        ):
            return False
        with _undo_step(
            entry=entry,
            failure=f"Cannot move {entry.destination} back to {entry.source}",
            errors=(OSError, ValueError),
        ):
            entry.source.parent.mkdir(parents=True, exist_ok=True)
            move_file(source=entry.destination, destination=entry.source, keep_backup=False)
        return True

    def _move_again(
        self, entry: JournalEntry, *, done: UndoResult, journal_error: JournalWriteError
    ) -> None:
        """Return a file to where its entry says it is, after its move could not be recorded.

        Raises:
            UndoError: If the file cannot be moved, or a second Ctrl-C ended its copy. The file then
                counts as restored.
        """
        try:
            if path_exists(entry.destination) and not self._disk.is_same(
                entry.source, entry.destination
            ):
                msg = f"{entry.destination} already exists"
                raise FileExistsError(msg)
            move_file(source=entry.source, destination=entry.destination, keep_backup=False)
        except (OSError, ValueError, KeyboardInterrupt) as error:
            self.results.appendleft(done)
            cause = str(error) or "Ctrl-C"
            msg = _unrecorded_move_message(entry, journal_error=journal_error, cause=cause)
            raise UndoError(msg, entry=entry) from error

    def _restore_backup(self, index: int, *, entry: JournalEntry) -> bool:
        """Return the file the run replaced from its backup, if the backup still exists.

        Never overwrites: the backup stays in place when something already has its path. The journal
        then follows the file, so a later undo finds it in the backup.

        Raises:
            UndoError: If the backup cannot be returned.
        """
        if entry.backup is None:
            return False
        try:
            return self._move_backup(backup=entry.backup, entry=entry)
        except (UndoError, KeyboardInterrupt) as error:
            if isinstance(error, KeyboardInterrupt):
                # No message of its own names the backup
                self.results[0] = replace(self.results[0], backup_stays=True)
            self._run.undone.leave_backup(index)
            with suppress(OSError):
                if self._disk.is_free(entry.landing):
                    self._run.undone.release(entry.landing)
            try:
                self._write_journal()
            except JournalWriteError as journal_error:
                cause = str(error) or f"Backup {entry.backup} was left in place"
                msg = f"{cause}. {journal_error}"
                raise UndoError(msg, entry=entry) from error
            raise

    def _move_backup(self, *, backup: Path, entry: JournalEntry) -> bool:
        """Move a backup to the path of the file it holds, and report whether it was there.

        Raises:
            UndoError: If the backup cannot be moved.
        """
        failure = f"Cannot restore backup {backup} to {entry.landing}"
        with _undo_step(entry=entry, failure=failure, suffix=". The backup was left in place"):
            if not path_exists(backup):
                return False
            is_taken = path_exists(entry.landing)
        if is_taken:
            msg = f"{failure}: {entry.landing} already exists. The backup was left in place"
            raise UndoError(msg, entry=entry)
        with _undo_step(entry=entry, failure=failure, errors=(OSError, ValueError)):
            entry.landing.parent.mkdir(parents=True, exist_ok=True)
            move_file(source=backup, destination=entry.landing, keep_backup=False)
        return True


def _unrecorded_move_message(
    entry: JournalEntry, *, journal_error: JournalWriteError, cause: str
) -> str:
    """Say where a file is that undo moved back, and could neither record nor move again."""
    try:
        is_copied = entry.source != entry.destination and all(
            path_exists(path) for path in (entry.source, entry.destination)
        )
    except OSError:
        # The causes below already name both paths
        is_copied = False
    sentences = [
        f"Moved {entry.destination} back to {entry.source}",
        str(journal_error),
        f"Cannot move the file to {entry.destination} again: {cause.rstrip('.')}",
        *([BOTH_COPIES_EXIST] if is_copied else []),
        "Its entry stays in the journal",
    ]
    msg = ". ".join(sentences)
    if entry.backup is not None:
        msg += f", and the backup {entry.backup} was not returned to {entry.landing}"
    return msg


def undo_newest_run(
    entries: Sequence[JournalEntry],
    *,
    path: Path,
    kept: frozenset[JournalEntry] = frozenset(),
    interrupt: InterruptFlag | None = None,
) -> tuple[UndoResult, ...]:
    """Revert the newest run in the journal so a bad batch of renames and moves can be reversed.

    Entries are reverted in reverse commit order so a name freed and reused within the run unwinds
    correctly. After each entry that is restored or whose file is gone, the journal is rewritten
    without it, so an interrupted undo leaves the journal matching the files on disk, and the file
    the entry replaced returns from its backup. Entries that cannot be restored stay for a later
    undo. A kept entry leaves the journal too, also when it waits for a missing folder, but its file
    and backup stay where they are, and the older entry of a file it moved or replaced then names
    the place that file has now.

    Ctrl-C finishes the current entry, with its backup, and stops before the next. A second Ctrl-C
    ends a slow copy, and that file counts as untouched.

    Every rewrite drops damaged journal lines, so warn the user about them before calling this.

    Args:
        entries: Every readable journal entry, in file order, as read from `path`.
        path: Journal file to rewrite.
        kept: Entries that leave the journal while their files stay as they are. Those of
            older runs are ignored.
        interrupt: The flag of a `stop_between_files` block that the caller keeps open until the
            results are reported, or None to handle Ctrl-C only here.

    Returns:
        tuple[UndoResult, ...]: One result per entry of the run, in the order of the run.

    Raises:
        UndoError: If a path cannot be checked or a file cannot be moved back, which keeps its
            entry, its backup cannot be returned, which removes the entry, or the journal cannot be
            rewritten. Its `results` lists the entries handled before the failure, and the failing
            entry too when its file was already moved back or its line removed.
        UndoInterruptedError: If Ctrl-C stopped the undo.
    """
    run_indexes = _newest_run_indexes(entries)
    with stop_between_files() if interrupt is None else nullcontext(interrupt) as flag:
        undo = _JournalUndo(entries, path=path, kept=kept)
        try:
            with track(run_indexes[::-1], label=PUTTING_BACK_LABEL) as tracked:
                for index in tracked:
                    if flag.raised:
                        break
                    undo.undo_entry(index)
        except UndoError as error:
            error.results = tuple(undo.results)
            raise
        except KeyboardInterrupt:
            # Raised only while the file, or the backup of the last result, is where it was
            flag.raised = True
    if flag.raised:
        raise UndoInterruptedError(
            results=undo.results, untouched_count=len(run_indexes) - len(undo.results)
        )
    return tuple(undo.results)
