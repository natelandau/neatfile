"""Fit a list of files, the details of one, and the keys on one screen."""

import re
from dataclasses import dataclass

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, RenderableType, RenderResult
from rich.panel import Panel
from rich.segment import Segment, SegmentLines
from rich.text import Text

from neatfile.utils.text import display_text
from neatfile.views.text import (
    ASCII_SYMBOLS,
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
# A corner, a line, and a space on each side of a pane's title
_TITLE_MARGIN = 6
_HINT_GAP = re.compile(r" {2,}")
_HINT_KEY = re.compile(r"(?:^|(?<=  ))[^ ]+")
_KEYS_INDENT = "  "
# Symbols in the title and key line that a terminal without Unicode cannot print
_ASCII_REPLACEMENTS = str.maketrans(
    {
        "⏎": "Enter",
        "←": "<",
        "→": ">",
        "↑": "^",
        "↓": "v",
        UNICODE_SYMBOLS.divider: ASCII_SYMBOLS.divider,
        UNICODE_SYMBOLS.ellipsis: ASCII_SYMBOLS.ellipsis,
    }
)

type _Line = list[Segment]


def _fitting_hints(keys: str, width: int, *, ellipsis: str) -> str:
    """Return the key hints that fit whole, and at least the first one."""
    if cell_len(keys) <= width:
        return keys
    ends = [gap.start() for gap in _HINT_GAP.finditer(keys)]
    fitting = next((keys[:end] for end in reversed(ends) if cell_len(keys[:end]) <= width), None)
    if fitting:
        return fitting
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

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        """Yield the panes, then the key line."""
        body_height = max(self.height - 1, 0)
        if self.width >= SIDE_BY_SIDE_COLUMNS:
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
        shown_rows = min(len(content), details_rows(width=self.width, height=self.height))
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
        content = [
            Segment.adjust_line_length(
                list(
                    _entry_text(
                        entry,
                        width=content_width,
                        selected=self.files.selected,
                        shows_notes=shows_notes,
                        symbols=symbols,
                    ).render(console)
                ),
                content_width,
            )
            for entry in self.files.visible(height - _BORDER_SIZE)
        ]
        place, count = self.files.position
        return _pane(
            console=console,
            options=options,
            title=self._printable(self.title, console=console),
            subtitle=f"{place} of {count}",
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

    @staticmethod
    def _details_pane(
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
            title=DETAILS_TITLE,
            subtitle=symbols_for(console).ellipsis if is_cut else None,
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
        text.highlight_regex(_HINT_KEY, "bold")
        return [Segment(indent), *text.render(console)]

    @staticmethod
    def _printable(text: str, *, console: Console) -> str:
        """Return text that is safe to print, with ASCII symbols when the console needs them."""
        shown = display_text(text)
        return shown.translate(_ASCII_REPLACEMENTS) if console.options.ascii_only else shown


def _project_note(project: str, *, place: str, width: int, symbols: Symbols) -> str:
    """Return a project with a place in it, each shortened so both can be recognized."""
    project = display_text(project)
    if not place:
        return shorten_middle(project, width, ellipsis=symbols.ellipsis)
    divider = f" {symbols.selected} "
    project = shorten_middle(project, width // 2, ellipsis=symbols.ellipsis)
    place_width = max(width - cell_len(project) - cell_len(divider), 0)
    return f"{project}{divider}{shorten_middle(place, place_width, ellipsis=symbols.ellipsis)}"


def _entry_text(
    entry: ListRow | str,
    *,
    width: int,
    selected: int | None,
    shows_notes: bool,
    symbols: Symbols,
) -> Text:
    """Build one line of the list, `width` cells wide."""
    if isinstance(entry, str):
        heading = shorten_middle(display_text(entry), width - 2, ellipsis=symbols.ellipsis)
        return Text(f" {heading}", style="bold")

    is_selected = entry.index == selected
    line = Text.assemble(
        f" {symbols.selected if is_selected else ' '} ",
        (symbols.included, "green") if entry.included else (symbols.excluded, "dim"),
        (symbols.attention, "bold yellow") if entry.needs_attention else " ",
        " ",
    )
    # The last cell stays empty beside the border
    content_width = max(width - line.cell_len - 1, 0)
    note = display_text(entry.status or (entry.note if shows_notes else ""))
    if entry.project:
        # The filename matters most, so a long project name never takes more than half of the row
        most_cells = content_width // (3 if shows_notes else 2)
        note = _project_note(entry.project, place=note, width=most_cells, symbols=symbols)
    note_width = content_width // 3 if shows_notes else cell_len(note)
    # A row without a note gives its whole line to the name
    name_width = content_width - note_width - _COLUMN_GAP if note else content_width

    name = shorten_styled(
        name_with_date(
            entry.name,
            date_text=entry.date_text,
            uncertain_mark="~" if entry.is_date_uncertain else "",
        ),
        name_width,
        ellipsis=symbols.ellipsis,
    )
    if not entry.included:
        name.stylize("dim")
    line.append_text(name)
    if note:
        line.append(" " * (name_width - name.cell_len + _COLUMN_GAP))
        line.append(shorten_middle(note, note_width, ellipsis=symbols.ellipsis), style="dim")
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
        width=width,
        height=height,
        padding=0,
    )
    return console.render_lines(panel, options.update(width=width, height=height))


def details_rows(*, width: int, height: int) -> int:
    """Count the lines the details pane has room for, so its content can choose what to leave out.

    Args:
        width (int): The columns of the screen.
        height (int): The rows of the screen.

    Returns:
        int: The most lines of details `two_panes` shows on a screen of this size.
    """
    body_height = height - 1
    if width >= SIDE_BY_SIDE_COLUMNS:
        return max(body_height - _BORDER_SIZE, 0)
    pane_height = min(
        height * _MAX_DETAILS_PERCENT // 100, body_height - _MIN_LIST_ROWS - _BORDER_SIZE
    )
    return max(pane_height - _BORDER_SIZE, 0)


def two_panes(
    *, title: str, files: FileList, details: RenderableType, keys: str, width: int, height: int
) -> RenderableType:
    """Show a list of files with the details of the selected one, side by side when there is room.

    Args:
        title (str): What the list is about.
        files (FileList): The files. Drawing scrolls it to the selected row.
        details (RenderableType): More about the selected file. Names in it must be safe to print.
        keys (str): What each key does, with two or more spaces between hints. When they do not
            fit, hints are dropped from the end.
        width (int): The columns of the screen.
        height (int): The rows of the screen.

    Returns:
        RenderableType: A drawing of at most `width` by `height`, with the keys on its last line.
    """
    return _TwoPanes(
        title=title, files=files, details=details, keys=keys, width=width, height=height
    )
