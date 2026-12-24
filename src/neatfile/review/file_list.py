"""Select, filter, and scroll a list of files."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from itertools import groupby

from neatfile.utils.strings import comparable_text


def list_step(key: str, *, page: int) -> int | None:
    """Return how far a key moves the selection of a list, so every list moves alike.

    Args:
        key (str): A key name.
        page (int): How many rows one page holds.

    Returns:
        int | None: The rows to move, negative for up, or None when the key does not move it.
    """
    return {"up": -1, "down": 1, "pageup": -page, "pagedown": page}.get(key)


def scroll_top(top: int, *, selected: int, height: int, line_count: int, above: int = 0) -> int:
    """Return the first line to show, so the selected line is in view and the lines fill the height.

    Args:
        top (int): The first line shown before, which stays when it still works.
        selected (int): The place of the selected line.
        height (int): How many lines fit.
        line_count (int): How many lines there are.
        above (int): How many lines above the selected one to keep in view when there is room.

    Returns:
        int: The place of the first line to show.
    """
    highest_top = selected - above if height > above else selected
    top = max(min(top, highest_top, line_count - height), 0)
    return max(top, selected - height + 1)


@dataclass(frozen=True)
class ListRow:
    """Hold one file as the list shows it.

    Attributes:
        index (int): What identifies the file, unique in the list and the same when rows are replaced.
        group (str): The heading the row belongs under, or an empty string for no heading.
        included (bool): Whether the file will change.
        name (str): The filename to show. In a list with columns, the current one.
        new_name (str): What the list says about the new name, in a list with columns.
        is_renamed (bool): Whether `new_name` is the name the file gets, and not one that is only
            offered or a remark.
        note (str): More about the file, such as its folder, shown when there is room.
        status (str): Why the file does not change, shown at any width in place of the note.
        project (str): The project of the file, or what happens without one, shown at any width before
            the note or status.
        needs_attention (bool): Whether to mark the row, because a person must look closer at it.
        date_text (str): The date as written in the name, which stands out when it is there.
        filter_names (tuple[str, ...]): The names the filter looks in. Empty means `name`.
    """

    index: int
    group: str
    included: bool
    name: str
    note: str
    new_name: str = ""
    is_renamed: bool = False
    status: str = ""
    project: str = ""
    needs_attention: bool = False
    date_text: str = ""
    filter_names: tuple[str, ...] = ()


@dataclass(frozen=True)
class ListHeading:
    """Name a group of rows above its first one.

    Attributes:
        group (str): The name of the group.
        count (int): How many rows of the group show.
        needs_attention (bool): Whether to mark the heading, because a person must look closer.
    """

    group: str
    count: int
    needs_attention: bool = False


class FileList:
    """Keep one row selected and in view while a person moves, filters, and changes files."""

    def __init__(self, rows: Sequence[ListRow], *, attention_group: str | None = None) -> None:
        """Select the first row.

        Args:
            rows (Sequence[ListRow]): The rows in order, with the rows of each group together.
            attention_group (str | None): The group a person must look closer at, if there is one.
        """
        self._rows = tuple(rows)
        self._attention_group = attention_group
        self._filter_text = ""
        self._matching = self._rows
        # Survives a filter that matches nothing, so clearing the filter restores the selection
        self._last_selected = self._rows[0].index if self._rows else None
        self._top = 0
        self._page = 1

    @property
    def selected(self) -> int | None:
        """Return the `index` of the selected row, or None when no row matches."""
        return self._last_selected if self._matching else None

    @property
    def position(self) -> tuple[int, int]:
        """Return the selected row's place, from 1, and how many rows match. Both are 0 for none."""
        if not self._matching:
            return (0, 0)
        return (self._selected_place() + 1, len(self._matching))

    @property
    def filter_text(self) -> str:
        """Return the text that rows must contain to show. Empty shows every row."""
        return self._filter_text

    @property
    def hidden_count(self) -> int:
        """Return how many rows the filter hides."""
        return len(self._rows) - len(self._matching)

    @property
    def has_new_names(self) -> bool:
        """Return whether any row, also a hidden one, says something about a new name."""
        return any(row.new_name for row in self._rows)

    @property
    def page(self) -> int:
        """Return how many rows the list showed when it was last drawn, at least 1."""
        return self._page

    def move(self, step: int) -> None:
        """Select another row, stopping at the first and the last.

        Args:
            step (int): How many rows to go down, or up when negative.
        """
        if self._matching:
            place = min(max(self._selected_place() + step, 0), len(self._matching) - 1)
            self._last_selected = self._matching[place].index

    def set_filter(self, text: str) -> None:
        """Show only the rows with a name that contains some text, in any letter case.

        Args:
            text (str): The text to look for. Empty shows every row.
        """
        if text == self._filter_text:
            return
        self._filter_text = text
        self._show_matching(previous=self._rows, kept=frozenset())

    def replace_rows(self, rows: Sequence[ListRow]) -> None:
        """Show changed files under the same filter, with the same file selected.

        A file that is shown stays until the filter text changes, also when its new name does not
        match. If it left, the next key would change the file that took its place.

        Args:
            rows (Sequence[ListRow]): The rows in order, with the rows of each group together.
        """
        previous = self._rows
        self._rows = tuple(rows)
        self._show_matching(previous=previous, kept={row.index for row in self._matching})

    def visible(self, height: int) -> tuple[ListRow | ListHeading | None, ...]:
        """Return the lines to show, scrolled so the selected row and its heading are among them.

        Args:
            height (int): The most lines to return.

        Returns:
            tuple[ListRow | ListHeading | None, ...]: Rows and headings, with None for the blank
                line between groups.
        """
        if height <= 0 or not self._matching:
            return ()

        lines: list[ListRow | ListHeading | None] = []
        heading_places: list[int] = []
        selected_line = 0
        for group, group_rows in groupby(self._matching, key=lambda row: row.group):
            rows = tuple(group_rows)
            if lines:
                lines.append(None)
            if group:
                heading_places.append(len(lines))
                lines.append(
                    ListHeading(
                        group=group,
                        count=len(rows),
                        needs_attention=group == self._attention_group,
                    )
                )
            for row in rows:
                if row.index == self._last_selected:
                    selected_line = len(lines)
                lines.append(row)

        # The top line stays free for the heading, unless the selected row needs the only line
        self._top = scroll_top(
            self._top, selected=selected_line, height=height, line_count=len(lines), above=1
        )

        shown = lines[self._top : self._top + height]
        if height > 1 and isinstance(shown[0], ListRow) and shown[0].group:
            shown[0] = lines[max(place for place in heading_places if place < self._top)]
        self._page = max(sum(isinstance(line, ListRow) for line in shown), 1)
        return tuple(shown)

    def _selected_place(self) -> int:
        """Return where the selected row is among the matching rows."""
        return next(
            place for place, row in enumerate(self._matching) if row.index == self._last_selected
        )

    def _show_matching(self, *, previous: Sequence[ListRow], kept: Collection[int]) -> None:
        """Apply the filter, and move the selection to the nearest row when its row is gone.

        Args:
            previous (Sequence[ListRow]): The rows whose order decides which row is nearest.
            kept (Collection[int]): The rows to show whether they match or not.
        """
        wanted = comparable_text(self._filter_text)
        self._matching = tuple(
            row
            for row in self._rows
            if not wanted
            or row.index in kept
            or any(wanted in comparable_text(name) for name in row.filter_names or (row.name,))
        )
        remaining = [row.index for row in self._matching]
        if not remaining or self._last_selected in remaining:
            return

        places = {row.index: place for place, row in enumerate(previous)}
        old_place = places.get(self._last_selected, 0) if self._last_selected is not None else 0
        known = [index for index in remaining if index in places]
        if known:
            # On a tie, the row below moves up into the place of the one that is gone
            self._last_selected = min(
                known,
                key=lambda index: (abs(places[index] - old_place), places[index] < old_place),
            )
        else:
            self._last_selected = remaining[min(old_place, len(remaining) - 1)]
