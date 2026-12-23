"""Plain data that describes what neatfile plans to do to a file."""

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path

from .project import Project


class DateSource(StrEnum):
    """Name where a date used in a new filename came from."""

    NAME = "name"
    OPTION = "option"
    PHOTO = "photo"
    PDF = "pdf"
    DOCUMENT = "document"
    CREATED = "created"
    MODIFIED = "modified"
    PERSON = "person"

    @property
    def is_timestamp(self) -> bool:
        """Report whether the date is a file timestamp rather than a date read from content."""
        return self in {DateSource.CREATED, DateSource.MODIFIED}


@dataclass(frozen=True)
class FileDate:
    """Hold a date read from a file itself and where it came from."""

    value: datetime
    source: DateSource


@dataclass(frozen=True)
class PlannedDate:
    """Describe the date cleaning wrote into a new filename.

    Attributes:
        text (str): The date as written in the new name.
        value (date): The calendar day used. A period such as a month is its first day.
        source (DateSource): Where the date came from.
        matched_text (str | None): The date as written in the original name, when it came from there.
        other_reading (date | None): The day an ambiguous numeric date means under the other
            day/month order, or None when the date reads one way only.
    """

    text: str
    value: date
    source: DateSource
    matched_text: str | None = None
    other_reading: date | None = None


@dataclass(frozen=True)
class FolderChoice:
    """Describe one project folder that matches a file.

    Attributes:
        path (Path): The resolved folder path.
        score (float): How well the folder matches, from 0.0 to 1.0.
        matched_terms (tuple[str, ...]): The folder terms that matched the filename.
    """

    path: Path
    score: float
    matched_terms: tuple[str, ...]


@dataclass(frozen=True)
class FilePlan:
    """Hold everything planned for one file before the user decides anything.

    Attributes:
        source (Path): The file's absolute path, with its parent resolved.
        name (str): The planned filename. For a file no folder matches, the cleaned name.
        separator (str): The word separator the original name used.
        date (PlannedDate | None): The date written into the planned name, if any.
        date_text (str): The date as written in the planned name, or an empty string. For a run
            that only sorts it is the date already in the current name.
        removed_words (tuple[str, ...]): The words cleaning removed from the name.
        folders (tuple[FolderChoice, ...]): Every matching folder, best first. Empty when none match
            or the run does not sort.
        tied_count (int): How many folders tie for best, or 0 when there is no tie. A file that
            already sits in a tied folder has no tie.
        needs_folder (bool): Whether the run sorts and no folder matches.
        project (Project | None): The project the file is matched to, if any.
        needs_project (bool): Whether the file stays untouched until a person chooses a project for
            it, or cleans it without one.
        suggested_name (str): The clean name to offer for a file that stays untouched until then, or an
            empty string when there is none to offer or `name` is that name.
        keep_backup (bool): Whether a different file that the change replaces is backed up.
    """

    source: Path
    name: str
    separator: str
    date: PlannedDate | None
    date_text: str
    removed_words: tuple[str, ...]
    folders: tuple[FolderChoice, ...]
    tied_count: int
    needs_folder: bool
    project: Project | None = None
    needs_project: bool = False
    suggested_name: str = ""
    keep_backup: bool = True

    @property
    def is_renamed_only(self) -> bool:
        """Report whether the file can get another name but stays in its folder, as in a `clean` run."""
        return self.project is None and not self.needs_project

    @property
    def best_folder(self) -> Path:
        """Return the folder that matches best, or the file's own when none matches."""
        return self.folders[0].path if self.folders else self.source.parent


@dataclass(frozen=True)
class RunPlan:
    """Hold the plan for every file of one run.

    Attributes:
        files (tuple[FilePlan, ...]): One plan per distinct file, in path order.
        not_found (tuple[Path, ...]): Paths named on the command line that do not exist.
        ignored_count (int): Files and folders skipped by an ignore rule or as symbolic links.
        sorts (bool): Whether the run moves files into the folders of a project.
        cleans (bool): Whether the run cleans filenames.
    """

    files: tuple[FilePlan, ...]
    not_found: tuple[Path, ...]
    ignored_count: int
    sorts: bool
    cleans: bool


