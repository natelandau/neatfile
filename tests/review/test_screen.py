"""Tests for reading keys and drawing on a full screen."""

import os
import signal
import threading
import time
from contextlib import suppress
from typing import Never

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.panel import Panel
from rich.text import Text

from neatfile.review import ScreenOutcome, screen
from neatfile.review.screen import run_screen
from neatfile.utils.interrupts import stop_other_threads
from neatfile.views.terminal import ctrl_c_signals

DRAWN_NAME = "drawn-name"
LINK_TARGET = "file:///link-target"


class RecordingOutput(DummyOutput):
    """Record what a terminal would show and whether the alternate screen is open."""

    def __init__(self):
        self.size = Size(rows=20, columns=70)
        self.is_alternate = False
        self.was_alternate = False
        self.is_cursor_hidden = False
        self.written = ""

    def get_size(self):
        """Return the size of the terminal."""
        return self.size

    def enter_alternate_screen(self):
        """Record that the full screen opened."""
        self.is_alternate = self.was_alternate = True

    def quit_alternate_screen(self):
        """Record that the full screen closed."""
        self.is_alternate = False

    def hide_cursor(self):
        """Record that the cursor is hidden."""
        self.is_cursor_hidden = True

    def show_cursor(self):
        """Record that the cursor is back."""
        self.is_cursor_hidden = False

    def write(self, data):
        """Record drawn text."""
        self.written += data


CLOSING_KEYS = {
    "enter": ScreenOutcome.APPLY,
    "escape": ScreenOutcome.CLOSE,
    "interrupt": ScreenOutcome.INTERRUPT,
}


class RecordingModel:
    """Record keys and sizes, and close on Enter, Esc, or Ctrl-C."""

    def __init__(self, *, on_press=None, on_render=None, drawing=None, takes_text=True):
        self.keys = []
        self.takes_text = takes_text
        self.sizes = []
        self._on_press = on_press
        self._on_render = on_render
        self._drawing = drawing or Text(DRAWN_NAME, style=f"link {LINK_TARGET}")

    def press(self, key):
        """Record a key."""
        self.keys.append(key)
        if self._on_press:
            self._on_press()
        return CLOSING_KEYS.get(key)

    def render(self, *, width, height):
        """Record the size and draw a linked name, or the drawing the test gave."""
        self.sizes.append((width, height))
        if self._on_render:
            self._on_render(self.sizes)
        return self._drawing


def run_with_keys(model, typed, *, output=None):
    """Run a screen that reads the typed characters."""
    with create_pipe_input() as keyboard:
        keyboard.send_text(typed)
        return run_screen(model, input=keyboard, output=output or RecordingOutput())


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("j\r", ["j", "enter"]),
        ("\x1b[A\x1b[B\x1b[C\x1b[D\r", ["up", "down", "right", "left", "enter"]),
        ("\x1b[H\x1b[F\x1b[3~\x7f\r", ["home", "end", "delete", "backspace", "enter"]),
        ("\x1b", ["escape"]),
        (" \r", ["space", "enter"]),
        ("\x03", ["interrupt"]),
        ("報\r", ["報", "enter"]),
        ("\x1b[200~a \nb\x1b[201~\r", ["a", "space", "b", "enter"]),
        # Keys after the one that closes the screen
        ("\rj", ["enter"]),
        ("\x1b[200~ab\x1b[201~\x03\r", ["a", "b", "interrupt"]),
    ],
)
def test_keys_reach_the_model(typed, expected):
    """Verify typed, special, and pasted keys arrive by name, up to the one that closes."""
    model = RecordingModel()

    outcome = run_with_keys(model, typed)

    assert model.keys == expected
    assert outcome is CLOSING_KEYS[expected[-1]]


def test_pasted_text_reaches_only_a_text_field():
    """Verify text pasted into a list presses none of its keys."""
    model = RecordingModel(takes_text=False)

    run_with_keys(model, "\x1b[200~a q\x1b[201~j\r")

    assert model.keys == ["j", "enter"]


@pytest.mark.parametrize(
    "unknown",
    ["\x1bj", "\x1b[99~", "\x1b[57;200u", "\x1bOz", "\x1b\x1b[B", "\x1bOP", "\x01", "\x18", "\t"],
    ids=[
        "alt-letter",
        "number",
        "extended",
        "keypad",
        "alt-arrow",
        "f1",
        "ctrl-a",
        "ctrl-x",
        "tab",
    ],
)
def test_unknown_keys_are_ignored(unknown):
    """Verify a key the screen has no name for does nothing, even when it starts like Esc."""
    model = RecordingModel()

    run_with_keys(model, f"{unknown}\r")

    assert model.keys == ["enter"]


