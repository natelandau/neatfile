"""Change the settings of one file."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, RenderResult
from rich.segment import SegmentLines
from rich.text import Text

from neatfile.config import Config, SettingSource, SourceKind
from neatfile.constants import Separator, TransformCase
from neatfile.models import ChangedSettings
from neatfile.utils.text import display_text
from neatfile.views.settings import name_source
from neatfile.views.text import (
    Symbols,
    pad_cells,
    problem_text,
    shorten_around,
    shorten_middle,
    symbols_for,
)

from .file_list import list_step, scroll_top
from .text_input import TextInput

OPTIONS_TITLE = "Options"
NONE_LABEL = "none"
KEEP_BACKUP_LABEL = "keep one"
CHANGED_SOURCE = "changed"
DEFAULT_SOURCE = "default"
COMMAND_SOURCE = "from the command"
NAMED_SOURCE = "from {name}"
SETTINGS_SOURCE = "from your settings"
NAME_NOT_CLEANED_NOTE = "no effect without cleaning"
NO_PROJECT_NOTE = "no effect without a project"

_LABEL_WIDTH = 14
_NARROWEST_VALUE = 12
_GAP = "  "


class FileOption(Enum):
    """Name the options of one file by the setting that each one changes, in the order to show."""

    CASE = "transform_case"
    SEPARATOR = "separator"
    DATE_FORMAT = "date_format"
    MATCH_WORDS = "user_terms"
    BACKUP = "overwrite_existing"


_LABELS = {
    FileOption.CASE: "Case",
    FileOption.SEPARATOR: "Separator",
    FileOption.DATE_FORMAT: "Date format",
    FileOption.MATCH_WORDS: "Match words",
    FileOption.BACKUP: "Backup",
}
_OPTIONS = tuple(FileOption)
# The options with a few fixed values. The others take typed text.
_VALUES: Mapping[FileOption, Sequence[object]] = {
    FileOption.CASE: tuple(TransformCase),
    FileOption.SEPARATOR: tuple(Separator),
    FileOption.BACKUP: (False, True),
}


@dataclass(frozen=True)
class FileSettings:
    """Hold the settings of one file as they are now.

    Attributes:
        config (Config): The settings, with the changed ones applied.
        changed (ChangedSettings): The settings a person changed.
        sources (Mapping[FileOption, SettingSource | None]): Where each value comes from, or None
            for a changed one.
        is_cleaned (bool): Whether the file gets a clean name, unless a person typed one.
        has_project (bool): Whether the file is matched to the folders of a project.
    """

    config: Config
    changed: ChangedSettings
    sources: Mapping[FileOption, SettingSource | None]
    is_cleaned: bool
    has_project: bool

    def value(self, option: FileOption) -> object:
        """Return the value of an option.

        Args:
            option (FileOption): The option.

        Returns:
            object: The value, as `Config` holds it.
        """
        return getattr(self.config, option.value)

    def text(self, option: FileOption) -> str:
        """Return the value of an option as a person types or reads it.

        Args:
            option (FileOption): The option.

        Returns:
            str: The text, or an empty one for no date format or no words. Not safe to print.
        """
        match self.value(option):
            case bool() as overwrites:
                return NONE_LABEL if overwrites else KEEP_BACKUP_LABEL
            case Enum() as choice:
                return choice.name.lower()
            case tuple() as words:
                return " ".join(words)
            case value:
                return str(value)

    def source(self, option: FileOption) -> str:
        """Say where the value of an option comes from.

        Args:
            option (FileOption): The option.

        Returns:
            str: The source, safe to print.
        """
        source = self.sources[option]
        if source is None:
            return CHANGED_SOURCE
        if source.is_package_default:
            return DEFAULT_SOURCE
        if source.kind is SourceKind.COMMAND_LINE:
            return COMMAND_SOURCE
        if source.kind is SourceKind.FILE and source.project_name is None:
            return SETTINGS_SOURCE
        return NAMED_SOURCE.format(name=name_source(source))

    def note(self, option: FileOption) -> str:
        """Say why an option does nothing for the file now.

        Args:
            option (FileOption): The option.

        Returns:
            str: The reason, or an empty text when the option has an effect.
        """
        if option is FileOption.CASE and not self.is_cleaned:
            return NAME_NOT_CLEANED_NOTE
        if option is FileOption.MATCH_WORDS and not self.has_project:
            return NO_PROJECT_NOTE
        return ""


class OptionsPanel:
    """List the options of one file and change them key by key.

    Attributes:
        rows (int): How many lines there are to draw on.
        error (str | None): Why the last change was not possible, until the next key.
    """

    def __init__(
        self,
        *,
        read: Callable[[], FileSettings],
        change: Callable[[ChangedSettings], str | None],
    ) -> None:
        """Start on the first option.

        Args:
            read (Callable[[], FileSettings]): Returns the settings of the file as they are now.
            change (Callable[[ChangedSettings], str | None]): Gives the file other settings, or
                returns the reason why it keeps the ones it has.
        """
        self.rows = len(_OPTIONS)
        self.error: str | None = None
        self._read = read
        self._change = change
        self._place = 0
        self._top = 0
        self._typed: TextInput | None = None

    @property
    def is_typing(self) -> bool:
        """Report whether the field of an option is open."""
        return self._typed is not None

    def press(self, key: str) -> bool:
        """Move, change an option, or edit its text with one key.

        Args:
            key (str): A key name, or the typed character itself.

        Returns:
            bool: Whether the panel stays open.
        """
        self.error = None
        if self._typed is not None:
            self._press_in_field(key, self._typed)
            return True
        if key == "escape":
            return False
        option = self._selected
        if (step := list_step(key, page=len(_OPTIONS))) is not None:
            self._place = max(min(self._place + step, len(_OPTIONS) - 1), 0)
        elif key == "r":
            self._set(option, None)
        elif option in _VALUES:
            if key in {"left", "right"}:
                values = _VALUES[option]
                place = values.index(self._read().value(option)) + (1 if key == "right" else -1)
                self._set(option, values[place % len(values)])
        elif key == "enter":
            text = self._read().text(option)
            self._typed = TextInput(text=text, cursor=len(text))
        return True

    def _press_in_field(self, key: str, typed: TextInput) -> None:
        """Edit the text, or give it to the option on Enter if it can be used."""
        if key == "escape":
            self._typed = None
        elif key != "enter":
            typed.press(key)
        else:
            option = self._selected
            # Text left as it was follows the settings of the next project, if it did so before
            if typed.text != self._read().text(option):
                is_words = option is FileOption.MATCH_WORDS
                self._set(
                    option,
                    tuple(dict.fromkeys(typed.text.split())) if is_words else typed.text.strip(),
                )
            if self.error is None:
                self._typed = None

    def _set(self, option: FileOption, value: object) -> None:
        """Change one setting of the file, or take the change back with None."""
        self.error = self._change(replace(self._read().changed, **{option.value: value}))

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        """Yield the problem, then as many options as fit, one line each."""
        symbols = symbols_for(console)
        problem = []
        if self.error is not None:
            # The option that the problem is about keeps one line
            problem = console.render_lines(problem_text(self.error), options)[: self.rows - 1]
            yield SegmentLines(problem, new_lines=True)

        height = max(min(self.rows - len(problem), len(_OPTIONS)), 1)
        self._top = scroll_top(
            self._top, selected=self._place, height=height, line_count=len(_OPTIONS)
        )
        settings = self._read()
        values = {
            option: self._value(option, settings=settings, symbols=symbols) for option in _OPTIONS
        }
        remarks = [settings.note(option) or settings.source(option) for option in _OPTIONS]
        room = options.max_width - len(symbols.selected) - 1 - _LABEL_WIDTH
        # A long date format or many words give way to where the values come from
        widest = max(room - len(_GAP) - max(map(cell_len, remarks)), _NARROWEST_VALUE)
        value_width = min(max(map(cell_len, values.values())), widest)
        for option in _OPTIONS[self._top : self._top + height]:
            is_selected = option is self._selected
            line = Text(no_wrap=True, overflow="crop")
            line.append(f"{symbols.selected if is_selected else ' '} ", style="bold")
            line.append(f"{_LABELS[option]:<{_LABEL_WIDTH}}", style="dim")
            if is_selected and self._typed is not None:
                typed, cursor = self._typed.with_cursor(), self._typed.cursor
                line.append_text(shorten_around(typed, cursor, room, ellipsis=symbols.ellipsis))
            else:
                value = shorten_middle(values[option], value_width, ellipsis=symbols.ellipsis)
                line.append(pad_cells(value, value_width), style="bold" if is_selected else "")
                remark = self._remark(
                    option,
                    settings=settings,
                    width=room - value_width - len(_GAP),
                    symbols=symbols,
                )
                line.append(f"{_GAP}{remark}", style="dim")
            yield line

    @property
    def _selected(self) -> FileOption:
        """Return the selected option."""
        return _OPTIONS[self._place]

    @staticmethod
    def _remark(option: FileOption, *, settings: FileSettings, width: int, symbols: Symbols) -> str:
        """Return where a value comes from and why it does nothing, or only why when both are too wide."""
        note, source = settings.note(option), settings.source(option)
        remark = f"{source}, {note}" if note else source
        if note and cell_len(remark) > width:
            remark = note
        return shorten_middle(remark, width, ellipsis=symbols.ellipsis)

    def _value(self, option: FileOption, *, settings: FileSettings, symbols: Symbols) -> str:
        """Return the value to show, with arrows when Left and Right change it."""
        text = display_text(settings.text(option)) or NONE_LABEL
        if option is self._selected and option in _VALUES:
            return f"{symbols.previous_value} {text} {symbols.next_value}"
        return text
