"""What a person chose for one file, and what comes of it."""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
from enum import Enum, auto
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from datefind import FoundDate

    from neatfile.config import Config
    from neatfile.constants import Separator, TransformCase

    from .plan import Decision, FilePlan


class NoDate(Enum):
    """Mark that a person wants no date in a name."""

    NO_DATE = auto()


type DateChoice = FoundDate | NoDate


@dataclass(frozen=True)
class ChangedSettings:
    """Hold the settings a person changed for one file. None follows the settings of the file.

    The fields have the names that `Config` gives them.

    Attributes:
        transform_case (TransformCase | None): The case of a clean name.
        separator (Separator | None): What stands between the words of a clean name.
        date_format (str | None): How to write a date. An empty text means no date.
        user_terms (tuple[str, ...] | None): The words to match to folders besides the name.
        overwrite_existing (bool | None): Whether to replace a file without keeping a backup.
    """

    transform_case: TransformCase | None = None
    separator: Separator | None = None
    date_format: str | None = None
    user_terms: tuple[str, ...] | None = None
    overwrite_existing: bool | None = None

    @property
    def for_names(self) -> tuple[TransformCase | None, Separator | None, str | None]:
        """Return the settings that decide a file's name, to see whether a change affects it."""
        return self.transform_case, self.separator, self.date_format

    @property
    def changes_names(self) -> bool:
        """Report whether a person changed a setting that decides a file's name."""
        return any(setting is not None for setting in self.for_names)

    def apply_to(self, config: Config) -> Config:
        """Return settings with the changed ones replaced, like flags on the command line.

        Args:
            config (Config): The settings to start from.

        Returns:
            Config: The same object when nothing is changed.
        """
        changed = {
            field.name: value
            for field in fields(self)
            if (value := getattr(self, field.name)) is not None
        }
        return replace(config, **changed) if changed else config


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
        settings (ChangedSettings): The settings a person changed for this file alone.
    """

    project_name: str | None = None
    cleans: bool | None = None
    date: DateChoice | None = None
    typed_name: str | None = None
    folder: Path | None = None
    found_folders: tuple[Path, ...] = ()
    is_skipped: bool = False
    settings: ChangedSettings = ChangedSettings()

    @property
    def asks_for_a_change(self) -> bool:
        """Report whether a person asked for something a file does not get by itself.

        Changed settings say how to change a file, not that it changes.
        """
        return bool(self.cleans) or any(
            choice is not None for choice in (self.date, self.typed_name, self.folder)
        )


@dataclass(frozen=True)
class PlannedChange:
    """Hold the plan that follows from a file's choices, and what will happen to the file."""

    plan: FilePlan
    decision: Decision
