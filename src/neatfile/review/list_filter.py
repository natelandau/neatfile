"""Type a filter that narrows a file list, and move through the list."""

from enum import Enum, auto

from .file_list import FileList, list_step
from .text_input import TextInput

NO_NAME_MATCHES_MESSAGE = "No name matches the filter"


class ListKey(Enum):
    """Name what a key pressed in a file list asks of the screen."""

    HANDLED = auto()
    APPLY = auto()
    ACCEPT = auto()
    BACK = auto()
    QUIT = auto()
    START_FILTERING = auto()
    UNHANDLED = auto()


_ENDING_KEYS = {
    "a": ListKey.APPLY,
    "enter": ListKey.ACCEPT,
    "escape": ListKey.BACK,
    "q": ListKey.QUIT,
}


class ListFilter:
    """Hold the filter of a file list, and apply each change to it while a person types."""

    def __init__(self, files: FileList) -> None:
        """Start without a filter.

        Args:
            files (FileList): The list to narrow.
        """
        self._files = files
        self.typed = TextInput()

    @property
    def text(self) -> str:
        """Return the text that names must contain to show. Empty shows every file."""
        return self._files.filter_text

    def open(self) -> None:
        """Start typing, after the text the filter already has."""
        self.typed = TextInput(text=self.text, cursor=len(self.text))

    def clear(self) -> None:
        """Show every file again."""
        self._files.set_filter("")

    def press_in_list(self, key: str) -> ListKey:
        """Handle a key that every file list shares: move, filter, or end the review.

        Call it while no field takes the keys, so each screen handles only its own keys.

        Args:
            key (str): A key name, or the typed character itself.

        Returns:
            ListKey: What the key asks of the screen.
        """
        step = list_step({"k": "up", "j": "down"}.get(key, key), page=self._files.page)
        if step is not None:
            self._files.move(step)
            return ListKey.HANDLED
        match key:
            case "escape" if self.text:
                self.clear()
            case "a" | "enter" | "escape" | "q":
                return _ENDING_KEYS[key]
            case "/":
                self.open()
                return ListKey.START_FILTERING
            case _:
                return ListKey.UNHANDLED
        return ListKey.HANDLED

    def press(self, key: str) -> bool:
        """Change the filter, or the selection, with one key.

        Args:
            key (str): A key name, or the typed character itself.

        Returns:
            bool: Whether the person is still typing. Enter keeps the filter and Esc clears it.
        """
        step = list_step(key, page=self._files.page)
        match key:
            case "enter":
                return False
            case "escape":
                self.clear()
                return False
            case _ if step is not None:
                self._files.move(step)
            case _ if self.typed.press(key):
                self._files.set_filter(self.typed.text)
        return True
