"""Draw the folders of a project that files can be sorted into."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from rich.cells import cell_len
from rich.segment import Segments
from rich.text import Text

from neatfile.utils.paths import shorten_home
from neatfile.utils.text import display_text

from .result_trees import COLUMN_GAP, LEVEL_WIDTH, new_tree
from .text import fold_cells, linked_lines, output_width, symbols_for

if TYPE_CHECKING:
    from pathlib import Path

    from rich.console import Console
    from rich.tree import Tree

    from neatfile.models import Folder, Project

IGNORED_LABEL = "ignored"
ALSO_MATCHES_LABEL = "also matches"
_MIN_WORD_CELLS = 20
_WORD_SEPARATOR = ", "
_UNBOUNDED_WIDTH = 1_000_000


def describe_folder_count(count: int) -> str:
    """Say how many folders files can go to.

    Args:
        count (int): The number of folders.

    Returns:
        str: Such as `files can go to 1 folder` or `files can go to 9 folders`.
    """
    return f"files can go to {count} folder{'' if count == 1 else 's'}"


def _wrap_words(words: tuple[str, ...], *, room: int) -> list[str]:
    """Group words into lines that fit, folding a word that is wider than a line.

    Args:
        words (tuple[str, ...]): The words, at least one.
        room (int): The cells every line may use.

    Returns:
        list[str]: The lines, each of a whole word ending in a comma except the last.
    """
    lines: list[str] = []
    line = ""
    for word in words:
        # One cell is left for the comma that ends the line
        *pieces, last = fold_cells(word, room - 1)
        if not pieces and line and cell_len(line) + len(_WORD_SEPARATOR) + cell_len(last) < room:
            line = f"{line}{_WORD_SEPARATOR}{last}"
            continue
        if line:
            lines.append(f"{line},")
        lines.extend(pieces)
        line = last
    return [*lines, line]


def _add_inline(lines: list[Text], piece: Text, *, room: int) -> None:
    """Put a piece after the last line when it fits there, else on a line of its own."""
    last = lines[-1]
    if last.cell_len + len(COLUMN_GAP) + piece.cell_len <= room:
        last.append(COLUMN_GAP)
        last.append_text(piece)
    else:
        lines.append(piece)


def _add_words(lines: list[Text], words: tuple[str, ...], *, room: int) -> None:
    """Add the words that also match a folder, continuing under the first word when they wrap."""
    prefix = Text(f"{ALSO_MATCHES_LABEL} ", style="dim")
    inline_indent = lines[-1].cell_len + len(COLUMN_GAP) + prefix.cell_len
    if room - inline_indent >= _MIN_WORD_CELLS:
        head = lines[-1]
        head.append(COLUMN_GAP)
        indent = inline_indent
    else:
        head = Text()
        lines.append(head)
        indent = prefix.cell_len
    head.append_text(prefix)
    first, *rest = _wrap_words(
        tuple(display_text(word) for word in words), room=max(room - indent, 1)
    )
    head.append(first)
    lines.extend(Text(f"{' ' * indent}{line}") for line in rest)


def _folder_label(folder: Folder, *, room: int) -> Text:
    """Build a folder's lines: its name, whether it is ignored, and the words that also match it.

    The words of an ignored folder are left out, because an ignored folder is never matched.

    Args:
        folder (Folder): The folder.
        room (int): The cells a line may use, after the tree's guides.

    Returns:
        Text: The label. A name or list that is too wide continues on the lines below it.
    """
    lines = linked_lines(folder.path.name, folder.path, width=room)
    if folder.is_ignored:
        _add_inline(lines, Text(IGNORED_LABEL, style="dim"), room=room)
    elif folder.extra_words:
        _add_words(lines, folder.extra_words, room=room)
    return Text("\n").join(lines)


def _root_label(project: Project, *, width: int, divider: str) -> Text:
    """Build the project's lines: its name, its path, and how many folders files can go to."""
    lines = linked_lines(project.name, project.path, width=width, style="bold")
    first, *rest = fold_cells(shorten_home(display_text(str(project.path))), width)
    _add_inline(lines, Text(first, style="dim"), room=width)
    lines.extend(Text(line, style="dim") for line in rest)
    count = describe_folder_count(len(project.matchable_folders))
    tail = f" {divider} {count}"
    if lines[-1].cell_len + len(tail) <= width:
        lines[-1].append(tail, style="dim")
    else:
        lines.append(Text(count, style="dim"))
    return Text("\n").join(lines)


def print_project_tree(project: Project, *, console: Console) -> None:
    """Print the folders files can be sorted into, so a person can see where `sort` may file things.

    Each folder name is a link to the folder. A folder marked with `.neatfileignore` is labeled,
    because the folders below it can still match.

    Args:
        project (Project): The project to draw.
        console (Console): Where to print.
    """
    width = output_width(console)
    children_by_parent: defaultdict[Path, list[Folder]] = defaultdict(list)
    for folder in project.usable_folders:
        children_by_parent[folder.path.parent].append(folder)

    root = new_tree(_root_label(project, width=width, divider=symbols_for(console).divider))
    pending: list[tuple[Path, Tree, int]] = [(project.path, root, 1)]
    while pending:
        directory, branch, depth = pending.pop()
        for folder in sorted(
            children_by_parent[directory], key=lambda child: child.path.name.lower()
        ):
            label = _folder_label(folder, room=width - LEVEL_WIDTH * depth)
            pending.append((folder.path, branch.add(label), depth + 1))
    # A tree crops its lines to the console's width. A line kept whole can be searched and copied
    options = console.options.update(width=_UNBOUNDED_WIDTH, no_wrap=True, overflow="ignore")
    console.print(Segments(console.render(root, options)), end="", soft_wrap=True)
