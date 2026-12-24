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
    ACTIVE_STYLE,
    CHANGE_STYLE,
    Symbols,
    pad_cells,
    problem_text,
    shorten_around,
    shorten_middle,
    shorten_styled,
    symbols_for,
)

from .file_list import list_step, scroll_top
from .text_input import TextInput

OPTIONS_TITLE = "Options"
NONE_LABEL = "none"
KEEP_BACKUP_LABEL = "back up, then replace"
OVERWRITE_LABEL = "replace, no backup"
NO_OPTIONS_MESSAGE = "No option can change this file now. To clean its name, press c"
CHANGED_SOURCE = "changed"
DEFAULT_SOURCE = "default"
COMMAND_SOURCE = "from the command"
NAMED_SOURCE = "from {name}"
SETTINGS_SOURCE = "from your settings"
EDIT_HINT = "Right to edit"
NO_MATCH_WARNING = "no folder matches"

_LABEL_WIDTH = 16
_NARROWEST_VALUE = 12
_GAP = "  "


class FileOption(Enum):
    """Name the options of one file by the setting that each one changes, in the order to show."""

    CASE = "transform_case"
    SEPARATOR = "separator"
    DATE_FORMAT = "date_format"
    MATCH_WORDS = "user_terms"
    BACKUP = "overwrite_existing"


