"""Edit one line of text."""

from dataclasses import dataclass

from rich.text import Text

from neatfile.utils.text import display_text


@dataclass
class TextInput:
    """Hold a line of text a person is typing.

    Attributes:
        text (str): The text so far.
        cursor (int): The place in the text where typed characters go.
    """

    text: str = ""
    cursor: int = 0

    def press(self, key: str) -> bool:
        """Edit the text with one key, so a screen can offer each key here before using it itself.

        Args:
            key (str): A key name, or the typed character itself.

        Returns:
            bool: Whether the key edits text, even when there was nothing to delete or move past.
        """
        character = " " if key == "space" else key
        if len(character) == 1:
            self._replace(start=self.cursor, end=self.cursor, new_text=character)
            return True

        match key:
            case "backspace":
                self._replace(start=max(self.cursor - 1, 0), end=self.cursor)
            case "delete":
                self._replace(start=self.cursor, end=self.cursor + 1)
            case "left":
                self.cursor = max(self.cursor - 1, 0)
            case "right":
                self.cursor = min(self.cursor + 1, len(self.text))
            case "home":
                self.cursor = 0
            case "end":
                self.cursor = len(self.text)
            case _:
                return False
        return True

    def with_cursor(self) -> Text:
        """Draw the text with the cursor on it, because a full screen hides the terminal's cursor.

        Returns:
            Text: The text, safe to print, with the character at the cursor in reverse.
        """
        shown = Text(f"{display_text(self.text)} ")
        shown.stylize("reverse", self.cursor, self.cursor + 1)
        return shown

    def _replace(self, *, start: int, end: int, new_text: str = "") -> None:
        """Replace part of the text and put the cursor after the replacement."""
        self.text = self.text[:start] + new_text + self.text[end:]
        self.cursor = start + len(new_text)
