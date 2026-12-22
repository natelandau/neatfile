"""Tests for the line that shows how far a slow step is."""

import io
import signal
import threading
from collections.abc import Callable

import cappa
import pytest
from cappa.base import invoke
from nclutils import pp
from rich.cells import cell_len
from rich.console import Console

from neatfile.cli import NeatFile, configure_output
from neatfile.commands import RENAMING_LABEL
from neatfile.features import cleaning, committing
from neatfile.features.planning import READING_LABEL
from neatfile.features.undoing import PUTTING_BACK_LABEL
from neatfile.views import progress
from neatfile.views.progress import ProgressLine, track

LABEL = "Reading names"
HIDE_CURSOR = "\x1b[?25l"
SHOW_CURSOR = "\x1b[?25h"
ERASE_LINE = "\x1b[2K"
# Long enough that a test that would need it to pass hangs instead of passing by luck
NEVER = 3600


class TerminalStream(io.TextIOWrapper):
    """A stream that says it is a terminal, and tells when a text was written to it."""

    def __init__(self, *, encoding: str = "utf-8", is_terminal: bool = True) -> None:
        self._bytes = io.BytesIO()
        super().__init__(self._bytes, encoding=encoding, write_through=True)
        self.is_terminal = is_terminal
        self._written = threading.Condition()

    def isatty(self) -> bool:
        return self.is_terminal

    def write(self, text: str) -> int:
        with self._written:
            count = super().write(text)
            self._written.notify_all()
        return count

    def wait_for(self, text: str, *, timeout: float = 10) -> bool:
        with self._written:
            return self._written.wait_for(lambda: text in self.text, timeout=timeout)

    @property
    def text(self) -> str:
        return self._bytes.getvalue().decode(self.encoding)


