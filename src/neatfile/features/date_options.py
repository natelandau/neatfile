"""List the dates a person can give a file."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from datefind import FoundDate

from neatfile.models import DateSource, NoDate
from neatfile.utils.strings import split_extension

from .cleaning import name_date_readings
from .file_dates import read_file_dates

if TYPE_CHECKING:
    from pathlib import Path

    from neatfile.config import Config
    from neatfile.models import DateChoice


@dataclass(frozen=True)
class DateOption:
    """Hold one choice for the date of a file.

    Attributes:
        choice (DateChoice | None): The date, no date, or None to follow the settings.
        source (DateSource | None): Where the date came from, or None for a choice without one.
        is_other_reading (bool): Whether the day and month in the name are read the other way round.
    """

    choice: DateChoice | None
    source: DateSource | None = None
    is_other_reading: bool = False


def date_identity(choice: DateChoice | None) -> object:
    """Return what two choices share when they mean the same date, wherever each was found.

    A month and its first day are different choices, because they are written differently.

    Args:
        choice (DateChoice | None): The date, no date, or None to follow the settings.

    Returns:
        object: A value to compare or to look up.
    """
    return (choice.date, choice.precision) if isinstance(choice, FoundDate) else choice


def list_date_options(
    path: Path, *, name: str, config: Config, command_date: FoundDate | None
) -> tuple[DateOption, ...]:
    """Return every date known for a file, then the choices to have none or to follow the settings.

    Args:
        path (Path): The file's absolute path.
        name (str): The name to look for a date in, which a person can have typed.
        config (Config): The settings that decide how numeric dates are read and the time zone.
        command_date (FoundDate | None): The date from `--date`, or None.

    Returns:
        tuple[DateOption, ...]: The options, the most likely first. Each day is listed once.

    Raises:
        OSError: If the file cannot be read.
    """
    dated: list[DateOption] = []
    if command_date is not None:
        dated.append(DateOption(command_date, source=DateSource.OPTION))
    readings = name_date_readings(split_extension(name)[0], config=config)
    dated.extend(
        DateOption(reading, source=DateSource.NAME, is_other_reading=place > 0)
        for place, reading in enumerate(readings)
    )
    dated.extend(
        DateOption(
            FoundDate(datetime=file_date.value, match="", span=(0, 0)), source=file_date.source
        )
        for file_date in read_file_dates(path, tz=config.tz)
    )
    first_by_day: dict[object, DateOption] = {}
    for option in dated:
        first_by_day.setdefault(date_identity(option.choice), option)
    return (*first_by_day.values(), DateOption(NoDate.NO_DATE), DateOption(None))
