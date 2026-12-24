"""Find an entry of a list by typing parts of its label."""

from collections.abc import Sequence
from dataclasses import dataclass, field

from rich.console import Console, ConsoleOptions, RenderResult
from rich.text import Text

from neatfile.utils.strings import comparable_text
from neatfile.utils.text import display_text
from neatfile.views.text import ATTENTION_STYLE, problem_text, shorten_middle, symbols_for

from .file_list import list_step, scroll_top
from .text_input import TextInput

MAX_SHOWN_ENTRIES = 8

_FIELD_WIDTH = 9
_NOTE_GAP = "  "


@dataclass(frozen=True)
class SearchEntry[T]:
    """Hold one entry a person can choose, ready to be searched.

    Attributes:
        value (T): What choosing the entry gives.
        label (str): What to show. Typed words are looked for here.
        name (str): The part of the label that matters most. Entries with the words here come first.
        note (str): More about the entry, shown after the label.
        depth (int): Orders entries that match equally well while there are typed words, lowest first.
    """

    value: T
    label: str
    name: str
    note: str = ""
    depth: int = 0
    searched_label: str = field(init=False)
    searched_name: str = field(init=False)

    def __post_init__(self) -> None:
        """Prepare the text to search once, because every typed letter searches every entry."""
        object.__setattr__(self, "searched_label", comparable_text(self.label))
        object.__setattr__(self, "searched_name", comparable_text(self.name))


class SearchList[T]:
    """Keep the best entries for some typed words, with one of them selected.

    The list scrolls to keep the selected entry in view. Drawing it sets how many entries fit.

    Attributes:
        rows (int): How many lines there are to draw on.
        error (str | None): Why the selected entry cannot be chosen, until the next key.
    """

    def __init__(
        self,
        entries: Sequence[SearchEntry[T]],
        *,
        field_label: str,
        nothing_found_message: str,
        start: int = 0,
        notice: str | None = None,
    ) -> None:
        """Show every entry, with one selected.

        Args:
            entries (Sequence[SearchEntry[T]]): The entries, in the order to show them.
            field_label (str): What the typed words are about.
            nothing_found_message (str): What to say when no entry has all the words.
            start (int): The place of the entry to select first.
            notice (str | None): What to know before choosing, shown while there is no error.
        """
        self.rows = MAX_SHOWN_ENTRIES + 1
        self.error: str | None = None
        self._entries = tuple(entries)
        self._notice = notice
        self._field_label = field_label
        self._nothing_found_message = nothing_found_message
        self._typed = TextInput()
        self._found: Sequence[SearchEntry[T]] = self._entries
        self._place = start
        self._top = 0
        self._shown_count = MAX_SHOWN_ENTRIES

    @property
    def selected(self) -> T | None:
        """Return the value of the selected entry, or None when nothing was found."""
        return self._found[self._place].value if self._found else None

    def press(self, key: str) -> None:
        """Change the words or the selected entry with one key.

        Args:
            key (str): A key name, or the typed character itself.
        """
        self.error = None
        previous_text = self._typed.text
        step = list_step(key, page=self._shown_count)
        if step is not None:
            self._place = max(min(self._place + step, len(self._found) - 1), 0)
        elif self._typed.press(key) and self._typed.text != previous_text:
            self._find()

    def _find(self) -> None:
        """Find the entries whose label has every typed word, those named by the words first.

        Among entries that match equally well, one whose whole name was typed comes first.
        """
        words = comparable_text(self._typed.text).split()

        def rank(entry: SearchEntry[T]) -> tuple[int, int, bool]:
            unnamed_count = sum(word not in entry.searched_name for word in words)
            is_whole_name = entry.searched_name.split() == words
            return unnamed_count, entry.depth if words else 0, not is_whole_name

        # Sorting keeps the given order between entries of one rank
        self._found = sorted(
            (
                entry
                for entry in self._entries
                if all(word in entry.searched_label for word in words)
            ),
            key=rank,
        )
        self._place = 0

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        """Yield the typed words, then the error or notice, then as many entries as fit, one line each."""
        symbols = symbols_for(console)
        typed = Text.assemble(
            (f"{self._field_label:<{_FIELD_WIDTH}}", "dim"),
            self._typed.with_cursor(),
            overflow="fold",
        )
        message = Text(self._notice, style="dim") if self._notice else None
        if self.error is not None:
            message = problem_text(self.error)
        used_rows = len(console.render_lines(typed, options))
        if message is not None:
            used_rows += len(console.render_lines(message, options))
        room = max(self.rows - used_rows, 1)
        fits_all = len(self._found) <= min(MAX_SHOWN_ENTRIES, room)
        # A list that does not fit keeps one line to say how many entries are out of view
        self._shown_count = (
            len(self._found) if fits_all else max(min(MAX_SHOWN_ENTRIES, room - 1), 1)
        )
        self._top = scroll_top(
            self._top,
            selected=self._place,
            height=self._shown_count,
            line_count=len(self._found),
        )
        yield typed
        # Above the entries, so a small screen cuts those and not the problem
        if message is not None:
            yield message

        if not self._found:
            yield Text(self._nothing_found_message, style=ATTENTION_STYLE)
            return
        shown = self._found[self._top : self._top + self._shown_count]
        for place, entry in enumerate(shown, start=self._top):
            is_selected = place == self._place
            marker = f"{symbols.selected if is_selected else ' '} "
            width = max(options.max_width - len(marker), 0)
            label = Text(
                shorten_middle(display_text(entry.label), width, ellipsis=symbols.ellipsis),
                style="bold" if is_selected else "",
            )
            line = Text.assemble((marker, "bold" if is_selected else ""), label, no_wrap=True)
            note_width = width - label.cell_len - len(_NOTE_GAP)
            if entry.note and note_width > 0:
                note = shorten_middle(
                    display_text(entry.note), note_width, ellipsis=symbols.ellipsis
                )
                line.append(f"{_NOTE_GAP}{note}", style="dim")
            yield line
        below_count = len(self._found) - self._top - len(shown)
        hidden = [
            f"{count} {where}"
            for count, where in ((self._top, "above"), (below_count, "more"))
            if count
        ]
        if hidden and self._shown_count < room:
            yield Text(f"  {symbols.ellipsis} {', '.join(hidden)}", style="dim")