OPTION_LABELS = {
    FileOption.CASE: "Case",
    FileOption.SEPARATOR: "Separator",
    FileOption.DATE_FORMAT: "Date format",
    FileOption.MATCH_WORDS: "Match words",
    FileOption.BACKUP: "Existing target",
}
# What an empty field shows, so a person knows what to type
_EXAMPLES = {
    FileOption.DATE_FORMAT: "such as %Y-%m-%d",
    FileOption.MATCH_WORDS: "such as invoice taxes",
}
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
        sources (Mapping[FileOption, SettingSource | None]): Where the value of each option comes
            from, or None for a changed one. It has only the options that can change the file.
        has_match (bool): Whether a folder matches the file.
    """

    config: Config
    changed: ChangedSettings
    sources: Mapping[FileOption, SettingSource | None]
    has_match: bool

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
                return OVERWRITE_LABEL if overwrites else KEEP_BACKUP_LABEL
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

    def warning(self, option: FileOption) -> str | None:
        """Say what a person must know about a value they changed.

        Args:
            option (FileOption): The option.

        Returns:
            str | None: The warning, or None when the value works.
        """
        has_changed_words = option is FileOption.MATCH_WORDS and self.sources[option] is None
        return NO_MATCH_WARNING if has_changed_words and not self.has_match else None

    def remark(self, option: FileOption) -> Text:
        """Say where the value of an option comes from, with any warning about it.

        Args:
            option (FileOption): The option.

        Returns:
            Text: The remark, safe to print.
        """
        is_changed = self.sources[option] is None
        remark = Text.assemble((self.source(option), CHANGE_STYLE if is_changed else "dim"))
        if (warning := self.warning(option)) is not None:
            remark.append(f", {warning}", style="dim")
        return remark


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
        restore: Callable[[], None],
    ) -> None:
        """Start on the first option.

        Args:
            read (Callable[[], FileSettings]): Returns the settings of the file as they are now.
            change (Callable[[ChangedSettings], str | None]): Gives the file other settings, or
                returns the reason why it keeps the ones it has.
            restore (Callable[[], None]): Drops every change since the panel opened.
        """
        self.rows = len(FileOption)
        self.error: str | None = None
        self._read = read
        self._change = change
        self._restore = restore
        self._selected = next(iter(read().sources))
        self._top = 0
        self._typed: TextInput | None = None

    @property
    def is_typing(self) -> bool:
        """Report whether the field of an option is open."""
        return self._typed is not None

    @property
    def takes_text(self) -> bool:
        """Report whether the selected option takes typed text, rather than a few fixed values."""
        return self._selected not in _VALUES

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
            self._restore()
        if key in {"enter", "escape"}:
            return False
        settings = self._read()
        shown = tuple(settings.sources)
        if (step := list_step(key, page=len(shown))) is not None:
            place = shown.index(self._selected) + step
            self._selected = shown[max(min(place, len(shown) - 1), 0)]
        elif key == "r":
            self._set(None)
        elif self.takes_text:
            if key in {"left", "right"}:
                text = settings.text(self._selected)
                self._typed = TextInput(text=text, cursor=len(text))
        elif key in {"left", "right"}:
            values = _VALUES[self._selected]
            place = values.index(settings.value(self._selected)) + (1 if key == "right" else -1)
            self._set(values[place % len(values)])
        return True

    def _press_in_field(self, key: str, typed: TextInput) -> None:
        """Edit the text, or give it to the option on Enter if it can be used."""
        if key == "escape":
            self._typed = None
        elif key != "enter":
            typed.press(key)
        else:
            # Text left as it was follows the settings of the next project, if it did so before
            if typed.text != self._read().text(self._selected):
                is_words = self._selected is FileOption.MATCH_WORDS
                self._set(
                    tuple(dict.fromkeys(typed.text.split())) if is_words else typed.text.strip()
                )
            if self.error is None:
                self._typed = None

    def _set(self, value: object) -> None:
        """Change the selected setting of the file, or take the change back with None."""
        changed = replace(self._read().changed, **{self._selected.value: value})
        self.error = self._change(changed)
        shown = tuple(self._read().sources)
        if self._selected not in shown:
            # Other folder matches can leave a file untouched, which changes what has an effect
            self._selected = shown[0]

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        """Yield the problem, then as many options as fit, one line each."""
        symbols = symbols_for(console)
        problem = []
        if self.error is not None:
            # The option that the problem is about keeps one line
            problem = console.render_lines(problem_text(self.error), options)[: self.rows - 1]
            yield SegmentLines(problem, new_lines=True)

        settings = self._read()
        shown = tuple(settings.sources)
        height = max(min(self.rows - len(problem), len(shown)), 1)
        self._top = scroll_top(
            self._top,
            selected=shown.index(self._selected),
            height=height,
            line_count=len(shown),
        )
        values = {option: self._value(option, settings, symbols=symbols) for option in shown}
        remarks = {option: settings.remark(option) for option in shown}
        room = options.max_width - len(symbols.selected) - 1 - _LABEL_WIDTH
        # A fixed value cut in the middle can read as its opposite, so it always shows whole
        fixed_widths = [cell_len(values[option]) for option in shown if option in _VALUES]
        narrowest = max([_NARROWEST_VALUE, *fixed_widths])
        # A long date format or many words give way to what the line says about them
        widest = max(
            room - len(_GAP) - max(remark.cell_len for remark in remarks.values()), narrowest
        )
        value_width = min(max(map(cell_len, values.values())), widest)
        for option in shown[self._top : self._top + height]:
            is_selected = option is self._selected
            line = Text(no_wrap=True, overflow="crop")
            line.append(f"{symbols.selected if is_selected else ' '} ", style="bold")
            line.append(f"{OPTION_LABELS[option]:<{_LABEL_WIDTH}}", style="dim")
            if is_selected and self._typed is not None:
                line.append_text(self._field(self._typed, width=room, symbols=symbols))
                yield line
                continue
            value = shorten_middle(values[option], value_width, ellipsis=symbols.ellipsis)
            shown_value = Text(pad_cells(value, value_width), style="bold" if is_selected else "")
            if is_selected and option in _VALUES:
                shown_value.highlight_words(
                    [symbols.previous_value, symbols.next_value], style=ACTIVE_STYLE
                )
            line.append_text(shown_value)
            remark, width = remarks[option], room - value_width - len(_GAP)
            if is_selected and self.takes_text:
                with_hint = Text.assemble(remark, (f", {EDIT_HINT}", "dim"))
                if with_hint.cell_len <= width:
                    remark = with_hint
                elif settings.warning(option) is None:
                    # The last line of the screen names the key too, but nothing repeats a warning
                    remark = Text.assemble((EDIT_HINT, "dim"))
            line.append(_GAP)
            line.append_text(shorten_styled(remark, width, ellipsis=symbols.ellipsis))
            yield line

    def _field(self, typed: TextInput, *, width: int, symbols: Symbols) -> Text:
        """Draw the open field, with an example while it is empty."""
        if not typed.text:
            return typed.with_cursor().append(f" {_EXAMPLES[self._selected]}", style="dim")
        return shorten_around(typed.with_cursor(), typed.cursor, width, ellipsis=symbols.ellipsis)

    def _value(self, option: FileOption, settings: FileSettings, *, symbols: Symbols) -> str:
        """Return the value to show, with arrows when Left and Right change it."""
        text = display_text(settings.text(option)) or NONE_LABEL
        if option is self._selected and option in _VALUES:
            return f"{symbols.previous_value} {text} {symbols.next_value}"
        return text