class LeftReason(StrEnum):
    """Name why a file is left where it is."""

    SKIPPED = "skipped"
    NO_FOLDER = "no_folder"
    FOLDERS_TIED = "folders_tied"
    NO_PROJECT = "no_project"


@dataclass(frozen=True)
class Decision:
    """Hold what will happen to one file, which the user can change.

    Attributes:
        name (str): The filename to give the file.
        folder (Path): The folder to put the file in.
        left (LeftReason | None): Why the file is left alone, or None when it is included.
    """

    name: str
    folder: Path
    left: LeftReason | None = None


@dataclass(frozen=True)
class ResolvedFile:
    """Hold where one file ends up once every decision and name clash is settled.

    Attributes:
        plan (FilePlan): What was planned for the file.
        decision (Decision): What the user chose for the file.
        destination (Path): The file's final path. The file's own source when it is left.
        numbered_from (str | None): The name that another file already held, when a number was
            added to avoid it, or None when the name is unchanged.
        replaces_existing (bool): Whether the destination holds a different file now.
    """

    plan: FilePlan
    decision: Decision
    destination: Path
    numbered_from: str | None
    replaces_existing: bool

    @property
    def included(self) -> bool:
        """Report whether the file is part of the run, rather than left alone."""
        return self.decision.left is None

    @property
    def holds_planned_date(self) -> bool:
        """Report whether the name still holds the planned date, which a person can edit away.

        A file that is left is judged by its planned name, which it gets when it is included.
        """
        name = self.decision.name if self.included else self.plan.name
        return self.plan.date_text in name

    @property
    def changes(self) -> bool:
        """Report whether the file is included and ends up at a different path."""
        return self.included and self.destination != self.plan.source

    @property
    def moves(self) -> bool:
        """Report whether the file changes folder."""
        return self.changes and self.destination.parent != self.plan.source.parent

    @property
    def renames(self) -> bool:
        """Report whether the file changes name."""
        return self.changes and self.destination.name != self.plan.source.name


@dataclass(frozen=True)
class ChangedFile:
    """Hold a file that was renamed or moved.

    Attributes:
        file (ResolvedFile): The file as it was resolved before the move.
        backup (Path | None): The copy of a different file that the move replaced, if any.
        replaced (bool): Whether the move took the place of a different file, backed up or not.
            On a dry run, whether it would.
    """

    file: ResolvedFile
    backup: Path | None
    replaced: bool


@dataclass(frozen=True)
class FailedFile:
    """Hold a file that could not be moved, or was not found.

    Attributes:
        path (Path): The file's path before the move.
        reason (str): Why it failed, in words for the person running neatfile.
        is_missing (bool): Whether nothing exists at the path.
    """

    path: Path
    reason: str
    is_missing: bool = False


@dataclass(frozen=True)
class RunResult:
    """Hold what a run did to every file, so one report and one exit code cover all of it.

    Files that needed no change appear nowhere.

    Attributes:
        changed (tuple[ChangedFile, ...]): Files that were moved, in the order they moved.
        left (tuple[ResolvedFile, ...]): Files whose decision is left, so they stay where they are.
        failed (tuple[FailedFile, ...]): Files that could not be moved, then paths not found.
        untouched_count (int): How many files would have changed but were not tried, because the
            run was interrupted or the journal could not be written.
        interrupted (bool): Whether the user interrupted the run.
        journal_error (str | None): The message for a change the undo journal could not record.
        recorded (bool): Whether at least one change reached the undo journal.
    """

    changed: tuple[ChangedFile, ...]
    left: tuple[ResolvedFile, ...]
    failed: tuple[FailedFile, ...]
    untouched_count: int = 0
    interrupted: bool = False
    journal_error: str | None = None
    recorded: bool = False

    @property
    def exit_code(self) -> int:
        """Return 1 when anything went wrong or needs the user's attention, else 0."""
        needs_attention = any(
            file.decision.left in {LeftReason.NO_FOLDER, LeftReason.FOLDERS_TIED}
            for file in self.left
        )
        return int(
            bool(self.failed)
            or needs_attention
            or self.interrupted
            or self.journal_error is not None
        )
