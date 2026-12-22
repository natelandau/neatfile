"""Follow each file through the moves in the undo journal."""

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from neatfile.utils.paths import PathMatcher

from .journal import JournalEntry


@dataclass(frozen=True, order=True)
class _Relocation:
    """One end of a move that no entry records any more. At one time, files leave before others arrive."""

    time: datetime
    is_arrival: bool
    index: int


class FileHistory:
    """Say which file each journal entry is about, and which later entries moved that file again.

    Files are numbered. Only what the journal records counts, so no file is opened.

    Attributes:
        entries (tuple[JournalEntry, ...]): The entries, in file order.
        moved (list[int]): The file each entry moved.
        backed_up (dict[int, int]): The file each entry replaced and backed up.
        overwritten (dict[int, int]): The file each entry replaced without a backup, when another
            entry is about it.
        named_by (dict[Path, list[int]]): The entries with each destination.
        moved_from (dict[Path, list[int]]): The entries with each source.
    """

    def __init__(self, entries: Sequence[JournalEntry], *, matcher: PathMatcher) -> None:
        """Play the moves in order.

        Args:
            entries (Sequence[JournalEntry]): Every readable journal entry, in file order.
            matcher (PathMatcher): Tells which paths are the same place.
        """
        self.entries = tuple(entries)
        self.moved: list[int] = []
        self.backed_up: dict[int, int] = {}
        self.overwritten: dict[int, int] = {}
        self.place = matcher.representative
        self._changes: list[list[int]] = []
        self._holders: dict[Path, int] = {}
        self.named_by: dict[Path, list[int]] = defaultdict(list)
        self.moved_from: dict[Path, list[int]] = defaultdict(list)
        relocations = self._relocations()
        for index, entry in enumerate(self.entries):
            self._play(entry, index=index)
            self.named_by[self.place(entry.destination)].append(index)
            self.moved_from[self.place(entry.source)].append(index)
            for relocation in relocations.get(index, ()):
                self._relocate(relocation)

    def later_changes(self, file: int, *, index: int) -> list[int]:
        """List the entries after one that moved, replaced, or overwrote a file.

        Args:
            file (int): The number of the file.
            index (int): The place of the entry to start after.

        Returns:
            list[int]: Places of entries, oldest first.
        """
        return [change for change in self._changes[file] if change > index]

    def earlier_changes(self, file: int, *, index: int) -> list[int]:
        """List the entries before one that moved, replaced, or overwrote a file.

        Args:
            file (int): The number of the file.
            index (int): The place of the entry to start before.

        Returns:
            list[int]: Places of entries, newest first.
        """
        return [change for change in reversed(self._changes[file]) if change < index]

    def _new_file(self) -> int:
        self._changes.append([])
        return len(self._changes) - 1

    def _play(self, entry: JournalEntry, *, index: int) -> None:
        """Move one file, and the file it replaced."""
        file = self._holders.pop(self.place(entry.source), None)
        if file is None:
            file = self._new_file()
        landing = self.place(entry.landing)
        displaced = self._holders.pop(landing, None)
        if entry.backup is not None:
            if displaced is None:
                displaced = self._new_file()
            self.backed_up[index] = displaced
            self._holders[self.place(entry.backup)] = displaced
        elif displaced is not None:
            self.overwritten[index] = displaced
        if displaced is not None:
            self._changes[displaced].append(index)
        self.moved.append(file)
        self._changes[file].append(index)
        self._holders[landing] = file

    def _relocations(self) -> dict[int, list[_Relocation]]:
        """Group the moves that no entry records any more by the entry played before them.

        Undo removed their entries, so only their times tell where they belong.
        """
        relocations = [
            _Relocation(time=time, is_arrival=is_arrival, index=index)
            for index, entry in enumerate(self.entries)
            for time, is_arrival in ((entry.left_at, False), (entry.arrived_at, True))
            if time is not None
        ]
        if not relocations:
            return {}
        # The clock can go back between two runs, so each time counts for the entries before it too
        earliest = [entry.committed_at for entry in self.entries]
        for index in range(len(earliest) - 2, -1, -1):
            earliest[index] = min(earliest[index], earliest[index + 1])
        grouped: dict[int, list[_Relocation]] = defaultdict(list)
        for relocation in sorted(relocations):
            previous = bisect_right(earliest, relocation.time) - 1
            grouped[max(previous, relocation.index)].append(relocation)
        return grouped

    def _relocate(self, relocation: _Relocation) -> None:
        """Take a file from where its entry put it, or put it where it is now."""
        index = relocation.index
        file = self.moved[index]
        if relocation.is_arrival:
            if not self.entries[index].is_lost:
                self._holders[self.place(self.entries[index].destination)] = file
            return
        self._holders = {place: other for place, other in self._holders.items() if other != file}
        for change in self.later_changes(file, index=index):
            if self.overwritten.get(change) == file:
                del self.overwritten[change]
        self._changes[file] = [change for change in self._changes[file] if change <= index]


