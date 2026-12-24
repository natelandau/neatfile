"""Read keys and draw a screen model on the whole terminal."""

import asyncio
import io
import selectors
import string
import sys
from collections import deque
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass

from prompt_toolkit.application import Application
from prompt_toolkit.formatted_text import ANSI
from prompt_toolkit.input import Input, create_input
from prompt_toolkit.key_binding import KeyBindings, KeyPress, KeyPressEvent
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import FormattedTextControl, Layout, Window
from prompt_toolkit.output import Output, create_output
from prompt_toolkit.utils import get_cwidth
from rich.cells import split_graphemes
from rich.console import Console, ConsoleOptions, RenderableType, RenderResult
from rich.segment import Segment

from neatfile.utils.text import display_text
from neatfile.views.terminal import open_keyboard

from .screen_model import ScreenModel, ScreenOutcome

# How long to wait for the rest of an arrow key before an escape character counts as Esc
_ESCAPE_DELAY_SECONDS = 0.05
# The pair of characters that makes a flag spells a country code
_FLAG_LETTERS = {0x1F1E6 + place: letter for place, letter in enumerate(string.ascii_uppercase)}
_UNCLEAR_WIDTH_REPLACEMENT = "\N{REPLACEMENT CHARACTER}"
_KEY_NAMES: dict[Keys, str] = {
    Keys.Up: "up",
    Keys.Down: "down",
    Keys.Left: "left",
    Keys.Right: "right",
    Keys.Enter: "enter",
    Keys.Escape: "escape",
    Keys.ControlC: "interrupt",
    Keys.SIGINT: "interrupt",
    Keys.Backspace: "backspace",
    Keys.Delete: "delete",
    Keys.Home: "home",
    Keys.End: "end",
    Keys.PageUp: "pageup",
    Keys.PageDown: "pagedown",
}


def _with_agreed_widths(text: str) -> str:
    """Replace the characters that Rich and prompt_toolkit measure differently.

    Rich measures a joined sequence as one character and prompt_toolkit adds up its parts, so a
    line that fits for Rich can lose its end, border included. The replacement takes the cells Rich
    counted: a flag becomes its two letters, and any other sequence keeps only its first part.

    Args:
        text (str): The text to draw.

    Returns:
        str: Text of the same width by both measures.
    """
    if text.isascii():
        return text
    parts: list[str] = []
    for start, end, width in split_graphemes(text)[0]:
        part = text[start:end]
        if get_cwidth(part) != width:
            shown = part[0].translate(_FLAG_LETTERS)
            if get_cwidth(shown) > width:
                shown = _UNCLEAR_WIDTH_REPLACEMENT[:width]
            part = shown + " " * (width - get_cwidth(shown))
        parts.append(part)
    return "".join(parts)


@dataclass(frozen=True)
class _PlainCells:
    """Draw something with only what prompt_toolkit shows as Rich measured it, and without links."""

    drawing: RenderableType

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        """Yield the drawing with links removed and every character's width agreed."""
        for segment in Segment.strip_links(console.render(self.drawing, options)):
            yield Segment(_with_agreed_widths(segment.text), segment.style, segment.control)


def _draw(model: ScreenModel, *, output: Output) -> ANSI:
    """Draw the model at the terminal's current size."""
    size = output.get_size()
    encoding = output.encoding()
    drawn = io.BytesIO()
    # Rich picks borders and symbols that the encoding of its file can hold
    file = io.TextIOWrapper(drawn, encoding=encoding, errors="replace", newline="")
    console = Console(
        file=file,
        width=size.columns,
        height=size.rows,
        force_terminal=True,
        color_system="standard",
        legacy_windows=False,
        highlight=False,
    )
    console.print(_PlainCells(model.render(width=size.columns, height=size.rows)))
    file.flush()
    return ANSI(drawn.getvalue().decode(encoding).removesuffix("\n"))


def _drop_unknown_key(waiting: deque[KeyPress]) -> bool:
    """Remove the rest of a key that starts with an escape character but is not Esc.

    Esc arrives alone. Alt with a letter, and keys prompt_toolkit has no name for, arrive as an
    escape character with more characters right behind it.

    Args:
        waiting (deque[KeyPress]): The key presses read together with the escape character.

    Returns:
        bool: Whether there was such a key.
    """
    if not waiting or waiting[0].key in {Keys.Escape, Keys.ControlC}:
        return False
    first = waiting.popleft().key
    if first == "[":
        # Parameters follow, then one character from "@" to "~" ends the sequence
        while waiting and not isinstance(waiting[0].key, Keys):
            if "@" <= waiting.popleft().key <= "~":
                break
    elif first == "O" and waiting and not isinstance(waiting[0].key, Keys):
        waiting.popleft()
    return True


