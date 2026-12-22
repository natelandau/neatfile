"""Measure the work of a key press without a clock, so a busy machine cannot fail a test."""

import sys
from collections.abc import Callable
from types import FrameType

FEWER_FILES = 500
MORE_FILES = 1000
# Work that compares every file with every other one takes at least 750 calls for each added file
MAX_CALLS_PER_ADDED_FILE = 400


def count_calls(action: Callable[[], object]) -> int:
    """Count every function call an action makes, in Python and in built-in code.

    Args:
        action (Callable[[], object]): What to run.

    Returns:
        int: The number of calls, the same in each run of the same action.
    """
    count = 0

    def count_call(_frame: FrameType, event: str, _argument: object) -> None:
        nonlocal count
        if event in {"call", "c_call"}:
            count += 1

    profiler_before = sys.getprofile()
    sys.setprofile(count_call)
    try:
        action()
    finally:
        sys.setprofile(profiler_before)
    return count


def calls_per_added_file(calls_with: Callable[[int], int]) -> float:
    """Say how much work each further file adds, which stays the same when no work repeats per file.

    Args:
        calls_with (Callable[[int], int]): Returns the calls of a key press with a number of files.

    Returns:
        float: The calls that one more file adds.
    """
    return (calls_with(MORE_FILES) - calls_with(FEWER_FILES)) / (MORE_FILES - FEWER_FILES)
