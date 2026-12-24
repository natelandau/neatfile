"""Fit a list of files, the details of one, and the keys on one screen."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, RenderableType, RenderResult
from rich.panel import Panel
from rich.segment import Segment, SegmentLines
from rich.text import Text

from neatfile.utils.text import display_text
from neatfile.views.text import (
    ACTIVE_STYLE,
    ASCII_SYMBOLS,
    ATTENTION_STYLE,
    CHANGE_STYLE,
    UNICODE_SYMBOLS,
    Symbols,
    name_with_date,
    shorten_middle,
    shorten_styled,
    symbols_for,
)

from .file_list import FileList, ListRow

DETAILS_TITLE = "Details"
SIDE_BY_SIDE_COLUMNS = 110

_BORDER_SIZE = 2
_MIN_LIST_ROWS = 5
_MAX_DETAILS_PERCENT = 60
_LIST_WIDTH_PERCENT = 55
# Narrower panes give the whole line to the name
_MIN_WIDTH_FOR_NOTES = 72
_COLUMN_GAP = 2
_NARROW_PLACE_WIDTH = 9
# Enough for the longest status
_MIN_PLACE_WIDTH = 15
_MIN_PROJECT_WIDTH = 4
_MAX_PLACE_WIDTH = 28
# Fewer lines than this are better used for files than for the titles of the columns
_MIN_LINES_FOR_TITLES = 4
# A selection mark, a circle, an attention mark, and the spaces around them
_ROW_MARKS_WIDTH = 6
# A corner, a line, and a space on each side of a pane's title
_TITLE_MARGIN = 6
_HINT_GAP = re.compile(r" {2,}")
# Stands between the keys that end the screen and those that change a file
HINT_DIVIDER = "│"
_HINT_KEY = re.compile(rf"(?:^|(?<=  ))[^ {HINT_DIVIDER}|]+")
_KEYS_INDENT = "  "
# Symbols in the title and key line that a terminal without Unicode cannot print
_ASCII_REPLACEMENTS = str.maketrans(
    {
        "⏎": "Enter",
        "←": "<",
        "→": ">",
        "↑": "^",
        "↓": "v",
        HINT_DIVIDER: "|",
        UNICODE_SYMBOLS.divider: ASCII_SYMBOLS.divider,
        UNICODE_SYMBOLS.ellipsis: ASCII_SYMBOLS.ellipsis,
    }
)

CURRENT_NAME_TITLE = "Original"
NEW_NAME_TITLE = "New name"

type _Line = list[Segment]


@dataclass(frozen=True)
class ListColumns:
    """Ask for a list that shows the current and the new name of each file in columns.

    Attributes:
        place_title (str): The heading of the last column, which holds each row's note or status.
        is_place_narrow (bool): Whether that column only ever holds one short word.
    """

    place_title: str
    is_place_narrow: bool = False


@dataclass(frozen=True)
class _ColumnWidths:
    """Hold how many cells each column of the list has. A width of 0 leaves the column out."""

    name: int
    new_name: int
    place: int

    @classmethod
    def fit(cls, width: int, *, columns: ListColumns, has_new_names: bool) -> "_ColumnWidths":
        """Divide a row, giving most of it to the names."""
        place = _NARROW_PLACE_WIDTH
        if not columns.is_place_narrow:
            place = min(max(width // 4, _MIN_PLACE_WIDTH), _MAX_PLACE_WIDTH)
        gaps = _COLUMN_GAP * (2 if has_new_names else 1)
        names = max(width - place - gaps, 0)
        name = names // 2 if has_new_names else names
        return cls(name=name, new_name=names - name if has_new_names else 0, place=place)


def _fitting_hints(keys: str, width: int, *, ellipsis: str) -> str:
    """Return the key hints that fit whole, and at least the first one."""
    if cell_len(keys) <= width:
        return keys
    ends = [gap.start() for gap in _HINT_GAP.finditer(keys)]
    fitting = next((keys[:end] for end in reversed(ends) if cell_len(keys[:end]) <= width), None)
    if fitting:
        # With nothing after it, a divider divides nothing
        return fitting.rstrip(f" {HINT_DIVIDER}|")
    first_hint = keys[: ends[0]] if ends else keys
    return shorten_middle(first_hint, width, ellipsis=ellipsis)


@dataclass(frozen=True)
class _TwoPanes:
    """Draw the panes when printed, because the console decides which symbols it can show."""

    title: str
    files: FileList
    details: RenderableType
    keys: str
    width: int
    height: int
    columns: ListColumns | None
    details_title: str
    is_details_active: bool
    attention_group: str | None

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        """Yield the panes, then the key line."""
        body_height = max(self.height - 1, 0)
        if self.columns is None and self.width >= SIDE_BY_SIDE_COLUMNS:
            body = self._side_by_side(console=console, options=options, height=body_height)
        else:
            body = self._stacked(console=console, options=options, height=body_height)
        for line in body[:body_height]:
            yield from line
            yield Segment.line()
        yield from self._key_line(console)
        yield Segment.line()

    def _side_by_side(
        self, *, console: Console, options: ConsoleOptions, height: int
    ) -> list[_Line]:
        """Return the files with their details beside them."""
        list_width = self.width * _LIST_WIDTH_PERCENT // 100
        details_width = self.width - list_width
        list_pane = self._list_pane(
            console=console, options=options, width=list_width, height=height
        )
        details_pane = self._details_pane(
            console=console,
            options=options,
            content=self._details_lines(console=console, options=options, width=details_width),
            width=details_width,
            height=height,
        )
        return [[*left, *right] for left, right in zip(list_pane, details_pane, strict=True)]

    def _stacked(self, *, console: Console, options: ConsoleOptions, height: int) -> list[_Line]:
        """Return the files with their details below them."""
        content = self._details_lines(console=console, options=options, width=self.width)
        most_rows = details_rows(width=self.width, height=self.height, is_always_below=True)
        shown_rows = min(len(content), most_rows)
        details_height = shown_rows + _BORDER_SIZE
        if not shown_rows:
            return self._list_pane(
                console=console, options=options, width=self.width, height=height
            )
        return [
            *self._list_pane(
                console=console,
                options=options,
                width=self.width,
                height=height - details_height,
            ),
            *self._details_pane(
                console=console,
                options=options,
                content=content,
                width=self.width,
                height=details_height,
            ),
        ]

    def _list_pane(
        self, *, console: Console, options: ConsoleOptions, width: int, height: int
    ) -> list[_Line]:
        """Return the files that fit in a pane."""
        symbols = symbols_for(console)
        content_width = max(width - _BORDER_SIZE, 0)
        shows_notes = width >= _MIN_WIDTH_FOR_NOTES
        line_count = height - _BORDER_SIZE
        widths: _ColumnWidths | None = None
        texts: list[Text] = []
        if self.columns is not None:
            widths = _ColumnWidths.fit(
                # The last cell stays empty beside the border
                max(content_width - _ROW_MARKS_WIDTH - 1, 0),
                columns=self.columns,
                has_new_names=self.files.has_new_names,
            )
            if line_count >= _MIN_LINES_FOR_TITLES:
                line_count -= 1
                texts.append(_column_titles(self.columns, widths=widths, symbols=symbols))
        texts.extend(
            _entry_text(
                entry,
                width=content_width,
                selected=self.files.selected,
                shows_notes=shows_notes,
                widths=widths,
                attention_group=self.attention_group,
                symbols=symbols,
            )
            for entry in self.files.visible(line_count)
        )
        content = [
            Segment.adjust_line_length(list(text.render(console)), content_width) for text in texts
        ]
        place, count = self.files.position
        return _pane(
            console=console,
            options=options,
            title=self._printable(self.title, console=console),
            subtitle=f"{place} of {count}",
            is_active=not self.is_details_active,
            content=content,
            width=width,
            height=height,
        )

    def _details_lines(
        self, *, console: Console, options: ConsoleOptions, width: int
    ) -> list[_Line]:
        """Return every line of the details, wrapped to fit in a pane with a margin on each side."""
        margin = Segment(" ")
        content_width = max(width - _BORDER_SIZE - 2 * margin.cell_length, 1)
        lines = console.render_lines(self.details, options.update(width=content_width, height=None))
        return [[margin, *line, margin] for line in lines]

    def _details_pane(
        self,
        *,
        console: Console,
        options: ConsoleOptions,
        content: list[_Line],
        width: int,
        height: int,
    ) -> list[_Line]:
        """Return the details in a pane that says when some of them do not fit."""
        is_cut = len(content) > height - _BORDER_SIZE
        return _pane(
            console=console,
            options=options,
            title=self.details_title,
            subtitle=symbols_for(console).ellipsis if is_cut else None,
            is_active=self.is_details_active,
            content=content,
            width=width,
            height=height,
        )

    def _key_line(self, console: Console) -> _Line:
        """Return the hints that fit on one line, with each key standing out."""
        keys = self._printable(self.keys, console=console).strip()
        indent = _KEYS_INDENT if self.width > len(_KEYS_INDENT) else ""
        hints = _fitting_hints(
            keys, self.width - len(indent), ellipsis=symbols_for(console).ellipsis
        )
        text = Text(hints)
        text.highlight_regex(_HINT_KEY, f"bold {ACTIVE_STYLE}")
        return [Segment(indent), *text.render(console)]

    @staticmethod
    def _printable(text: str, *, console: Console) -> str:
        """Return text that is safe to print, with ASCII symbols when the console needs them."""
        shown = display_text(text)
        return shown.translate(_ASCII_REPLACEMENTS) if console.options.ascii_only else shown


def _project_note(project: str, *, entry: ListRow, width: int, symbols: Symbols) -> str:
    """Return a project with the place or status of a file in it, shortened to fit.

    A status is the only sign of why a file stays, so the project makes room for it.
    """
    project = display_text(project)
    place = display_text(entry.status or entry.note)
    if not place:
        return shorten_middle(project, width, ellipsis=symbols.ellipsis)
    divider = f" {symbols.selected} "
    project_width = width // 2
    if entry.status:
        project_width = width - cell_len(divider) - cell_len(place)
        if project_width < _MIN_PROJECT_WIDTH:
            return shorten_middle(place, width, ellipsis=symbols.ellipsis)
    project = shorten_middle(project, project_width, ellipsis=symbols.ellipsis)
    place_width = max(width - cell_len(project) - cell_len(divider), 0)
    return f"{project}{divider}{shorten_middle(place, place_width, ellipsis=symbols.ellipsis)}"


def _dim_text(text: str, *, width: int, symbols: Symbols) -> Text:
    """Return text that fits and does not stand out."""
    return Text(shorten_middle(display_text(text), width, ellipsis=symbols.ellipsis), style="dim")


def _shown_name(entry: ListRow, name: str, *, width: int, symbols: Symbols) -> Text:
    """Return a filename that fits, with the date of the file standing out in it."""
    return shorten_styled(
        name_with_date(name, date_text=entry.date_text),
        width,
        ellipsis=symbols.ellipsis,
    )


def _changed_name(entry: ListRow, name: str, *, width: int, symbols: Symbols) -> Text:
    """Return a filename that fits, marked as one the file does not have yet."""
    shown = _shown_name(entry, name, width=width, symbols=symbols)
    # Below the color of the date, which must stay visible
    shown.stylize_before(CHANGE_STYLE)
    return shown


def _name_and_note(entry: ListRow, *, width: int, shows_notes: bool, symbols: Symbols) -> Text:
    """Return the name of a file with its note or status beside it."""
    note = display_text(entry.status or (entry.note if shows_notes else ""))
    note_width = width // 3 if shows_notes else cell_len(note)
    # A row without a note gives its whole line to the name
    name_width = width - note_width - _COLUMN_GAP if note else width

    if entry.included:
        line = _changed_name(entry, entry.name, width=name_width, symbols=symbols)
    else:
        line = _shown_name(entry, entry.name, width=name_width, symbols=symbols)
        line.stylize("dim")
    if note:
        line.append(" " * (name_width - line.cell_len + _COLUMN_GAP))
        line.append(shorten_middle(note, note_width, ellipsis=symbols.ellipsis), style="dim")
    return line


def _in_columns(cells: Sequence[tuple[Text, int]]) -> Text:
    """Join cells that fit their widths, leaving out columns without a width."""
    line = Text()
    for cell, width in cells:
        if not width:
            continue
        if line.cell_len:
            line.append(" " * _COLUMN_GAP)
        line.append_text(cell)
        line.append(" " * (width - cell.cell_len))
    return line


def _column_titles(columns: ListColumns, *, widths: _ColumnWidths, symbols: Symbols) -> Text:
    """Return the line that names the columns."""
    titles = (
        (CURRENT_NAME_TITLE, widths.name),
        (NEW_NAME_TITLE, widths.new_name),
        (columns.place_title, widths.place),
    )
    line = Text(" " * _ROW_MARKS_WIDTH)
    line.append_text(
        _in_columns(
            [
                (Text(shorten_middle(title, width, ellipsis=symbols.ellipsis)), width)
                for title, width in titles
            ]
        )
    )
    line.stylize("bold")
    return line


def _cells(entry: ListRow, *, widths: _ColumnWidths, symbols: Symbols) -> Text:
    """Return the names of a file and where it goes, each in its own column."""
    place = entry.status or entry.note
    if not (entry.new_name or entry.project or place):
        # A path that was not found has nothing else to show
        name_width = widths.name + widths.new_name + widths.place + _COLUMN_GAP
        return _shown_name(entry, entry.name, width=name_width, symbols=symbols)

    # The name the file will have stands out, and the other one is dim
    if entry.is_renamed:
        name = _dim_text(entry.name, width=widths.name, symbols=symbols)
        new_name = _changed_name(entry, entry.new_name, width=widths.new_name, symbols=symbols)
    else:
        name = _shown_name(entry, entry.name, width=widths.name, symbols=symbols)
        new_name = _dim_text(entry.new_name, width=widths.new_name, symbols=symbols)
    if entry.project:
        place = _project_note(entry.project, entry=entry, width=widths.place, symbols=symbols)
    shown_place = _dim_text(place, width=widths.place, symbols=symbols)
    return _in_columns(
        [(name, widths.name), (new_name, widths.new_name), (shown_place, widths.place)]
    )


def _entry_text(
    entry: ListRow | str,
    *,
    width: int,
    selected: int | None,
    shows_notes: bool,
    widths: _ColumnWidths | None,
    attention_group: str | None,
    symbols: Symbols,
) -> Text:
    """Build one line of the list, `width` cells wide."""
    if isinstance(entry, str):
        heading = shorten_middle(display_text(entry), width - 2, ellipsis=symbols.ellipsis)
        # The number of files follows the name of the group
        needs_attention = entry.rpartition(" ")[0] == attention_group
        # `Text.render` leaves out the style of a whole text, so this is the style of a part
        return Text.assemble(
            (f" {heading}", f"bold {ATTENTION_STYLE}" if needs_attention else "bold")
        )

    is_selected = entry.index == selected
    line = Text.assemble(
        f" {symbols.selected if is_selected else ' '} ",
        (symbols.included, CHANGE_STYLE) if entry.included else (symbols.excluded, "dim"),
        (symbols.attention, f"bold {ATTENTION_STYLE}") if entry.needs_attention else " ",
        " ",
    )
    if widths is None:
        # The last cell stays empty beside the border
        content_width = max(width - line.cell_len - 1, 0)
        line.append_text(
            _name_and_note(entry, width=content_width, shows_notes=shows_notes, symbols=symbols)
        )
    else:
        line.append_text(_cells(entry, widths=widths, symbols=symbols))
    if is_selected:
        line.append(" " * (width - line.cell_len))
        line.stylize("reverse")
    return line


def _pane(
    *,
    console: Console,
    options: ConsoleOptions,
    title: str,
    subtitle: str | None,
    is_active: bool,
    content: list[_Line],
    width: int,
    height: int,
) -> list[_Line]:
    """Draw a border of an exact size around lines that already fit its width."""
    shown_title = shorten_middle(
        title, max(width - _TITLE_MARGIN, 0), ellipsis=symbols_for(console).ellipsis
    )
    panel = Panel(
        SegmentLines(content[: max(height - _BORDER_SIZE, 0)], new_lines=True),
        title=Text(shown_title, style="bold"),
        title_align="left",
        subtitle=None if subtitle is None else Text(subtitle),
        subtitle_align="right",
        border_style=ACTIVE_STYLE if is_active else "dim",
        width=width,
        height=height,
        padding=0,
    )
    return console.render_lines(panel, options.update(width=width, height=height))


def details_rows(*, width: int, height: int, is_always_below: bool = False) -> int:
    """Count the lines the details pane has room for, so its content can choose what to leave out.

    Args:
        width (int): The columns of the screen.
        height (int): The rows of the screen.
        is_always_below (bool): Whether the details stay below the list on a wide screen, as they do
            for a list with columns.

    Returns:
        int: The most lines of details `two_panes` shows on a screen of this size.
    """
    body_height = height - 1
    if width >= SIDE_BY_SIDE_COLUMNS and not is_always_below:
        return max(body_height - _BORDER_SIZE, 0)
    pane_height = min(
        height * _MAX_DETAILS_PERCENT // 100, body_height - _MIN_LIST_ROWS - _BORDER_SIZE
    )
    return max(pane_height - _BORDER_SIZE, 0)


def two_panes(
    *,
    title: str,
    files: FileList,
    details: RenderableType,
    keys: str,
    width: int,
    height: int,
    columns: ListColumns | None = None,
    details_title: str = DETAILS_TITLE,
    is_details_active: bool = False,
    attention_group: str | None = None,
) -> RenderableType:
    """Show a list of files with the details of the selected one, side by side when there is room.

    A list with columns needs the whole width, so its details are always below it.

    Args:
        title (str): What the list is about.
        files (FileList): The files. Drawing scrolls it to the selected row.
        details (RenderableType): More about the selected file. Names in it must be safe to print.
        keys (str): What each key does, with two or more spaces between hints. When they do not
            fit, hints are dropped from the end.
        width (int): The columns of the screen.
        height (int): The rows of the screen.
        columns (ListColumns | None): How to show both names of each file, or None for a list with
            one name on each row.
        details_title (str): What the details are about.
        is_details_active (bool): Whether the keys work in the details now, and not in the list.
        attention_group (str | None): The group whose heading stands out, or None for no group.

    Returns:
        RenderableType: A drawing of at most `width` by `height`, with the keys on its last line.
    """
    return _TwoPanes(
        title=title,
        files=files,
        details=details,
        keys=keys,
        width=width,
        height=height,
        columns=columns,
        details_title=details_title,
        is_details_active=is_details_active,
        attention_group=attention_group,
    )