class _KeySender:
    """Send each key a person presses to a model by name, and close the screen when it says so."""

    def __init__(self, model: ScreenModel):
        self._model = model

    def bindings(self) -> KeyBindings:
        """Return what prompt_toolkit calls for each key."""
        bindings = KeyBindings()
        for key in _KEY_NAMES:
            bindings.add(key, eager=key is Keys.Escape)(self._press_named)
        bindings.add(Keys.BracketedPaste)(self._press_pasted)
        bindings.add(Keys.Any)(self._press_typed)
        return bindings

    def _press(self, event: KeyPressEvent, *, name: str) -> None:
        # Pasted text can go on after the character that closed the screen
        if event.app.is_done:
            return
        outcome = self._model.press(name)
        if outcome is not None:
            event.app.exit(result=outcome)

    def _press_named(self, event: KeyPressEvent) -> None:
        key = Keys(event.key_sequence[0].key)
        if key is Keys.Escape and _drop_unknown_key(event.key_processor.input_queue):
            return
        self._press(event, name=_KEY_NAMES[key])

    def _press_typed(self, event: KeyPressEvent) -> None:
        # This also gets the keys that have a name in prompt_toolkit but not here
        if not isinstance(event.key_sequence[0].key, Keys):
            self._press_characters(event)

    def _press_pasted(self, event: KeyPressEvent) -> None:
        # In a list, a letter of the pasted text could apply every change
        if self._model.takes_text:
            self._press_characters(event)

    def _press_characters(self, event: KeyPressEvent) -> None:
        for character in event.data:
            # Line breaks and control characters cannot be part of a name
            if display_text(character) == character:
                self._press(event, name="space" if character == " " else character)


@contextmanager
def _keyboard_input() -> Generator[Input]:
    """Read keys from standard input, or from the keyboard device when that carries data."""
    if sys.stdin is not None and sys.stdin.isatty():
        yield create_input(sys.stdin)
        return
    keyboard = open_keyboard()
    if keyboard is None:
        msg = "Cannot open the review screen: found no keyboard, expected a terminal to read from"
        raise OSError(msg)
    with keyboard:
        yield create_input(keyboard)


def _new_event_loop() -> asyncio.AbstractEventLoop:
    """Return an event loop that can wait for the keyboard device."""
    if sys.platform == "win32":
        return asyncio.new_event_loop()
    # The default on macOS, kqueue, refuses /dev/tty
    return asyncio.SelectorEventLoop(selectors.SelectSelector())


def _run_application(model: ScreenModel, *, keyboard: Input, output: Output) -> ScreenOutcome:
    """Show the model until a key closes it."""

    def draw() -> ANSI:
        # prompt_toolkit draws once more while it closes, also after a drawing failed
        return ANSI("") if application.is_done else _draw(model, output=output)

    application: Application[ScreenOutcome] = Application(
        layout=Layout(Window(FormattedTextControl(draw), always_hide_cursor=True)),
        key_bindings=_KeySender(model).bindings(),
        full_screen=True,
        input=keyboard,
        output=output,
    )
    application.ttimeoutlen = _ESCAPE_DELAY_SECONDS

    def close_on_error(loop: asyncio.AbstractEventLoop, context: dict[str, object]) -> None:
        error = context.get("exception")
        if isinstance(error, Exception) and not application.is_done:
            application.exit(exception=error)
        else:
            loop.default_exception_handler(context)

    def set_error_handler() -> None:
        asyncio.get_running_loop().set_exception_handler(close_on_error)

    try:
        # prompt_toolkit's own error handler prints the error and waits for Enter
        return asyncio.run(
            application.run_async(pre_run=set_error_handler, set_exception_handler=False),
            loop_factory=_new_event_loop,
        )
    finally:
        # An error in the first drawing leaves the alternate screen open
        application.renderer.reset()


def run_screen(
    model: ScreenModel,
    *,
    input: Input | None = None,  # noqa: A002
    output: Output | None = None,
) -> ScreenOutcome:
    """Show a model on the whole terminal and send it every key until one closes the screen.

    The terminal goes back to how it was on every exit. An error from the model closes the screen,
    then reaches the caller. A disconnected keyboard raises `EOFError`.

    Args:
        model (ScreenModel): What to show, and what each key does.
        input (Input | None): Where keys come from. Defaults to the terminal's keyboard.
        output (Output | None): Where to draw. Defaults to standard output.

    Returns:
        ScreenOutcome: How the person left the screen.
    """
    screen_output = output or create_output()
    if input is not None:
        return _run_application(model, keyboard=input, output=screen_output)
    with _keyboard_input() as keyboard:
        return _run_application(model, keyboard=keyboard, output=screen_output)
