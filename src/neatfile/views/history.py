"""Print the runs the undo journal holds."""

from collections.abc import Sequence
from datetime import datetime

from rich.cells import cell_len
from rich.console import Console
from rich.text import Text

from neatfile.features import RunSummary
from neatfile.utils.text import display_text

from .result_trees import COLUMN_GAP, count_files
from .text import describe_age, linked, pad_cells, shorten_middle

UNKNOWN_COMMAND = "unknown"
MORE_FOLDERS_NOTE = " and {count} more"
# Wide enough for every command neatfile records, so only an edited journal gets one shortened
_MIN_COMMAND_CELLS = 8
_MIN_FOLDER_CELLS = 3


def _more_folders_note(run: RunSummary) -> str:
    """Say how many folders a run has besides the first, or nothing when it has one."""
    return MORE_FOLDERS_NOTE.format(count=len(run.folders) - 1) if len(run.folders) > 1 else ""


def _folder_cell(run: RunSummary, *, width: int) -> Text:
    """Build the folder of a run as a link, shortened in the middle to fit `width` cells.

    Args:
        run (RunSummary): The run.
        width (int): The most cells the folder and the note on further folders may use.

    Returns:
        Text: The first folder, then how many more there are, when the run has more than one.
    """
    note = _more_folders_note(run)
    folder = run.folders[0]
    shown = shorten_middle(display_text(str(folder)), max(width - cell_len(note), 1))
    return Text.assemble(linked(shown, folder), (note, "dim"))


def print_history(runs: Sequence[RunSummary], *, console: Console, now: datetime) -> None:
    """Print one aligned row for each run, so a person can tell which one undo would revert.

    Only the folder is ever shortened, so the age, command, and count stay whole.

    Args:
        runs (Sequence[RunSummary]): The runs to list, in the order to print them.
        console (Console): Where to print.
        now (datetime): The current time, to say how long ago each run was.
    """
    ages = [describe_age(run.started_at, now=now) for run in runs]
    commands = [display_text(run.command) if run.command else UNKNOWN_COMMAND for run in runs]
    counts = [count_files(run.file_count) for run in runs]
    age_width = max(map(cell_len, ages))
    count_width = max(map(cell_len, counts))
    other_width = age_width + count_width + 3 * cell_len(COLUMN_GAP)
    widest_note = max(cell_len(_more_folders_note(run)) for run in runs)
    # Only a command from an edited journal is long enough to be shortened
    command_room = max(
        console.width - other_width - widest_note - _MIN_FOLDER_CELLS, _MIN_COMMAND_CELLS
    )
    commands = [shorten_middle(command, command_room) for command in commands]
    command_width = max(map(cell_len, commands))
    folder_width = console.width - (other_width + command_width)

    for run, age, command, count in zip(runs, ages, commands, counts, strict=True):
        row = Text.assemble(
            (pad_cells(age, age_width), "dim"),
            COLUMN_GAP,
            pad_cells(command, command_width),
            COLUMN_GAP,
            pad_cells(count, count_width, align_right=True),
            COLUMN_GAP,
            _folder_cell(run, width=folder_width),
        )
        console.print(row, soft_wrap=True, highlight=False)