@pytest.fixture
def use_stderr(monkeypatch):
    """Return a function that makes neatfile print its messages to a new stream."""
    for variable in ("FORCE_COLOR", "TTY_COMPATIBLE", "TTY_INTERACTIVE"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    console = pp.err_console()

    def _use_stderr(
        *, width: int = 80, encoding: str = "utf-8", is_terminal: bool = True
    ) -> TerminalStream:
        stream = TerminalStream(encoding=encoding, is_terminal=is_terminal)
        pp.configure(err_console=Console(file=stream, width=width))
        return stream

    yield _use_stderr
    pp.configure(err_console=console)


def assert_line_is_gone(output: str, *, label: str = LABEL) -> None:
    """Check that the line was drawn and erased, and that the cursor is back."""
    after_last_drawing = output[output.rindex(label) :]
    assert ERASE_LINE in after_last_drawing
    assert output.rindex(SHOW_CURSOR) > output.rindex(HIDE_CURSOR)


def test_track_is_silent_for_fast_work(use_stderr):
    """Verify work that ends before the delay prints nothing."""
    stream = use_stderr()

    with track(["a", "b"], label=LABEL, delay=NEVER) as items:
        seen = list(items)

    assert seen == ["a", "b"]
    assert not stream.text


@pytest.mark.parametrize(
    ("stream_options", "track_options"),
    [({"is_terminal": False}, {}), ({}, {"is_hidden": True})],
    ids=["log-file", "hidden"],
)
def test_track_writes_nothing_where_the_line_does_not_belong(
    use_stderr, monkeypatch, stream_options, track_options
):
    """Verify a log gets no control characters, also when colors are forced."""
    monkeypatch.setenv("FORCE_COLOR", "1")
    stream = use_stderr(**stream_options)

    with track(["a"], label=LABEL, delay=0, **track_options) as items:
        for _ in items:
            assert not stream.wait_for(LABEL, timeout=0.05)

    assert not stream.text


def test_track_shows_the_count_while_one_item_takes_long(use_stderr):
    """Verify the line appears during a slow item, not only after it, and then goes away."""
    stream = use_stderr()

    with track(["a", "b"], label=LABEL, delay=0) as items:
        next(items)
        assert stream.wait_for(LABEL)

    assert "0 of 2" in stream.text
    assert_line_is_gone(stream.text)


@pytest.mark.parametrize("error", [ValueError, KeyboardInterrupt])
def test_track_clears_the_line_after_an_error(use_stderr, error):
    """Verify an error leaves the terminal as it was, before anyone handles the error."""
    stream = use_stderr()

    def work() -> None:
        with track(["a"], label=LABEL, delay=0) as items:
            for _ in items:
                assert stream.wait_for(LABEL)
                raise error

    with pytest.raises(error):
        work()

    assert_line_is_gone(stream.text)


def test_ctrl_c_while_the_line_goes_away_restores_the_cursor(use_stderr, monkeypatch):
    """Verify Ctrl-C at the worst moment still ends the run, after the terminal is restored."""
    stream = use_stderr()
    console = pp.err_console()
    real_line = console.line

    def interrupted_line(count: int = 1) -> None:
        signal.raise_signal(signal.SIGINT)
        real_line(count)

    monkeypatch.setattr(console, "line", interrupted_line)

    def work() -> None:
        with track(["a"], label=LABEL, delay=0) as items:
            for _ in items:
                assert stream.wait_for(LABEL)

    with pytest.raises(KeyboardInterrupt):
        work()

    assert_line_is_gone(stream.text)


def test_line_is_ascii_without_unicode(use_stderr):
    """Verify a terminal that cannot print Unicode gets a bar it can print."""
    stream = use_stderr(encoding="ascii")

    with track(["a"], label=LABEL, delay=0) as items:
        next(items)
        assert stream.wait_for(LABEL)

    assert "=" in stream.text or "-" in stream.text


@pytest.mark.parametrize("width", [20, 60, 80, 200])
@pytest.mark.parametrize("label", [LABEL, "Downloading the word-matching model, needed once"])
def test_line_fits_the_terminal(use_stderr, width, label):
    """Verify the line never wraps, because only one line is erased."""
    use_stderr(width=width)
    line = ProgressLine(label, total=2000, delay=NEVER)
    line.update(completed=1000)

    shown = line.render()

    assert cell_len(shown.plain) < width
    assert "1,000 of 2,000" in shown.plain


@pytest.mark.parametrize("verbosity", [[], ["-v"]], ids=["plain", "verbose"])
def test_slow_commands_show_each_step(create_file, use_stderr, monkeypatch, verbosity):
    """Verify reading, renaming, and undo each show their own line, and it is gone afterward."""
    monkeypatch.setattr(progress, "DELAY_SECONDS", 0)
    stream = use_stderr()
    file = create_file("foo bar.txt")
    shown: dict[str, bool] = {}

    def wait_for_line[**P, R](
        function: Callable[P, R], *, label: str, timeout: float = 10
    ) -> Callable[P, R]:
        def slow(*args: P.args, **kwargs: P.kwargs) -> R:
            shown[label] = stream.wait_for(label, timeout=timeout)
            return function(*args, **kwargs)

        return slow

    slow_clean_name = wait_for_line(
        cleaning.clean_name,
        label=READING_LABEL,
        # With -v this step prints lines of its own, which the progress line would mix with
        timeout=0.05 if verbosity else 10,
    )
    monkeypatch.setattr("neatfile.features.planning.clean_name", slow_clean_name)
    for module, label in [("applying", RENAMING_LABEL), ("undoing", PUTTING_BACK_LABEL)]:
        slow_move = wait_for_line(committing.move_file, label=label)
        monkeypatch.setattr(f"neatfile.features.{module}.move_file", slow_move)

    for argv in [["clean", str(file), "--yes", "--sep", "dash", *verbosity], ["undo", "--yes"]]:
        with pytest.raises(cappa.Exit):
            invoke(obj=NeatFile, argv=argv, deps=[configure_output])

    assert shown == {
        READING_LABEL: not verbosity,
        RENAMING_LABEL: True,
        PUTTING_BACK_LABEL: True,
    }
    assert_line_is_gone(stream.text, label=PUTTING_BACK_LABEL)
