"""Explain one planned change: its names, its date, its folder choices, and what to check."""

from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from rich.console import Console, ConsoleOptions, RenderResult
from rich.segment import Segment, SegmentLines
from rich.table import Table
from rich.text import Text

from neatfile.models import FolderChoice, LeftReason, ResolvedFile
from neatfile.utils.text import display_text
from neatfile.views.results import DATE_SOURCE_MESSAGES, LEFT_REASON_MESSAGES, reason_lines
from neatfile.views.text import (
    ATTENTION_STYLE,
    CHANGE_STYLE,
    Symbols,
    bar,
    name_with_date,
    problem_text,
    shorten_around,
    shorten_middle,
    shorten_styled,
    symbols_for,
)

from .text_input import TextInput

STAY_HERE_LABEL = "stay here"
CHOOSE_PROJECT_MESSAGE = (
    "No project, so this file stays as it is. Press p to choose one, or c to clean its name."
)
PATH_NOT_FOUND_MESSAGE = "The path was not found"
UNREADABLE_FILE_MESSAGE = "The file cannot be planned: {reason}"
UNUSABLE_NAME_MESSAGE = "Type at least one letter or number"

_PICKED_FOLDER_NOTE = "you picked it"
_LABEL_WIDTH = 7
_BAR_WIDTH = 10
_COLUMN_GAP = 2
# The current name, the new name, the chosen folder, and one reason
_ESSENTIAL_ROWS = 4

type _Line = list[Segment]


@dataclass(frozen=True)
class FolderOption:
    """Hold one folder a file can go to.

    Attributes:
        label (str): What to call the folder.
        match (FolderChoice | None): How the folder matched, or None when it did not.
        is_picked (bool): Whether the person found the folder by searching.
    """

    label: str
    match: FolderChoice | None = None
    is_picked: bool = False


def _fields(rows: Sequence[tuple[str, Text]]) -> Table:
    """Lay out labels with their values, which wrap instead of being cut."""
    table = Table.grid(padding=(0, _COLUMN_GAP, 0, 0), expand=True)
    table.add_column(style="dim", width=_LABEL_WIDTH, no_wrap=True)
    table.add_column(overflow="fold", ratio=1)
    for label, value in rows:
        table.add_row(label, value)
    return table


def _value_width(options: ConsoleOptions) -> int:
    """Count the terminal cells beside a label."""
    return max(options.max_width - _LABEL_WIDTH - _COLUMN_GAP, 1)


