"""Find a project folder by typing parts of its path."""

from dataclasses import dataclass
from pathlib import Path

from rich.console import Console, ConsoleOptions, RenderResult
from rich.text import Text

from neatfile.models import Project
from neatfile.utils.strings import comparable_text
from neatfile.utils.text import display_text
from neatfile.views.text import shorten_middle, symbols_for

from .file_list import list_step, scroll_top
from .text_input import TextInput

MAX_SHOWN_FOLDERS = 8
NO_FOLDER_FOUND_MESSAGE = "No folder has all these words"

_FIELD_LABEL = "Folder  "


@dataclass(frozen=True)
class _FoundFolder:
    """Hold a folder a file can go to, ready to be searched."""

    path: Path
    label: str
    searched_label: str
    searched_name: str


class FolderSearch:
    """Keep the best folders for some typed words, with one of them selected.

    The list scrolls to keep the selected folder in view. Drawing it sets how many folders fit.

    Attributes:
        rows (int): How many lines there are to draw on.
    """

    def __init__(self, project: Project):
        """List the project's folders, except ignored ones and those below its depth.

        Args:
            project (Project): The project to search.
        """
        self.rows = MAX_SHOWN_FOLDERS + 1
        self._folders = [
            _FoundFolder(
                path=folder.path,
                label=(label := str(folder.path.relative_to(project.path))),
                searched_label=comparable_text(label),
                searched_name=comparable_text(folder.path.name),
            )
            for folder in project.matchable_folders
        ]
        self._typed = TextInput()
        self._found = self._folders
        self._place = 0
        self._top = 0
        self._shown_count = MAX_SHOWN_FOLDERS

    @property
    def selected(self) -> Path | None:
        """Return the resolved path of the selected folder, or None when nothing was found."""
        return self._found[self._place].path.resolve() if self._found else None

    def press(self, key: str) -> None:
        """Change the words or the selected folder with one key.

        Args:
            key (str): A key name, or the typed character itself.
        """
        step = list_step(key, page=self._shown_count)
        if step is not None:
            self._place = max(min(self._place + step, len(self._found) - 1), 0)
        elif self._typed.press(key):
            self._find()

    def _find(self) -> None:
        """Find the folders whose path has every typed word, those named by the words first."""
        words = comparable_text(self._typed.text).split()

        def rank(folder: _FoundFolder) -> tuple[int, int]:
            unnamed_count = sum(word not in folder.searched_name for word in words)
            return unnamed_count, len(folder.path.parts) if words else 0

        # Sorting keeps path order between folders of one rank
        self._found = sorted(
            (
                folder
                for folder in self._folders
                if all(word in folder.searched_label for word in words)
            ),
            key=rank,
        )
        self._place = 0

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        """Yield the typed words, then as many folders as fit, one line each."""
        symbols = symbols_for(console)
        field = Text.assemble((_FIELD_LABEL, "dim"), self._typed.with_cursor(), overflow="fold")
        room = max(self.rows - len(console.render_lines(field, options)), 1)
        fits_all = len(self._found) <= min(MAX_SHOWN_FOLDERS, room)
        # A list that does not fit keeps one line to say how many folders are out of view
        self._shown_count = (
            len(self._found) if fits_all else max(min(MAX_SHOWN_FOLDERS, room - 1), 1)
        )
        self._top = scroll_top(
            self._top,
            selected=self._place,
            height=self._shown_count,
            line_count=len(self._found),
        )
        yield field

        if not self._found:
            yield Text(NO_FOLDER_FOUND_MESSAGE, style="yellow")
            return
        shown = self._found[self._top : self._top + self._shown_count]
        for place, folder in enumerate(shown, start=self._top):
            is_selected = place == self._place
            marker = f"{symbols.selected if is_selected else ' '} "
            label = shorten_middle(
                display_text(folder.label),
                max(options.max_width - len(marker), 0),
                ellipsis=symbols.ellipsis,
            )
            yield Text(f"{marker}{label}", style="bold" if is_selected else "", no_wrap=True)
        below_count = len(self._found) - self._top - len(shown)
        hidden = [
            f"{count} {where}"
            for count, where in ((self._top, "above"), (below_count, "more"))
            if count
        ]
        if hidden and self._shown_count < room:
            yield Text(f"  {symbols.ellipsis} {', '.join(hidden)}", style="dim")
