"""Explain what an undo does with one file: where it is, where it goes, and what stops it."""

from dataclasses import dataclass

from rich.console import Console, ConsoleOptions, RenderResult
from rich.segment import Segment, SegmentLines
from rich.text import Text

from neatfile.features import UndoOutcome, UndoResult
from neatfile.utils.text import display_text
from neatfile.views.text import ATTENTION_STYLE, CHANGE_STYLE, shorten_middle, symbols_for

from .file_details import SizedDetails, longest_fit

NOW_LABEL = "Now"
AFTER_LABEL = "After undo"
STAYS_MESSAGE = "stays where it is"
NOTHING_MOVES_MESSAGE = "does not go back"
BACKUP_RETURNS_MESSAGE = "The file it replaced comes back from its backup."
BACKUP_STAYS_MESSAGE = "The backup of the file it replaced stays where it is."
ENDED_UNDO_MESSAGE = (
    "Undo can no longer put back {path} for an older run, so that entry leaves the undo journal."
)
MISSING_FOLDER_LABEL = "Folder not found: "
FILE_FOUND_MESSAGE = "The file itself was found."
FILE_NOT_FOUND_MESSAGE = "The file itself was not found."
KEPT_FILE_HAS_NAME_MESSAGE = (
    "A file you keep has its old name. Press space on that file to free the name."
)
UNDO_ADVICE_MESSAGES: dict[UndoOutcome, str] = {
    UndoOutcome.ALREADY_BACK: "It has its old name already, so it only leaves the undo journal.",
    UndoOutcome.LET_GO: "You let it go. It leaves the undo journal, and nothing moves.",
    UndoOutcome.KEPT: "It leaves the undo journal, so the next undo can reach an older run.",
    UndoOutcome.ORIGINAL_NAME_TAKEN: "Another file has its old name. Move or rename that file, then undo again.",
    UndoOutcome.FOLDER_MISSING: "Bring the folder back or reconnect its drive. Or press space to let the file go.",
    UndoOutcome.NOT_FOUND: "It was moved or deleted since, so it leaves the undo journal.",
    UndoOutcome.REPLACED_BY_KEPT_FILE: "A file you keep replaced it, so it stays in its backup. The next undo can put it back.",
    UndoOutcome.LATER_CHANGE_STAYS: "A later change of the run must go back first. Look for it in this list, then undo again.",
    UndoOutcome.LOST: "Undo lost track of it after a move, deletion, or replacement, so it leaves the undo journal.",
}

_INDENT = Segment("  ")
# Two labels, each with one line below it
_SPREAD_ROWS = 4
_PANE_ROWS_PER_PATH_ROW = 4

type _Line = list[Segment]