@pytest.mark.skipif(os.name == "nt", reason="Windows reads Ctrl-C as a key")
def test_ctrl_c_that_ends_a_long_step_keeps_the_screen_open():
    """Verify stopping a step that a key started does not also close the screen."""

    def _stop_the_step() -> None:
        if model.keys == ["j"]:
            with stop_other_threads(lambda: None), ctrl_c_signals(), suppress(KeyboardInterrupt):
                os.kill(os.getpid(), signal.SIGINT)
                time.sleep(1)
            # Later, because keys that wait together are all read before a signal is
            threading.Timer(0.2, keyboard.send_text, args=("k\r",)).start()

    model = RecordingModel(on_press=_stop_the_step)
    with create_pipe_input() as keyboard:
        keyboard.send_text("j")
        outcome = run_screen(model, input=keyboard, output=RecordingOutput())

    assert outcome is ScreenOutcome.APPLY
    assert model.keys == ["j", "k", "enter"]


def test_escape_before_interrupt_still_closes():
    """Verify Ctrl-C is never dropped as part of another key."""
    model = RecordingModel()

    assert run_with_keys(model, "\x1b\x03") is ScreenOutcome.CLOSE


@pytest.mark.skipif(not hasattr(signal, "SIGWINCH"), reason="the platform has no resize signal")
def test_resize_redraws_at_the_new_size():
    """Verify the screen draws again at the new size without a key."""
    output = RecordingOutput()

    with create_pipe_input() as keyboard:

        def resize_then_close(sizes) -> None:
            if len(sizes) == 1:
                output.size = Size(rows=30, columns=120)
                os.kill(os.getpid(), signal.SIGWINCH)
            elif sizes[-1] == (120, 30):
                keyboard.send_text("\r")

        model = RecordingModel(on_render=resize_then_close)
        run_screen(model, input=keyboard, output=output)

    assert model.sizes[0] == (70, 20)
    assert model.sizes[-1] == (120, 30)


def test_screen_draws_and_closes():
    """Verify a name is drawn without its link, and the terminal is restored afterward."""
    output = RecordingOutput()

    with create_pipe_input() as keyboard:
        model = RecordingModel(on_render=lambda _sizes: keyboard.send_text("\r"))
        run_screen(model, input=keyboard, output=output)

    assert DRAWN_NAME in output.written
    assert LINK_TARGET not in output.written
    assert output.was_alternate
    assert not output.is_alternate
    assert not output.is_cursor_hidden


@pytest.mark.parametrize(
    "emoji",
    ["🇺🇸", "👩\u200d👩\u200d👧", "👍🏽", "❤\ufe0f", "1\ufe0f\u20e3", "e\u0301", "報"],
    ids=["flag", "family", "skin-tone", "heart", "keycap", "accent", "wide"],
)
@pytest.mark.parametrize("count", [1, 12])
def test_right_border_shows_beside_any_name(emoji, count):
    """Verify a name that takes an unclear number of cells never pushes the border off the screen."""
    output = RecordingOutput()

    with create_pipe_input() as keyboard:
        model = RecordingModel(
            on_render=lambda _sizes: keyboard.send_text("\r"),
            drawing=Panel(Text(emoji * count, no_wrap=True), width=output.size.columns),
        )
        run_screen(model, input=keyboard, output=output)

    assert output.written.count("│") == 2


@pytest.mark.parametrize("failing_draw", [1, 2])
def test_error_while_drawing_is_raised_after_the_screen_closes(failing_draw):
    """Verify a drawing error reaches the caller with the terminal restored."""
    output = RecordingOutput()

    with create_pipe_input() as keyboard:

        def fail_or_ask_for_another(sizes) -> None:
            if len(sizes) == failing_draw:
                msg = "cannot draw"
                raise ValueError(msg)
            keyboard.send_text("j")

        model = RecordingModel(on_render=fail_or_ask_for_another)
        with pytest.raises(ValueError, match="cannot draw"):
            run_screen(model, input=keyboard, output=output)

    assert len(model.sizes) == failing_draw
    assert output.was_alternate
    assert not output.is_alternate
    assert not output.is_cursor_hidden


def test_error_while_handling_a_key_is_raised_after_the_screen_closes():
    """Verify an error from a key press reaches the caller with the terminal restored."""
    output = RecordingOutput()

    def fail() -> Never:
        msg = "cannot press"
        raise ValueError(msg)

    with pytest.raises(ValueError, match="cannot press"):
        run_with_keys(RecordingModel(on_press=fail), "j", output=output)

    assert output.was_alternate
    assert not output.is_alternate


def test_missing_keyboard_is_an_error(monkeypatch):
    """Verify the screen does not open when nobody can press a key to close it."""
    output = RecordingOutput()
    monkeypatch.setattr("sys.stdin", None)
    monkeypatch.setattr(screen, "open_keyboard", lambda: None)

    with pytest.raises(OSError, match="keyboard"):
        run_screen(RecordingModel(), output=output)

    assert not output.was_alternate
