"""Run random moves and undos on real files, and check each undo against what every file holds."""

import os
import random
import signal
from collections import defaultdict
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from neatfile.features import undoing
from neatfile.features.committing import move_file
from neatfile.features.journal import (
    JournalEntry,
    JournalWriteError,
    WrittenJournal,
    read_journal,
    write_journal,
)
from neatfile.features.undoing import (
    UndoError,
    UndoInterruptedError,
    UndoOutcome,
    UndoResult,
    newest_run,
    preview_newest_run,
    undo_newest_run,
)

NAMES = ("a.txt", "A.txt", "b.txt", "B.txt", "c.txt", "s.txt", "S.txt", "t.txt", "T.txt")
DRIVE = "tray"
FOLDERS = ("box", "Box", DRIVE)
_CUTS = (None, None, None, "ctrl-c", "ctrl-c twice", "ctrl-c twice after the move", "failed write")
_START = datetime(2026, 1, 1, tzinfo=UTC)


@dataclass
class UndoSimulation:
    """Hold the files, the journal, and which content each journal line is about.

    Every file holds unique text, so a file is known by its content wherever it goes. A line is
    known by its time, which an undo never changes.
    """

    root: Path
    seed: int
    ignores_case: bool = field(init=False)
    owners: dict[datetime, str] = field(default_factory=dict)
    replaced: dict[datetime, str] = field(default_factory=dict)
    has_interference: bool = False
    disputed: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        """Make the folder, and find out whether its disk tells letter case apart."""
        self.random = random.Random(self.seed)
        self.root.mkdir(parents=True)
        self.journal = self.root / "journal.jsonl"
        self.files = self.root / "files"
        self.files.mkdir()
        (self.files / "probe").touch()
        self.ignores_case = (self.files / "PROBE").exists()
        (self.files / "probe").unlink()

    def play(self) -> None:
        """Make runs and undo them one by one, mixing in new runs, until the journal is empty."""
        allows_interference = self.random.random() < 0.7
        for number in range(6):
            self._create_file(f"start {number}")
        initial = self.snapshot()
        for number in range(self.random.randint(2, 5)):
            self._run(f"run-{number}")
        for step in range(40):
            if not read_journal(self.journal).entries:
                break
            if allows_interference and step < 25:
                self._interfere(step)
            entries = read_journal(self.journal).entries
            # An undo that cannot finish a run would otherwise come back to it forever
            is_last_resort = step > 25
            cut = None if is_last_resort else self.random.choice(_CUTS)
            # Only the undo right after it can still tell which file came back
            is_drive_away = not is_last_resort and self.random.random() < 0.2
            is_undisturbed = cut is None and not is_drive_away
            if allows_interference and is_undisturbed and self.random.random() < 0.3:
                self._move_back_by_hand(entries)
            self._undo(
                entries,
                keep_chance=1.0 if is_last_resort else 0.3 * allows_interference,
                cut=cut,
                is_drive_away=is_drive_away,
            )
        assert read_journal(self.journal).entries == ()
        if not self.has_interference:
            surviving = {
                content: place for content, place in initial.items() if content in self.snapshot()
            }
            assert self.snapshot() == surviving, self.seed

    def snapshot(self) -> dict[str, str]:
        """Map the content of every file to where it is, while every folder is connected."""
        return {
            path.read_text(): self._place(path) for path in self.files.rglob("*") if path.is_file()
        }

    def _place(self, path: Path) -> str:
        """Return a path in a form that is equal for paths the disk treats as one."""
        return str(path).lower() if self.ignores_case else str(path)

    def _random_path(self) -> Path:
        return self.files / self.random.choice(FOLDERS) / self.random.choice(NAMES)

    def _create_file(self, content: str) -> None:
        path = self._random_path()
        if not path.exists():
            path.parent.mkdir(exist_ok=True)
            path.write_text(content)

    def _create_newcomer(self, content: str) -> None:
        """Add a file no journal line is about.

        A line knows its file only by path, so a newcomer at a path of a missing file would pass
        for that file.
        """
        entries = read_journal(self.journal).entries
        named = {
            self._place(path)
            for entry in entries
            for path in (entry.destination, entry.landing, entry.backup)
            if path is not None
        }
        path = self._random_path()
        if self._place(path) not in named and not path.exists():
            path.parent.mkdir(exist_ok=True)
            path.write_text(content)

    def _interfere(self, step: int) -> None:
        """Do what a person can do between two undos, without a journal line."""
        chance = self.random.random()
        if chance < 0.15:
            self.has_interference = True
            self._create_newcomer(f"newcomer {step}")
        elif chance < 0.25:
            self.has_interference = True
            files = sorted(path for path in self.files.rglob("*") if path.is_file())
            if files:
                self.random.choice(files).unlink()
        elif chance < 0.45:
            self._run(f"late-{step}")

    def _move_back_by_hand(self, entries: Sequence[JournalEntry]) -> None:
        """Reverse one move of the newest run without telling the journal.

        Not after a file was deleted or overwritten: when the journal still expects that file at the
        path, undo cannot tell which of the two is there, and moves neither.
        """
        if not {*self.owners.values(), *self.replaced.values()} <= self.snapshot().keys():
            return
        entry = self.random.choice(newest_run(entries))
        is_at_destination = self.snapshot().get(self.owners[entry.committed_at]) == self._place(
            entry.destination
        )
        if is_at_destination and not entry.source.exists():
            self.has_interference = True
            entry.destination.rename(entry.source)

    @contextmanager
    def _drive_away(self, *, is_away: bool) -> Generator[None]:
        """Take a folder away as if its drive was not connected, so nothing can create it again."""
        drive, away = self.files / DRIVE, self.root / "away"
        # Root ignores the permission that stands for the mount point
        if not is_away or not drive.exists() or os.geteuid() == 0:
            yield
            return
        drive.rename(away)
        self.files.chmod(0o555)
        try:
            yield
        finally:
            self.files.chmod(0o755)
            away.rename(drive)

    @contextmanager
    def _cut_short(self, cut: str | None) -> Generator[None]:
        """Press Ctrl-C at one of the first moves of an undo, or fail one of its journal writes."""
        remaining = self.random.randint(1, 3)

        def _is_now() -> bool:
            nonlocal remaining
            remaining -= 1
            return remaining == 0

        def _move(source: Path, destination: Path, *, keep_backup: bool) -> None:
            is_now = cut is not None and cut.startswith("ctrl-c") and _is_now()
            presses = 0 if not is_now else 1 if cut == "ctrl-c" else 2
            if cut == "ctrl-c twice after the move":
                move_file(source=source, destination=destination, keep_backup=keep_backup)
            for _ in range(presses):
                signal.raise_signal(signal.SIGINT)
            if cut != "ctrl-c twice after the move":
                move_file(source=source, destination=destination, keep_backup=keep_backup)

        def _write(
            path: Path,
            entries: Sequence[JournalEntry],
            *,
            previous: WrittenJournal | None = None,
        ) -> WrittenJournal:
            if cut == "failed write" and _is_now():
                raise JournalWriteError(path, OSError("disk full"))
            return write_journal(path, entries, previous=previous)

        with (
            patch.object(undoing, "move_file", _move),
            patch.object(undoing, "write_journal", _write),
        ):
            yield

    def _run(self, run_id: str) -> None:
        """Move some files, each one once, and record every move."""
        moved: set[str] = set()
        entries = list(read_journal(self.journal).entries)
        for _ in range(self.random.randint(1, 4)):
            sources = sorted(
                path
                for path in self.files.rglob("*")
                if path.is_file() and path.read_text() not in moved
            )
            if not sources:
                break
            source, destination = self.random.choice(sources), self._random_path()
            content = source.read_text()
            moved.add(content)
            is_same_file = self._place(source) == self._place(destination)
            if is_same_file and source.name == destination.name:
                continue
            time = _START + timedelta(seconds=len(self.owners))
            backup = None
            if destination.exists() and not is_same_file:
                moved.add(destination.read_text())
                if self.random.random() < 0.75:
                    backup = destination.with_name(f"{destination.name}.{len(self.owners)}.bak")
                    self.replaced[time] = destination.read_text()
                    destination.rename(backup)
            destination.parent.mkdir(exist_ok=True)
            move_file(source=source, destination=destination, keep_backup=False)
            self.owners[time] = content
            entries.append(
                JournalEntry(
                    run_id=run_id,
                    committed_at=time,
                    source=source,
                    destination=destination,
                    backup=backup,
                )
            )
        write_journal(self.journal, entries)

    def _undo(
        self,
        entries: Sequence[JournalEntry],
        *,
        keep_chance: float,
        cut: str | None,
        is_drive_away: bool,
    ) -> None:
        """Undo the newest run with some files kept, and check every file and every line."""
        run = newest_run(entries)
        kept = frozenset(entry for entry in run if self.random.random() < keep_chance)
        self.has_interference = self.has_interference or bool(kept)
        before = self.snapshot()

        results: tuple[UndoResult, ...]
        with self._drive_away(is_away=is_drive_away), self._cut_short(cut):
            predicted = preview_newest_run(entries, kept=kept)
            try:
                results = undo_newest_run(entries, path=self.journal, kept=kept)
            except (UndoError, UndoInterruptedError) as stop:
                assert cut is not None or is_drive_away, self.seed
                results = stop.results
            else:
                assert predicted == results, self.seed

        expected = dict(before)
        # A move that Ctrl-C stopped can leave a backup that no entry is about
        self.has_interference = self.has_interference or cut == "ctrl-c twice"
        # An undo that was cut short did not reach the first entries of the run. Undo works from
        # the last file to the first, and each step below sees the ones before it
        handled = zip(results, run[len(run) - len(results) :], strict=True)
        for result, original in reversed(list(handled)):
            is_left_by_choice = result.outcome in {UndoOutcome.KEPT, UndoOutcome.LET_GO}
            assert is_left_by_choice == (original in kept), self.seed
            time = original.committed_at
            if result.outcome is UndoOutcome.RESTORED:
                assert self.owners[time] in before, self.seed
                expected[self.owners[time]] = self._place(original.source)
            own = self.owners[time]
            if result.outcome in {UndoOutcome.NOT_FOUND, UndoOutcome.LOST}:
                assert own not in before or own in self.disputed, self.seed
            is_kept_but_missing = is_left_by_choice and (own not in before or own in self.disputed)
            if result.outcome in {UndoOutcome.NOT_FOUND, UndoOutcome.LOST} or is_kept_but_missing:
                # The missing file could be the one at its original path, which nobody claims now
                place = self._place(original.source)
                self.disputed.update(
                    content for content, other in expected.items() if other == place
                )
                self.has_interference = self.has_interference or bool(self.disputed)
            if result.backup_restored:
                expected[self.replaced[time]] = self._place(original.landing)
        after = self.snapshot()
        assert after == expected, self.seed
        for original in kept:
            content = self.owners[original.committed_at]
            # An undone change of the same run can hold a kept file in its backup, and returns it
            assert after.get(content) in {before.get(content), expected.get(content)}, self.seed
            if after.get(content) != before.get(content):
                assert after[content] == self._place(original.landing), self.seed
        self._check_remaining_lines(after)

    def _check_remaining_lines(self, after: dict[str, str]) -> None:
        """Check that each line leads to its own file once the lines after it are undone."""
        contents = defaultdict(set)
        for content, place in after.items():
            contents[place].add(content)
        given_up: set[str] = set()
        for entry in reversed(read_journal(self.journal).entries):
            own = self.owners[entry.committed_at]
            if entry.is_lost and own in self.disputed:
                given_up.add(own)
            elif own in after and own not in given_up:
                assert not entry.is_lost, self.seed
                place = self._place(entry.destination)
                assert own in contents[place], (self.seed, entry, own, after)
                contents[place].remove(own)
                contents[self._place(entry.source)].add(own)
            other = self.replaced.get(entry.committed_at)
            if entry.backup is not None and other in after and other not in given_up:
                place = self._place(entry.backup)
                assert other in contents[place], (self.seed, entry, other, after)
                contents[place].remove(other)
                contents[self._place(entry.landing)].add(other)
