"""Ask a person to approve changes before any file moves."""

import sys
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from typing import TYPE_CHECKING

import cappa
from nclutils import pp

from neatfile.views.messages import print_error
from neatfile.views.terminal import open_keyboard

if TYPE_CHECKING:
    from neatfile.review import ScreenModel

CLOSED_WITHOUT_CHANGES_MESSAGE = "Closed without changing anything"
KEYBOARD_LOST_MESSAGE = "Lost the keyboard while the changes were being reviewed"
KEYBOARD_LOST_HELP = "No files were changed. Run neatfile again in an open terminal"
APPLY_QUESTION = "Apply these changes? [y/N] "
CONFIRMATION_NO_INPUT_MESSAGE = "Cannot ask for confirmation because there is no terminal to answer in. Run neatfile in an interactive terminal, or add --yes to skip the question."


def _read_answer() -> str | None:
    """Read one line from the person at the keyboard, from standard input or else the keyboard device.

    Returns:
        str | None: The line, or None when the input ended.
    """
    if sys.stdin is not None and sys.stdin.isatty():
        line = sys.stdin.readline()
    else:
        keyboard = open_keyboard()
        if keyboard is None:
            line = sys.stdin.readline()
        else:
            with keyboard:
                line = keyboard.readline()
    return line or None


def ask_whether_to_apply() -> bool:
    """Ask once whether to apply the changes shown above, with no as the default.

    Returns:
        bool: True when the user answers yes.

    Raises:
        cappa.Exit: With code 1 when the input ends or the user presses Ctrl-C, before any file moves.
    """
    console = pp.console()
    while True:
        console.print(APPLY_QUESTION, end="", markup=False, highlight=False)
        try:
            answer = _read_answer()
        except KeyboardInterrupt:
            console.print()
            raise cappa.Exit(code=1) from None
        if answer is None:
            console.print()
            print_error(CONFIRMATION_NO_INPUT_MESSAGE)
            raise cappa.Exit(code=1)
        match answer.strip().casefold():
            case "y" | "yes":
                return True
            case "" | "n" | "no":
                return False


@contextmanager
def messages_on_stderr() -> Generator[None]:
    """Send everything `pp` prints to standard error, so a script reads only its own lines from standard output."""
    console = pp.console()
    pp.configure(console=pp.err_console())
    try:
        yield
    finally:
        pp.configure(console=console)


@contextmanager
def held_messages() -> Generator[None]:
    """Keep back everything `pp` prints, so nothing draws over a full screen, and print it at the end.

    The messages print also when the screen fails, before the message about that failure.
    """
    # Both can be the same console, which can be captured only once
    consoles = {id(console): console for console in (pp.console(), pp.err_console())}.values()
    with ExitStack() as captures:
        held = [(console, captures.enter_context(console.capture())) for console in consoles]
        try:
            yield
        finally:
            captures.close()
            for console, capture in held:
                console.file.write(capture.get())
                console.file.flush()


def approve_on_screen(model: "ScreenModel") -> None:
    """Let a person change and approve what the full screen shows, and return once they press Enter.

    Args:
        model (ScreenModel): What to show, and what each key does. It holds the person's choices.

    Raises:
        cappa.Exit: If the person closed the screen, with code 1 for Ctrl-C and 0 otherwise, or
            the keyboard went away. No file has moved.
    """
    # Loading prompt_toolkit would slow the start of every run without a screen
    from neatfile.review import ScreenOutcome  # noqa: PLC0415
    from neatfile.review.screen import run_screen  # noqa: PLC0415

    try:
        with held_messages():
            outcome = run_screen(model)
    except (EOFError, OSError) as error:
        cause = [str(error)] if str(error) else []
        print_error(KEYBOARD_LOST_MESSAGE, *cause, KEYBOARD_LOST_HELP)
        raise cappa.Exit(code=1) from None
    if outcome is ScreenOutcome.APPLY:
        return
    pp.info(CLOSED_WITHOUT_CHANGES_MESSAGE)
    raise cappa.Exit(code=1 if outcome is ScreenOutcome.INTERRUPT else 0)
