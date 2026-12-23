"""Choose the date of one file."""

from collections.abc import Callable, Sequence

from datefind import FoundDate

from neatfile.features import DateOption, date_identity
from neatfile.models import DateChoice, DateSource, NoDate
from neatfile.views.results import DATE_SOURCE_MESSAGES

from .search_list import SearchEntry, SearchList

NO_DATE_LABEL = "no date"
DEFAULT_DATE_LABEL = "default"
DEFAULT_DATE_NOTE = "follow the settings"
OTHER_READING_NOTE = "with day and month swapped"
NO_DATE_FOUND_MESSAGE = "This text has no date. Type one such as April 3 2025"


class DatePicker(SearchList[DateOption]):
    """List the dates known for a file, or show the date that a typed text means."""

    def __init__(
        self,
        options: Sequence[DateOption],
        *,
        start: DateChoice | None,
        read: Callable[[str], FoundDate | None],
        write: Callable[[FoundDate], str],
    ) -> None:
        """Start on the date a file has now, so Enter alone keeps it.

        Args:
            options (Sequence[DateOption]): The dates, in the order to show them.
            start (DateChoice | None): The date the file has now, or None to start on the default.
            read (Callable[[str], FoundDate | None]): Finds the date in a typed text.
            write (Callable[[FoundDate], str]): Writes a date as it goes into the name.
        """
        self._read = read
        self._write = write
        keys = [date_identity(option.choice) for option in options]
        if date_identity(start) not in keys:
            options = (DateOption(start, source=DateSource.PERSON), *options)
            keys.insert(0, date_identity(start))
        super().__init__(
            [self._entry(option) for option in options],
            field_label="Date",
            nothing_found_message=NO_DATE_FOUND_MESSAGE,
            start=keys.index(date_identity(start)),
        )

    def _entry(self, option: DateOption) -> SearchEntry[DateOption]:
        """Word one option for the list."""
        note = ""
        if option.source is not None:
            note = f"from {DATE_SOURCE_MESSAGES[option.source]}"
        if option.is_other_reading:
            note = f"{note}, {OTHER_READING_NOTE}"
        match option.choice:
            case None:
                label, note = DEFAULT_DATE_LABEL, DEFAULT_DATE_NOTE
            case NoDate():
                label = NO_DATE_LABEL
            case found:
                label = self._write(found)
        return SearchEntry(value=option, label=label, name=label, note=note)

    def _find(self) -> None:
        """Show only the date that the typed text means, or every option without a text."""
        self._place = 0
        if not self._typed.text.strip():
            self._found = self._entries
            return
        found = self._read(self._typed.text)
        self._found = (
            () if found is None else (self._entry(DateOption(found, source=DateSource.PERSON)),)
        )
