"""Show how far a slow step is, on one line that goes away when the step ends."""

import threading
from collections.abc import Callable, Generator, Iterator, Sequence
from contextlib import contextmanager
from types import TracebackType
from typing import Self

from nclutils import pp
from rich.live import Live
from rich.text import Text

from neatfile.utils.interrupts import delay_interrupts

from .text import bar, shorten_middle, symbols_for

DELAY_SECONDS = 0.5
_BAR_WIDTH = 24
_MIN_BAR_WIDTH = 8
_MIN_LABEL_WIDTH = 8
_COLUMN_GAP = "  "
# The terminal prints `^C` after the line, and a line that wraps would not be erased whole
_FREE_CELLS = 3


def _describe_count(completed: int, total: int) -> str:
    return f"{completed:,} of {total:,}"


class ProgressLine:
    """Draw one line on standard error while a step takes long, and erase it when the step ends.

    A timer draws the line, so it also appears while a single file takes long. Use it as a context
    manager: the line is gone when the block ends, also after an error or Ctrl-C. Print to a console
    other than `pp.err_console()` only after the block, because the line would mix with the text.
    """

    def __init__(
        self,
        label: str,
        *,
        total: int = 0,
        describe: Callable[[int, int], str] = _describe_count,
        delay: float | None = None,
        is_hidden: bool = False,
    ) -> None:
        """Prepare the line without drawing it.

        Args:
            label (str): What the step does.
            total (int): How much there is to do. 0 while it is not known.
            describe (Callable[[int, int], str]): Writes how much is done, from that and the total.
            delay (float | None): The seconds to wait before the line appears, or None for the usual
                half second.
            is_hidden (bool): Whether to never draw the line.
        """
        self._label = label
        self._completed = 0
        self._total = total
        self._describe = describe
        self._console = pp.err_console()
        # Rich also calls a log file a terminal when the environment forces colors
        self._can_draw = not is_hidden and self._console.is_terminal and self._console.file.isatty()
        self._live: Live | None = None
        self._has_ended = False
        self._lock = threading.Lock()
        self._timer = threading.Timer(
            interval=DELAY_SECONDS if delay is None else delay, function=self._start_drawing
        )
        self._timer.daemon = True

    def __enter__(self) -> Self:
        """Start waiting for the delay to pass."""
        if self._can_draw:
            self._timer.start()
        return self

    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Erase the line and show the cursor again."""
        if not self._can_draw:
            return
        with delay_interrupts():
            self._timer.cancel()
            with self._lock:
                self._has_ended = True
                if self._live is not None:
                    self._live.stop()

    def update(self, *, completed: int, total: int | None = None) -> None:
        """Change how much is done.

        Args:
            completed (int): How much is done.
            total (int | None): How much there is to do, or None to keep the last total.
        """
        self._completed = completed
        if total is not None:
            self._total = total

    def render(self) -> Text:
        """Build the line, narrow enough to stay on one row of the terminal.

        Returns:
            Text: The bar, the label, and the count. A narrow terminal loses the bar first.
        """
        symbols = symbols_for(self._console)
        room = max(self._console.width - _FREE_CELLS, 1)
        total = self._total
        completed = min(self._completed, total)
        count = f"{_COLUMN_GAP}{self._describe(completed, total)}" if total else ""

        label = self._label
        if len(label) + len(count) > room:
            label_width = room - len(count)
            label = (
                shorten_middle(label, label_width, ellipsis=symbols.ellipsis)
                if label_width >= _MIN_LABEL_WIDTH
                else ""
            )
        text = f"{label}{count}".strip()[:room]

        bar_width = min(_BAR_WIDTH, room - len(text) - len(_COLUMN_GAP))
        if bar_width < _MIN_BAR_WIDTH:
            return Text(text)
        filled = bar_width * completed // total if total else 0
        return Text.assemble(bar(filled, bar_width, symbols=symbols), f"{_COLUMN_GAP}{text}")

    def _start_drawing(self) -> None:
        """Draw the line now and keep it up to date, unless the step already ended."""
        with self._lock:
            if self._has_ended:
                return
            self._live = Live(
                console=self._console,
                get_renderable=self.render,
                refresh_per_second=10,
                transient=True,
                # Swapping the streams of the whole process could send script output to a terminal
                redirect_stdout=False,
                redirect_stderr=False,
            )
            self._live.start(refresh=True)


@contextmanager
def track[T](
    items: Sequence[T], *, label: str, delay: float | None = None, is_hidden: bool = False
) -> Generator[Iterator[T]]:
    """Show how many items are done while a caller works through them.

    This is a context manager, because an iterator alone does not learn that its loop stopped early.

    Args:
        items (Sequence[T]): What to work through.
        label (str): What the caller does with the items.
        delay (float | None): The seconds to wait before the line appears, or None for the usual
            half second.
        is_hidden (bool): Whether to never draw the line.

    Yields:
        Iterator[T]: The items. Asking for one means that those before it are done.
    """

    def count_items(line: ProgressLine) -> Iterator[T]:
        for completed, item in enumerate(items):
            line.update(completed=completed)
            yield item

    with ProgressLine(label, total=len(items), delay=delay, is_hidden=is_hidden) as line:
        yield count_items(line)
