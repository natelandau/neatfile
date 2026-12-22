"""Decide what Ctrl-C does while a step must not be cut in half, or runs in other threads."""

import signal
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from types import FrameType


class InterruptFlag:
    """Remember that the user pressed Ctrl-C, so the run can stop between two files.

    A step that is safe to end anywhere runs inside `second_interrupt_raises`. The caller calls
    `start_report` after the last move.

    Attributes:
        raised (bool): Whether the user pressed Ctrl-C.
        ends_at_second (bool): Whether a second Ctrl-C raises instead of waiting too.
    """

    def __init__(self) -> None:
        self.raised = False
        self.ends_at_second = False

    def handle(self, _signal_number: int, _frame: FrameType | None) -> None:
        """Set the flag on the first Ctrl-C, and raise on a second one where that is safe.

        Elsewhere a second Ctrl-C only sets the flag again, so no file is left between two steps of
        its move, and a file that already moved is still recorded before the run stops.

        Args:
            _signal_number (int): The signal: SIGINT, or SIGTERM or SIGHUP while files move.
            _frame (FrameType | None): Where the signal arrived.

        Raises:
            KeyboardInterrupt: If the flag was already set and `ends_at_second` is True.
        """
        if self.raised and self.ends_at_second:
            raise KeyboardInterrupt
        self.raised = True

    def start_report(self) -> None:
        """Count Ctrl-C from the start again once all moves are recorded.

        One press then lets the run print what it did. A second one ends a report that hangs, such
        as one that waits for a reader.
        """
        self.raised = False
        self.ends_at_second = True


_current_flag: ContextVar[InterruptFlag | None] = ContextVar("current_flag", default=None)


@contextmanager
def second_interrupt_raises() -> Generator[None]:
    """Let a second Ctrl-C end a long step that is safe to end anywhere, such as a copy to a new file."""
    flag = _current_flag.get()
    if flag is None:
        yield
        return
    flag.ends_at_second = True
    try:
        yield
    finally:
        flag.ends_at_second = False


def stop_after_current_file(interruption: KeyboardInterrupt) -> None:
    """Keep an interruption for later, when the step it arrived in is already complete.

    Args:
        interruption (KeyboardInterrupt): What was raised.

    Raises:
        KeyboardInterrupt: If no `stop_between_files` block is open to act on it later.
    """
    flag = _current_flag.get()
    if flag is None:
        raise interruption
    flag.raised = True


# Closing the terminal window sends SIGHUP, and a system shutdown or `kill` sends SIGTERM
_STOP_SIGNALS: tuple[signal.Signals, ...] = tuple(
    getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGHUP") if hasattr(signal, name)
)


@contextmanager
def _interrupts_handled_by(
    handler: Callable[[int, FrameType | None], None],
    *,
    signals: tuple[signal.Signals, ...] = (signal.SIGINT,),
) -> Generator[None]:
    """Give Ctrl-C, and any other given signals, to a handler, and restore the previous ones afterward.

    The handler can be set only on the main thread, so elsewhere the default behavior stays.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    # A signal the caller chose to ignore, as `nohup` does for SIGHUP, stays ignored
    previous = {
        number: signal.signal(number, handler)
        for number in signals
        if signal.getsignal(number) is not signal.SIG_IGN
    }
    try:
        yield
    finally:
        for number, previous_handler in previous.items():
            signal.signal(number, previous_handler)


@contextmanager
def stop_between_files() -> Generator[InterruptFlag]:
    """Make Ctrl-C finish the current file instead of cutting a move in half.

    SIGTERM and SIGHUP count as Ctrl-C here, so closing the terminal also records every file that
    moved.

    Yields:
        InterruptFlag: The flag that is set once the user pressed Ctrl-C.
    """
    flag = InterruptFlag()
    token = _current_flag.set(flag)
    try:
        with _interrupts_handled_by(flag.handle, signals=_STOP_SIGNALS):
            yield flag
    finally:
        _current_flag.reset(token)


@contextmanager
def stop_other_threads(stop: Callable[[], None]) -> Generator[InterruptFlag]:
    """Let work in other threads see Ctrl-C, which Python raises only in the main thread.

    Args:
        stop (Callable[[], None]): Ends what the threads wait for.

    Yields:
        InterruptFlag: The flag that is set before `KeyboardInterrupt` is raised.
    """
    flag = InterruptFlag()

    def set_flag_and_raise(_signal_number: int, _frame: FrameType | None) -> None:
        flag.raised = True
        stop()
        raise KeyboardInterrupt

    with _interrupts_handled_by(set_flag_and_raise):
        yield flag


@contextmanager
def delay_interrupts() -> Generator[None]:
    """Hold back Ctrl-C until a short step is complete, then handle it as before the step."""
    flag = InterruptFlag()
    with _interrupts_handled_by(flag.handle):
        yield
    if flag.raised:
        signal.raise_signal(signal.SIGINT)