class UndoneEntries:
    """Track which entries an undo is done with, and keep the lines of the others true.

    A file can stay where an undone entry put it, because a person kept it or something has the
    path it would return to. The entry before that one then has to name the new place.
    """

    def __init__(self, history: FileHistory) -> None:
        """Start before the first entry is undone.

        Args:
            history (FileHistory): What the journal says about each file.
        """
        self._history = history
        self._undone: set[int] = set()
        self._rewritten: dict[int, JournalEntry] = {}
        self._rewritten_to: dict[Path, set[int]] = defaultdict(set)
        self._newest_remaining = len(history.entries) - 1
        self._newly_lost: list[JournalEntry] = []

    def entry(self, index: int) -> JournalEntry:
        """Return an entry as it is now.

        Args:
            index (int): The place of the entry in the journal.

        Returns:
            JournalEntry: The entry, with the place where its file is now.
        """
        return self._rewritten.get(index, self._history.entries[index])

    def is_undone(self, index: int) -> bool:
        """Report whether the entry left the journal.

        Args:
            index (int): The place of the entry in the journal.

        Returns:
            bool: True once `remove` was called for it.
        """
        return index in self._undone

    def remaining(self) -> list[JournalEntry]:
        """Return the entries that stay in the journal, in order.

        Returns:
            list[JournalEntry]: The entries as they are now.
        """
        entries = self._history.entries[: self._newest_remaining + 1]
        return [
            self._rewritten.get(index, entry)
            for index, entry in enumerate(entries)
            if index not in self._undone
        ]

    def remove(
        self,
        index: int,
        *,
        file_returned: bool,
        file_is_missing: bool,
        may_be_at_source: bool,
        backup_returns: bool,
    ) -> tuple[JournalEntry, ...]:
        """Take an entry out, and point older entries at the files it leaves behind.

        Args:
            index (int): The place of the entry in the journal.
            file_returned (bool): Whether its file is back at the original path.
            file_is_missing (bool): Whether its file is not where the entry says.
            may_be_at_source (bool): Whether its missing file could be the one at the original path,
                which another entry then no longer claims.
            backup_returns (bool): Whether the file it replaced goes back too.

        Returns:
            tuple[JournalEntry, ...]: The older entries whose files can no longer go back.
        """
        self._newly_lost = []
        entry = self.entry(index)
        file = self._history.moved[index]
        replaced = self._history.backed_up.get(index)
        self._undone.add(index)
        while self._newest_remaining in self._undone:
            self._newest_remaining -= 1
        if file_returned:
            if not entry.is_lost:
                self.release(entry.destination)
            self._return(file, index=index, path=entry.source)
        else:
            self._relocate(
                file,
                index=index,
                path=entry.destination,
                arrived_at=entry.arrived_at or entry.committed_at,
                # Another file can take the empty place later, and must not move in its stead
                is_lost=entry.is_lost or file_is_missing,
            )
            if not (entry.is_lost or file_is_missing):
                self._reuse(entry.destination, file=file)
            if may_be_at_source:
                self._give_up_others_at(entry.source, index=index, file=file)
        if replaced is not None and backup_returns:
            self._return(replaced, index=index, path=entry.landing)
        elif replaced is not None:
            self.leave_backup(index)
        if index in self._history.overwritten:
            # Nothing brings that file back, and another file can take its path later
            self._relocate(
                self._history.overwritten[index],
                index=index,
                path=None,
                arrived_at=entry.committed_at,
                is_lost=True,
            )
        return tuple(self._newly_lost)

    def leave_backup(self, index: int) -> None:
        """Point the entry of the file an entry replaced at the backup, where that file stays.

        Args:
            index (int): The place of the entry that replaced the file.
        """
        entry = self.entry(index)
        if entry.backup is not None:
            self._relocate(
                self._history.backed_up[index],
                index=index,
                path=entry.backup,
                arrived_at=entry.committed_at,
                is_lost=False,
            )

    def _return(self, file: int, *, index: int, path: Path) -> None:
        """Record that a file is back at a path it had before an entry."""
        if self._newest_remaining > index:
            # Read in order, the journal would say that a newer entry found the file here
            self._relocate(
                file,
                index=index,
                path=path,
                arrived_at=self._history.entries[self._newest_remaining].committed_at,
                is_lost=False,
            )
        self._reuse(path, file=file)
        # The path was free, so a file that another entry left there is gone
        self._give_up_others_at(path, index=index, file=file)

    def _give_up_others_at(self, path: Path, *, index: int, file: int) -> None:
        """Mark the entries that say another file than this one is at a path as lost."""
        undone_at = self._history.entries[index].committed_at
        for other in self._others_at(path, file=file):
            entry = self.entry(other)
            self._rewrite(
                other,
                replace(
                    entry,
                    landed=entry.landing,
                    left_at=entry.left_at or undone_at,
                    arrived_at=entry.arrived_at or undone_at,
                    is_lost=True,
                ),
            )

    def has_older_entry(self, index: int) -> bool:
        """Report whether an entry before this one is about the same file.

        Args:
            index (int): The place of the entry in the journal.

        Returns:
            bool: True when undoing an older entry needs to know where the file is.
        """
        earlier = self._history.earlier_changes(self._history.moved[index], index=index)
        return any(change not in self._undone for change in earlier)

    def is_taken_by_another(self, path: Path, *, index: int) -> bool:
        """Report whether the journal says that a path now has another file than the one of an entry.

        Args:
            path (Path): The path to look up.
            index (int): The place of the entry in the journal.

        Returns:
            bool: True when an entry that stays names the path for its own file.
        """
        return any(
            not self.entry(other).is_lost
            for other in self._others_at(path, file=self._history.moved[index])
        )

    def _others_at(self, path: Path, *, file: int) -> list[int]:
        """List the entries that say another file than this one is at a path."""
        place = self._history.place(path)
        named = {*self._history.named_by.get(place, ()), *self._rewritten_to.get(place, ())}
        return [
            other
            for other in named
            if self._history.moved[other] != file and self._leaves_file_at(other, place=place)
        ]

    def release(self, path: Path) -> None:
        """Forget that undo left a file at a path, because the path is free.

        Args:
            path (Path): The free path.
        """
        for other in self._history.moved_from.get(self._history.place(path), ()):
            if other not in self._undone and self.entry(other).source_reused:
                self._rewrite(other, replace(self.entry(other), source_reused=False))

    def _reuse(self, path: Path, *, file: int) -> None:
        """Remember in each entry that moved another file away from a path that this file has it now."""
        for other in self._history.moved_from.get(self._history.place(path), ()):
            if other not in self._undone and self._history.moved[other] != file:
                self._rewrite(other, replace(self.entry(other), source_reused=True))

    def _leaves_file_at(self, index: int, *, place: Path) -> bool:
        """Report whether the journal now says that the file of an entry is at a place."""
        later = self._history.later_changes(self._history.moved[index], index=index)
        return (
            index not in self._undone
            and self._history.place(self.entry(index).destination) == place
            and all(change in self._undone for change in later)
        )

    def _is_backup_again(self, path: Path, *, entry: JournalEntry, index: int) -> bool:
        """Report whether a path is the backup of an entry, and no entry after `index` names it."""
        place = self._history.place(path)
        if entry.backup is None or self._history.place(entry.backup) != place:
            return False
        named = (*self._history.moved_from.get(place, ()), *self._history.named_by.get(place, ()))
        return not any(other > index and other not in self._undone for other in named)

    def _rewrite(self, index: int, entry: JournalEntry) -> None:
        """Replace an entry that stays in the journal."""
        if entry.is_lost and not self.entry(index).is_lost:
            self._newly_lost.append(entry)
        self._rewritten[index] = entry
        self._rewritten_to[self._history.place(entry.destination)].add(index)

    def _relocate(
        self, file: int, *, index: int, path: Path | None, arrived_at: datetime, is_lost: bool
    ) -> None:
        """Rewrite the last entry before `index` that is about a file, if there is one."""
        left_at = self._history.entries[index].committed_at
        for earlier in self._history.earlier_changes(file, index=index):
            if earlier in self._undone:
                continue
            entry = self.entry(earlier)
            if self._history.moved[earlier] == file:
                self._rewrite(
                    earlier,
                    replace(
                        entry,
                        destination=path or entry.destination,
                        landed=entry.landing,
                        left_at=entry.left_at or left_at,
                        arrived_at=arrived_at,
                        is_lost=is_lost,
                    ),
                )
                return
            if self._history.backed_up.get(earlier) == file:
                if path is not None and self._is_backup_again(path, entry=entry, index=index):
                    return
                # The file left this backup, and undoing the entry must not look for it there
                self._rewrite(earlier, replace(entry, backup=None))
                # This entry replaced the file, so the file left its path here and not later
                left_at = entry.committed_at
