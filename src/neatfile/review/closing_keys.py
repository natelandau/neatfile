"""End a review with the same keys on every screen, and never by accident."""

from .list_filter import ListKey
from .screen_model import ScreenOutcome

PRESS_TO_APPLY_MESSAGE = "Press a to apply"
PRESS_TO_QUIT_MESSAGE = "Press q to quit"
NOTHING_TO_APPLY_MESSAGE = "There is nothing to apply"
QUIT_QUESTION = "Quit and drop the changes you made here? Press y to quit"
QUIT_HINT = "q quit"
ANSWER_KEYS = "y quit  esc go back"


class ClosingKeys:
    """Decide when a key pressed in a file list ends the review.

    Enter and Esc accept and leave the panel that is open. In the list there is none, so they only
    say which key applies and which one quits.

    Attributes:
        message (str | None): What to tell the person, until the next key.
        is_asking (bool): Whether the next key answers if the person wants to quit.
    """

    def __init__(self) -> None:
        """Start without a message."""
        self.message: str | None = None
        self.is_asking = False

    def press(self, key: ListKey, *, can_apply: bool, has_changes: bool) -> ScreenOutcome | None:
        """End the review for a key, or say why it goes on.

        Args:
            key (ListKey): What the key asks of the screen.
            can_apply (bool): Whether applying does something now.
            has_changes (bool): Whether quitting drops something that the person did.

        Returns:
            ScreenOutcome | None: How the screen closes, or None to stay open.
        """
        match key:
            case ListKey.APPLY if can_apply:
                return ScreenOutcome.APPLY
            case ListKey.APPLY | ListKey.ACCEPT:
                self.message = PRESS_TO_APPLY_MESSAGE if can_apply else NOTHING_TO_APPLY_MESSAGE
            case ListKey.BACK:
                self.message = PRESS_TO_QUIT_MESSAGE
            case ListKey.QUIT if not has_changes:
                return ScreenOutcome.CLOSE
            case ListKey.QUIT:
                self.message = QUIT_QUESTION
                self.is_asking = True
        return None

    def answer(self, key: str) -> ScreenOutcome | None:
        """Quit for `y`, or go back to the list for any other key.

        Args:
            key (str): A key name, or the typed character itself.

        Returns:
            ScreenOutcome | None: How the screen closes, or None to stay open.
        """
        self.message = None
        self.is_asking = False
        return ScreenOutcome.CLOSE if key == "y" else None
