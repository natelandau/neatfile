"""Build the parts that every tree of files shares."""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum, auto
from pathlib import Path

from rich.cells import cell_len
from rich.console import Console
from rich.text import Text
from rich.tree import Tree

from neatfile.models import Project
from neatfile.utils.paths import display_path
from neatfile.utils.text import display_text

from .text import linked

# Rich draws each tree level this wide
LEVEL_WIDTH = 4
COLUMN_GAP = "  "
DRY_RUN_LABEL = "Dry run"


class ReportKind(Enum):
    """Name what a report describes, which decides its headings, verbs, and links."""

    DONE = auto()
    DRY_RUN = auto()
    PREVIEW = auto()

    @property
    def is_prediction(self) -> bool:
        """Report whether the report describes changes that have not happened."""
        return self is not ReportKind.DONE


def count_files(count: int) -> str:
    """Write a number of files in words that fit it.

    Args:
        count (int): How many files.

    Returns:
        str: Such as `1 file` or `2 files`.
    """
    return f"{count} file" if count == 1 else f"{count} files"


def shown_path(path: Path) -> str:
    """Shorten a path and make it safe to print.

    Args:
        path (Path): The path to show.

    Returns:
        str: The path from the current directory when it is inside it, else the whole path.
    """
    return display_text(str(display_path(path)))


def folder_name(folder: Path) -> str:
    """Name a folder as a person would from the current directory.

    Args:
        folder (Path): The folder's absolute path.

    Returns:
        str: The folder's path, or its name when it is the current directory. Not yet safe to print.
    """
    shown = display_path(folder)
    return folder.name if shown == Path() else str(shown)


def folder_label(folder: Path, project: Project | None) -> str:
    """Name a folder the way a person would, so every view of a run names it alike.

    Args:
        folder (Path): The folder's absolute path.
        project (Project | None): The project the run sorts into, if any.

    Returns:
        str: The path from the project root for a folder inside the project, else the path from the
            current directory when that is shorter. Not yet safe to print.
    """
    if project is not None and folder == project.path:
        label = project.name
    elif project is not None and folder.is_relative_to(project.path):
        label = str(folder.relative_to(project.path))
    else:
        label = folder_name(folder)
    return label.rstrip("/")


def new_tree(heading: Text) -> Tree:
    """Start a tree in the style every report uses.

    Args:
        heading (Text): The line above the files.

    Returns:
        Tree: The tree, with nothing under the heading.
    """
    return Tree(heading, guide_style="dim")


def reported_name(path: Path, *, console: Console) -> Text:
    """Name a file that did not change: a link in a terminal, else its path, since a log has no links.

    Args:
        path (Path): Where the file is.
        console (Console): Where the name prints.

    Returns:
        Text: The name or path.
    """
    if console.is_terminal:
        return linked(path.name, path)
    return Text(shown_path(path))


@dataclass(frozen=True)
class ReportedFile:
    """Hold a file that did not change, why, and any detail to show under it.

    Attributes:
        name (Text): What to call the file.
        reason (str): Why it did not change, safe to print.
        detail (Text | None): More to show below the file.
    """

    name: Text
    reason: str
    detail: Text | None = None


def add_reported(tree: Tree, files: Sequence[ReportedFile], *, width: int) -> Tree:
    """Add files with their reasons to a tree, side by side when every reason fits on its line.

    Args:
        tree (Tree): The tree to add to.
        files (Sequence[ReportedFile]): The files, at least one.
        width (int): The columns of the console.

    Returns:
        Tree: The same tree.
    """
    name_width = max(file.name.cell_len for file in files)
    reason_width = max(cell_len(file.reason) for file in files)
    is_beside = LEVEL_WIDTH + name_width + len(COLUMN_GAP) + reason_width <= width
    for file in files:
        padding = " " * (name_width - file.name.cell_len) + COLUMN_GAP
        node = tree.add(
            Text.assemble(file.name, padding if is_beside else "\n", (file.reason, "dim"))
        )
        if file.detail is not None:
            node.add(file.detail)
    return tree


def print_blocks(blocks: Sequence[Tree | Text], *, console: Console) -> None:
    """Print the trees and lines of a report with an empty line between them.

    Args:
        blocks (Sequence[Tree | Text]): What to print, in order.
        console (Console): Where to print.
    """
    for index, block in enumerate(blocks):
        if index:
            console.print()
        # A line break inside a command or path would stop it from being copied whole
        console.print(block, soft_wrap=isinstance(block, Text))
