"""What a person chose for one file, and what comes of it."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from datefind import FoundDate

    from .plan import Decision, FilePlan


class NoDate(Enum):
    """Mark that a person wants no date in a name."""

    NO_DATE = auto()


type DateChoice = FoundDate | NoDate


@dataclass(frozen=True)
class FileChoices:
    """Hold what a person chose for one file. The settings decide everything left at its default.

    Attributes:
        project_name (str | None): The project the file is matched to, or None for no project.
        cleans (bool | None): Whether to clean the name, or None to follow the settings.
        date (DateChoice | None): The date to write, or None to follow the settings.
        typed_name (str | None): The name to use instead of a planned one.
        folder (Path | None): The folder to go to, or None for the best match. The file's own
            folder keeps it where it is.
        found_folders (tuple[Path, ...]): Folders found by searching, which are choices besides the
            matches.
        is_skipped (bool): Whether to leave the file alone for now.
    """

    project_name: str | None = None
    cleans: bool | None = None
    date: DateChoice | None = None
    typed_name: str | None = None
    folder: Path | None = None
    found_folders: tuple[Path, ...] = ()
    is_skipped: bool = False

    @property
    def asks_for_a_change(self) -> bool:
        """Report whether a person asked for something a file does not get by itself."""
        return bool(self.cleans) or any(
            choice is not None for choice in (self.date, self.typed_name, self.folder)
        )


@dataclass(frozen=True)
class PlannedChange:
    """Hold the plan that follows from a file's choices, and what will happen to the file."""

    plan: FilePlan
    decision: Decision
