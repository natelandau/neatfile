"""Hold the newest run while a person chooses, key by key, which files go back."""

from collections.abc import Sequence
from datetime import datetime

from rich.console import RenderableType

from neatfile.features import (
    JournalEntry,
    UndoOutcome,
    UndoPreview,
    UndoResult,
    newest_run,
)
from neatfile.views.result_trees import folder_label
from neatfile.views.text import describe_age

from .closing_keys import ANSWER_KEYS, QUIT_HINT, ClosingKeys
from .file_details import EditedField, ProblemDetails, SizedDetails, TextDetails
from .file_list import FileList, ListRow
from .layout import HINT_DIVIDER, details_rows, two_panes
from .list_filter import NO_NAME_MATCHES_MESSAGE, ListFilter, ListKey
from .review_labels import CLEAR_FILTER_HINT, FILTER_HINT, FILTER_KEYS, title_with_filter
from .screen_model import ScreenOutcome
from .undo_details import UndoDetails

WILL_GO_BACK_GROUP = "Will go back"
ALREADY_BACK_GROUP = "Already back"
CANNOT_GO_BACK_GROUP = "Cannot go back"
_GROUP_ORDER = (WILL_GO_BACK_GROUP, ALREADY_BACK_GROUP, CANNOT_GO_BACK_GROUP)
KEPT_LABEL = "kept"
LET_GO_LABEL = "let go"
_STATUS_LABELS = {UndoOutcome.KEPT: KEPT_LABEL, UndoOutcome.LET_GO: LET_GO_LABEL}

PUT_BACK_HINT = "a put {count} back"
REMOVE_HINT = "a remove {count} from the undo journal"
KEEP_HINT = "space keep"
RETURN_HINT = "space put back"
LET_GO_HINT = "space let go"
WAIT_HINT = "space keep waiting"
_SPACE_HINTS = {
    UndoOutcome.RESTORED: KEEP_HINT,
    UndoOutcome.KEPT: RETURN_HINT,
    UndoOutcome.FOLDER_MISSING: LET_GO_HINT,
    UndoOutcome.LET_GO: WAIT_HINT,
}


def undo_title(*, command: str | None, ran_at: datetime, now: datetime) -> str:
    """Name the run that goes back, so a person can tell it is the one they mean.

    Args:
        command (str | None): The command of the run, or None when the journal does not say.
        ran_at (datetime): When the run changed its first file.
        now (datetime): The current time.

    Returns:
        str: The title, not yet safe to print.
    """
    return f"Undo {command or 'the run'} from {describe_age(ran_at, now=now)}"