def longest_fit(
    draw: Callable[[int], list[_Line]], *, longest: int, line_width: int, room: int
) -> list[_Line]:
    """Draw text at the greatest length that fits, or on one line when nothing fits.

    Use it to shorten a name or path only as far as a pane needs.

    Args:
        draw (Callable[[int], list[_Line]]): Draws the text cut to a number of terminal cells.
        longest (int): The cells of the longest text.
        line_width (int): The cells of one line.
        room (int): The most lines to use.

    Returns:
        list[_Line]: The drawn lines.
    """
    # Wrapping at spaces leaves lines part empty, so only drawing shows how many lines a length takes
    for line_count in range(max(-(-longest // line_width), 1), 1, -1):
        lines = draw(line_count * line_width)
        if len(lines) <= room:
            return lines
    return draw(line_width)


@dataclass(frozen=True)
class TextDetails:
    """Show labeled text in the details pane, such as a path that was not found.

    Attributes:
        message (str): What to say.
        values (tuple[tuple[str, str], ...]): The names or paths the message is about, each after
            its label.
    """

    message: str
    values: tuple[tuple[str, str], ...] = ()

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        """Yield the labeled values, then the message."""
        if self.values:
            yield _fields([(label, Text(display_text(value))) for label, value in self.values])
            yield ""
        yield Text(self.message)


@dataclass(frozen=True)
class LabeledLine:
    """Show one labeled value on exactly one line, so the lines below it can be counted.

    Attributes:
        label (str): What the value is.
        value (str): The value, shortened in the middle when it does not fit.
    """

    label: str
    value: str

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        """Yield the line."""
        value = shorten_middle(
            display_text(self.value), _value_width(options), ellipsis=symbols_for(console).ellipsis
        )
        yield _fields([(self.label, Text(value))])


@dataclass(frozen=True)
class SizedDetails(ABC):
    """Show the details of one file in a pane of a known height.

    Attributes:
        rows (int): How many lines the pane has room for.
    """

    rows: int

    @abstractmethod
    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        """Yield at most `rows` lines when the most important ones fit."""


@dataclass(frozen=True)
class FileDetails(SizedDetails):
    """Show everything about one file, or the parts that matter most when it does not fit.

    Long names are shortened first. The chosen folder and one reason to look closer always show in
    a pane of at least four lines.

    Attributes:
        file (ResolvedFile): The file as it is resolved now.
        options (tuple[FolderOption, ...]): The folders it can go to, in the order the keys walk them.
        chosen (int): The place of the current choice in `options`.
    """

    file: ResolvedFile
    options: tuple[FolderOption, ...]
    chosen: int

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        """Yield the names, the folder choices around the current one, then the reasons to look closer."""
        symbols = symbols_for(console)
        reasons = self._reasons(symbols)
        reason_section = self._reason_section(reasons, console=console, options=options)
        chosen = self._folder_section(console=console, options=options, symbols=symbols, room=0)
        name_rows = self._name_rows()
        names = self._name_section(
            name_rows,
            console=console,
            options=options,
            symbols=symbols,
            room=self.rows - len(chosen) - len(reason_section),
        )
        is_tight = len(names) + len(chosen) + len(reason_section) > self.rows
        if is_tight:
            room = self.rows - bool(chosen)
            shown_count = min(len(reasons), max(room - len(name_rows), 1))
            reason_section = self._reason_section(
                self._one_line_each(
                    reasons, shown_count=shown_count, width=options.max_width, symbols=symbols
                ),
                console=console,
                options=options,
            )
            names = names[: max(room - len(reason_section), 0)]
        folders = self._folder_section(
            console=console,
            options=options,
            symbols=symbols,
            room=self.rows - len(names) - len(reason_section),
            is_tight=is_tight,
        )

        sections = [section for section in (names, folders, reason_section) if section]
        has_gaps = sum(map(len, sections)) + len(sections) - 1 <= self.rows
        for place, section in enumerate(sections):
            if place and has_gaps:
                yield Segment.line()
            yield SegmentLines(section, new_lines=True)

    @staticmethod
    def _name_section(
        rows: Sequence[tuple[str, Text]],
        *,
        console: Console,
        options: ConsoleOptions,
        symbols: Symbols,
        room: int,
    ) -> list[_Line]:
        """Return the names and what cleaning did, each cut in the middle as far as needed."""

        def draw(length: int) -> list[_Line]:
            shown = [
                (label, shorten_styled(value, length, ellipsis=symbols.ellipsis))
                for label, value in rows
            ]
            return console.render_lines(_fields(shown), options)

        return longest_fit(
            draw,
            longest=max(value.cell_len for _, value in rows),
            line_width=_value_width(options),
            room=room,
        )

    def _name_rows(self) -> list[tuple[str, Text]]:
        """Return the current and planned names with what cleaning did."""
        plan, decision = self.file.plan, self.file.decision
        rows = [("Now", Text(display_text(plan.source.name)))]
        if decision.left is not None:
            why = LEFT_REASON_MESSAGES[decision.left].format(count=plan.tied_count)
            return [*rows, ("After", Text(f"stays where it is, {why}"))]
        if not self.file.changes:
            return [*rows, ("After", Text("no change"))]

        after = name_with_date(self.file.destination.name, date_text=plan.date_text)
        if self.file.destination.name != plan.source.name:
            after.stylize_before(CHANGE_STYLE)
        rows.append(("After", after))
        if plan.date is not None and self.file.holds_planned_date:
            source = DATE_SOURCE_MESSAGES[plan.date.source]
            rows.append(("Date", Text(f"{plan.date.value.isoformat()}, from {source}")))
        if plan.removed_words and decision.name == plan.name:
            rows.append(("Removed", Text(display_text(", ".join(plan.removed_words)))))
        return rows

    def _reasons(self, symbols: Symbols) -> tuple[str, ...]:
        """Return the reasons to look closer that still apply."""
        return reason_lines(self.file, symbols=symbols)

    @staticmethod
    def _one_line_each(
        reasons: Sequence[str], *, shown_count: int, width: int, symbols: Symbols
    ) -> list[str]:
        """Cut the first reasons to one line each, and count the others after the last one."""
        hidden_count = len(reasons) - shown_count
        more = f" (+{hidden_count} more)" if hidden_count else ""
        shown = [
            shorten_middle(reason, width, ellipsis=symbols.ellipsis)
            for reason in reasons[:shown_count]
        ]
        if more:
            last = shorten_middle(shown[-1], width - len(more), ellipsis=symbols.ellipsis)
            shown[-1] = f"{last}{more}"
        return shown

    @staticmethod
    def _reason_section(
        reasons: Sequence[str], *, console: Console, options: ConsoleOptions
    ) -> list[_Line]:
        """Return the lines for some reasons, or none without reasons."""
        if not reasons:
            return []
        text = Text("\n".join(reasons), style=ATTENTION_STYLE, overflow="fold")
        return console.render_lines(text, options)

    def _folder_section(
        self,
        *,
        console: Console,
        options: ConsoleOptions,
        symbols: Symbols,
        room: int,
        is_tight: bool = False,
    ) -> list[_Line]:
        """Return the folder choices that fit in some lines, always with the current one.

        When `is_tight`, cut each folder to one line instead of wrapping it.
        """
        if not self.options or self.file.decision.left is LeftReason.NO_FOLDER:
            return []

        def draw(first: int, last: int) -> list[_Line]:
            width = options.max_width if is_tight else None
            table = self._folder_table(first, last, symbols=symbols, width=width)
            return console.render_lines(table, options)

        first, last = self.chosen, self.chosen + 1
        limit = room if len(self.options) <= room else room - 1
        while last - first < min(limit, len(self.options)):
            if last < len(self.options):
                last += 1
            if last - first < limit and first > 0:
                first -= 1
        lines = draw(first, last)
        # A path too long for the pane takes more than one line
        if len(lines) > room and last - first > 1:
            first, last = self.chosen, self.chosen + 1
            lines = draw(first, last)
        hidden_count = len(self.options) - (last - first)
        if hidden_count and len(lines) < room:
            more = Text(f"  {symbols.ellipsis} {hidden_count} more", style="dim")
            lines.extend(console.render_lines(more, options))
        return lines

    def _folder_table(self, first: int, last: int, *, symbols: Symbols, width: int | None) -> Table:
        """Lay out some of the folder choices, each with its strength and the words that matched.

        Cut each choice to one line of `width` cells, or wrap long ones when it is None.
        """
        table = Table.grid(padding=(0, _COLUMN_GAP, 0, 0))
        table.add_column(overflow="fold")
        table.add_column(no_wrap=True)
        table.add_column(overflow="fold", style="dim")
        for place in range(first, last):
            option = self.options[place]
            is_chosen = place == self.chosen
            strength = Text()
            note = _PICKED_FOLDER_NOTE if option.is_picked else ""
            if option.match is not None:
                filled = min(max(round(option.match.score * _BAR_WIDTH), 0), _BAR_WIDTH)
                strength = bar(filled, _BAR_WIDTH, symbols=symbols)
                note = ", ".join(option.match.matched_terms)
            label, note = display_text(option.label), display_text(note)
            if width is not None:
                note = shorten_middle(note, width // 4, ellipsis=symbols.ellipsis)
                other_cells = len("> ") + _BAR_WIDTH + 2 * _COLUMN_GAP + width // 4
                label = shorten_middle(
                    label, max(width - other_cells, 1), ellipsis=symbols.ellipsis
                )
            table.add_row(
                Text(
                    f"{symbols.selected if is_chosen else ' '} {label}",
                    style="bold" if is_chosen else "",
                ),
                strength,
                Text(note),
            )
        return table


@dataclass(frozen=True)
class ProjectFileDetails(SizedDetails):
    """Show the project of a file above its details, for a run in which files have different ones.

    Attributes:
        project (str): The project's name.
        details (FileDetails): Everything else about the file.
    """

    project: str
    details: FileDetails

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        """Yield the project when more than the essential lines fit, then the details."""
        shows_project = self.rows > _ESSENTIAL_ROWS
        if shows_project:
            yield LabeledLine("Project", self.project)
        yield replace(self.details, rows=self.rows - shows_project)


@dataclass(frozen=True)
class ProblemDetails:
    """Say why a key changed nothing, above the details of the file it was for.

    Attributes:
        problem (str): What is wrong.
        details (SizedDetails | TextDetails): What to show below.
    """

    problem: str
    details: SizedDetails | TextDetails

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        """Yield the problem, then the details in the lines that are left."""
        lines = console.render_lines(problem_text(self.problem), options)
        yield SegmentLines(lines, new_lines=True)
        details = self.details
        if isinstance(details, SizedDetails):
            room = details.rows - len(lines)
            if room <= 0:
                return
            details = replace(details, rows=room)
        yield details


@dataclass(frozen=True)
class EditedField:
    """Show a line of text a person is typing above the details it is about.

    Attributes:
        label (str): What the text is.
        typed (TextInput): The text so far.
        message (str | None): Why the text cannot be used, if it cannot.
        details (SizedDetails | TextDetails): What to show below.
    """

    label: str
    typed: TextInput
    message: str | None
    details: SizedDetails | TextDetails

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        """Yield the field, then the details in the lines that are left."""
        ellipsis = symbols_for(console).ellipsis
        typed = self.typed.with_cursor()

        def draw(length: int) -> list[_Line]:
            shown = shorten_around(typed, self.typed.cursor, length, ellipsis=ellipsis)
            return console.render_lines(_fields([(self.label, shown)]), options)

        message = []
        if self.message is not None:
            message = console.render_lines(Text(self.message, style="red"), options)
        details = self.details
        room = typed.cell_len
        if isinstance(details, SizedDetails):
            room = details.rows - len(message) - _ESSENTIAL_ROWS
        field = longest_fit(
            draw, longest=typed.cell_len, line_width=_value_width(options), room=room
        )
        lines = [*field, *message]
        yield SegmentLines(lines, new_lines=True)
        if isinstance(details, SizedDetails):
            rows = details.rows - len(lines)
            has_gap = rows > _ESSENTIAL_ROWS
            details = replace(details, rows=rows - has_gap)
        else:
            has_gap = True
        if has_gap:
            yield ""
        yield details
