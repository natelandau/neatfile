"""Describe what a full screen needs to run."""

from enum import StrEnum
from typing import Protocol

from rich.console import RenderableType


class ScreenOutcome(StrEnum):
    """Name how a person left the screen."""

    APPLY = "apply"
    CLOSE = "close"
    INTERRUPT = "interrupt"


class ScreenModel(Protocol):
    """Hold what a screen shows and decide what each key does, without touching a terminal."""

    @property
    def takes_text(self) -> bool:
        """Report whether typed characters go to a text field, rather than act as keys."""
        ...

    def press(self, key: str) -> ScreenOutcome | None:
        """Change the state for one key.

        Args:
            key (str): `up`, `down`, `left`, `right`, `enter`, `escape`, `interrupt`, `backspace`,
                `delete`, `home`, `end`, `space`, or the typed character itself.

        Returns:
            ScreenOutcome | None: How the screen closes, or None to stay open.
        """
        ...

    def render(self, *, width: int, height: int) -> RenderableType:
        """Draw the current state.

        Args:
            width (int): The columns of the screen.
            height (int): The rows of the screen.

        Returns:
            RenderableType: The whole screen, at most `width` by `height`.
        """
        ...