@dataclass(frozen=True)
class UndoDetails(SizedDetails):
    """Show what an undo does with one file, with long paths shortened before the reason is cut.

    Attributes:
        result (UndoResult): What undo would do with the file now.
        kept_file_has_name (bool): Whether a kept file is what has the original name.
    """

    result: UndoResult
    kept_file_has_name: bool

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        """Yield both paths, then why the file stays or what else changes."""
        messages = self._message_lines(console=console, options=options)
        room = self.rows - len(messages)
        if room < _SPREAD_ROWS:
            paths = self._compact_paths(console=console, options=options)
        else:
            paths = self._spread_paths(console=console, options=options, room=room)
        yield SegmentLines(paths, new_lines=True)
        if messages:
            if len(paths) < room:
                yield Segment.line()
            yield SegmentLines(messages, new_lines=True)

    def _path_rows(self) -> tuple[tuple[str, str, str], ...]:
        """Return the path the file has and the path it gets, each with its label and style."""
        entry, outcome = self.result.entry, self.result.outcome
        missing_folder = self.result.missing_folder
        now = entry.source if outcome is UndoOutcome.ALREADY_BACK else entry.destination
        if missing_folder is not None and missing_folder.file_path is not None:
            now = missing_folder.file_path
        match outcome:
            case UndoOutcome.FOLDER_MISSING | UndoOutcome.LET_GO if (
                missing_folder is not None and missing_folder.file_path is None
            ):
                after = NOTHING_MOVES_MESSAGE
            case UndoOutcome.RESTORED:
                after = display_text(str(entry.source))
            case UndoOutcome.NOT_FOUND | UndoOutcome.LATER_CHANGE_STAYS | UndoOutcome.LOST:
                after = NOTHING_MOVES_MESSAGE
            case _:
                after = STAYS_MESSAGE
        after_style = CHANGE_STYLE if outcome is UndoOutcome.RESTORED else ""
        return ((NOW_LABEL, display_text(str(now)), ""), (AFTER_LABEL, after, after_style))

    def _compact_paths(self, *, console: Console, options: ConsoleOptions) -> list[_Line]:
        """Return one line for each path, beside its label."""
        ellipsis = symbols_for(console).ellipsis
        label_width = max(len(NOW_LABEL), len(AFTER_LABEL)) + 2
        value_width = max(options.max_width - label_width, 1)
        lines: list[_Line] = []
        for label, value, style in self._path_rows():
            shown = shorten_middle(value, value_width, ellipsis=ellipsis)
            text = Text.assemble((f"{label:<{label_width}}", "dim"), (shown, style))
            lines.extend(console.render_lines(text, options))
        return lines

    def _spread_paths(self, *, console: Console, options: ConsoleOptions, room: int) -> list[_Line]:
        """Return each path below its label, cut in the middle as far as needed."""
        ellipsis = symbols_for(console).ellipsis
        rows = self._path_rows()
        width = max(options.max_width - _INDENT.cell_length, 1)

        def draw(length: int) -> list[_Line]:
            lines: list[_Line] = []
            for label, value, style in rows:
                shown = Text(
                    shorten_middle(value, length, ellipsis=ellipsis), style=style, overflow="fold"
                )
                lines.extend(console.render_lines(Text(label, style="dim"), options))
                lines.extend(
                    [_INDENT, *line]
                    for line in console.render_lines(shown, options.update(width=width))
                )
            return lines

        return longest_fit(
            draw,
            longest=max(Text(value).cell_len for _, value, _ in rows),
            line_width=width,
            room=room,
        )

    def _message_lines(self, *, console: Console, options: ConsoleOptions) -> list[_Line]:
        """Return why the file stays, or what happens to the file it replaced."""
        outcome = self.result.outcome
        ellipsis = symbols_for(console).ellipsis
        # A long path must leave room for the other messages
        path_width = options.max_width * max(self.rows // _PANE_ROWS_PER_PATH_ROW, 1)
        messages: list[str] = []
        advice = UNDO_ADVICE_MESSAGES.get(outcome)
        missing_folder = self.result.missing_folder
        if outcome is UndoOutcome.FOLDER_MISSING and missing_folder is not None:
            file_message = (
                FILE_NOT_FOUND_MESSAGE if missing_folder.file_path is None else FILE_FOUND_MESSAGE
            )
            folder = shorten_middle(
                display_text(str(missing_folder.path)),
                path_width - len(MISSING_FOLDER_LABEL),
                ellipsis=ellipsis,
            )
            messages.append(f"{MISSING_FOLDER_LABEL}{folder}")
            advice = f"{file_message} {advice}"
        if self.kept_file_has_name:
            messages.append(KEPT_FILE_HAS_NAME_MESSAGE)
        elif advice is not None:
            messages.append(advice)
        if self.result.backup_restored:
            messages.append(BACKUP_RETURNS_MESSAGE)
        elif self.result.backup_stays or (
            outcome.is_left_by_choice and self.result.entry.backup is not None
        ):
            messages.append(BACKUP_STAYS_MESSAGE)
        messages.extend(
            ENDED_UNDO_MESSAGE.format(
                path=shorten_middle(display_text(str(path)), path_width - 1, ellipsis=ellipsis)
            )
            for path in self.result.ended_undo_of
        )
        if not messages:
            return []
        is_problem = outcome.is_failure or self.result.ended_undo_of
        text = Text(
            "\n".join(messages), style=ATTENTION_STYLE if is_problem else "", overflow="fold"
        )
        return console.render_lines(text, options)