class UndoState:
    """Show the newest run and let a person keep or let go of single files before the others go back."""

    def __init__(self, entries: Sequence[JournalEntry]) -> None:
        """Start with every file of the newest run going back that can, and the first one selected.

        Args:
            entries (Sequence[JournalEntry]): Every readable journal entry, at least one, in file
                order. Older runs are not shown, but tell where a replaced file belongs.

        Raises:
            UndoError: If a path cannot be checked.
        """
        self._entries = newest_run(entries)
        self._title = undo_title(
            command=self._entries[0].command,
            ran_at=self._entries[0].committed_at,
            now=datetime.now().astimezone(),
        )
        # A large run comes from few folders, and naming one asks for the current directory
        labels = {
            folder: folder_label(folder, None)
            for folder in {entry.source.parent for entry in self._entries}
        }
        self._folders = [labels[entry.source.parent] for entry in self._entries]
        self._preview = UndoPreview(entries)
        self._kept: frozenset[JournalEntry] = frozenset()
        self._results = self._predict()
        self._list = FileList(self._ordered_rows())
        self._filter = ListFilter(self._list)
        self._is_filtering = False
        self._closing = ClosingKeys()

    @property
    def kept(self) -> frozenset[JournalEntry]:
        """Return the entries whose files a person keeps as they are or lets go."""
        return self._kept

    @property
    def results(self) -> tuple[UndoResult, ...]:
        """Return what applying does with each file as the screen shows it, in the order of the run."""
        return self._results

    @property
    def takes_text(self) -> bool:
        """Report whether typed characters go to the filter, rather than act as keys."""
        return self._is_filtering

    def press(self, key: str) -> ScreenOutcome | None:
        """Change the state for one key.

        Args:
            key (str): A key name from `ScreenModel.press`, or the typed character itself.

        Returns:
            ScreenOutcome | None: How the screen closes, or None to stay open.

        Raises:
            UndoError: If keeping or returning a file needs a path that cannot be checked.
        """
        if key == "interrupt":
            return ScreenOutcome.INTERRUPT
        if self._is_filtering:
            self._is_filtering = self._filter.press(key)
            return None
        if self._closing.is_asking:
            return self._closing.answer(key)
        self._closing.message = None
        match self._filter.press_in_list(key):
            case ListKey.START_FILTERING:
                self._is_filtering = True
            case ListKey.UNHANDLED if key == "space":
                self._keep_or_return()
            case list_key:
                return self._closing.press(
                    list_key,
                    can_apply=any(result.outcome.removes_entry for result in self._results),
                    has_changes=bool(self._kept),
                )
        return None

    def render(self, *, width: int, height: int) -> RenderableType:
        """Draw the current state.

        Args:
            width (int): The columns of the screen.
            height (int): The rows of the screen.

        Returns:
            RenderableType: The whole screen.
        """
        return two_panes(
            title=title_with_filter(
                self._title,
                filter_text=self._filter.text,
                hidden_count=self._list.hidden_count,
            ),
            files=self._list,
            details=self._details(rows=details_rows(width=width, height=height)),
            keys=self._key_line(),
            width=width,
            height=height,
            is_details_active=self._is_filtering,
        )

    # Changes

    def _keep_or_return(self) -> None:
        """Keep or let go of the selected file, or take that back, then check every file again."""
        selected = self._list.selected
        if selected is None:
            return
        entry = self._entries[selected]
        match self._results[selected].outcome:
            case UndoOutcome.KEPT | UndoOutcome.LET_GO:
                self._kept -= {entry}
            case UndoOutcome.RESTORED | UndoOutcome.FOLDER_MISSING:
                self._kept |= {entry}
            case _:
                return
        self._results = self._predict()
        self._list.replace_rows(self._ordered_rows())

    def _predict(self) -> tuple[UndoResult, ...]:
        """Return what undo would do with each file, in the order of the run."""
        return self._preview.predict(kept=self._kept)

    # Drawing

    def _ordered_rows(self) -> list[ListRow]:
        """Return the files that go back or are kept, then those that are back or cannot go back."""
        rows = [self._row(index) for index in range(len(self._entries))]
        return sorted(rows, key=lambda row: _GROUP_ORDER.index(row.group))

    def _row(self, index: int) -> ListRow:
        """Build the list row for one file, under its original name."""
        entry, outcome = self._entries[index], self._results[index].outcome
        match outcome:
            # A kept file holds its place, so Space followed by Down reaches the next file
            case UndoOutcome.RESTORED | UndoOutcome.KEPT:
                group = WILL_GO_BACK_GROUP
            case UndoOutcome.ALREADY_BACK:
                group = ALREADY_BACK_GROUP
            case _:
                group = CANNOT_GO_BACK_GROUP
        return ListRow(
            index=index,
            group=group,
            included=outcome is UndoOutcome.RESTORED,
            name=entry.source.name,
            note=self._folders[index],
            status=_STATUS_LABELS.get(outcome, ""),
            filter_names=(entry.source.name, entry.destination.name),
        )

    def _details(self, *, rows: int) -> RenderableType:
        """Explain the selected file, below the filter while a person types it."""
        details: SizedDetails | TextDetails = TextDetails(NO_NAME_MATCHES_MESSAGE)
        if (selected := self._list.selected) is not None:
            result = self._results[selected]
            details = UndoDetails(
                rows=rows,
                result=result,
                kept_file_has_name=result.outcome is UndoOutcome.ORIGINAL_NAME_TAKEN
                and any(
                    self._preview.is_same_path(other.entry.destination, result.entry.source)
                    for other in self._results
                    if other.outcome is UndoOutcome.KEPT
                ),
            )
        if self._is_filtering:
            return EditedField("Filter", typed=self._filter.typed, message=None, details=details)
        if self._closing.message is not None:
            return ProblemDetails(self._closing.message, details=details)
        return details

    def _key_line(self) -> str:
        """Name the keys that do something now."""
        if self._is_filtering:
            return FILTER_KEYS
        if self._closing.is_asking:
            return ANSWER_KEYS

        hints = []
        outcomes = [result.outcome for result in self._results]
        if put_back_count := outcomes.count(UndoOutcome.RESTORED):
            hints.append(PUT_BACK_HINT.format(count=put_back_count))
        elif removed_count := sum(outcome.removes_entry for outcome in outcomes):
            hints.append(REMOVE_HINT.format(count=removed_count))
        hints.extend([QUIT_HINT, HINT_DIVIDER])
        if self._filter.text:
            hints.append(CLEAR_FILTER_HINT)
        selected = self._list.selected
        if selected is not None and outcomes[selected] in _SPACE_HINTS:
            hints.append(_SPACE_HINTS[outcomes[selected]])
        hints.append(FILTER_HINT)
        return "  ".join(hints)
