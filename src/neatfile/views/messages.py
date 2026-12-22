"""Print errors that say what is wrong and what to do about it."""

import difflib
import json
import textwrap
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from nclutils import pp
from rich.cells import cell_len
from rich.text import Text

from neatfile import constants
from neatfile.utils.paths import shorten_home
from neatfile.utils.text import display_text

from .text import pad_cells, shorten_middle, symbols_for

if TYPE_CHECKING:
    from neatfile.config import ConfigError, InvalidSetting

DID_YOU_MEAN = " Did you mean {match}?"
FIX_FILE_HELP = "Fix the file there, then run the command again."
NO_FILES_CHANGED_MESSAGE = "No files were changed."
_MAX_VALUE_CELLS = 30
_MIN_INSTRUCTION_CELLS = 24
_COLUMN_GAP = "  "


def print_error(problem: str, *help_lines: str) -> None:
    """Print a problem and how to fix it to standard error, with paths under the home folder short.

    Args:
        problem (str): What is wrong, in one sentence.
        *help_lines (str): What to do about it, one line each.
    """
    symbol = symbols_for(pp.err_console()).failure
    _print_message(problem, help_lines, symbol=symbol, style="bold red")


def _print_message(problem: str, help_lines: Sequence[str], *, symbol: str, style: str) -> None:
    """Print a marked message and the lines under it to standard error."""
    console = pp.err_console()
    message = Text.assemble((symbol, style), " ", (display_text(shorten_home(problem)), "bold"))
    for line in help_lines:
        message.append(f"\n  {display_text(shorten_home(line))}")
    # A log keeps each path on one line, so it can be searched and copied
    console.print(message, soft_wrap=not console.is_terminal)


def closest_match(value: str, choices: Iterable[str], *, cutoff: float = 0.6) -> str | None:
    """Find the choice a misspelled value most likely means, ignoring letter case.

    Args:
        value (str): What the user typed.
        choices (Iterable[str]): The values that are allowed.
        cutoff (float): How similar a choice must be, from 0 to 1.

    Returns:
        str | None: The closest choice, or None when none is similar.
    """
    choices_by_key = {choice.casefold(): choice for choice in choices}
    matches = difflib.get_close_matches(value.casefold(), choices_by_key, n=1, cutoff=cutoff)
    return choices_by_key[matches[0]] if matches else None


def describe_invalid_value(invalid: "InvalidSetting") -> str:
    """Say what a setting holds, written as in a config file.

    Args:
        invalid (InvalidSetting): The setting.

    Returns:
        str: Such as `is "dash"`, `is missing`, or `is not a setting`. Safe to print.
    """
    if not invalid.is_known:
        return "is not a setting"
    if invalid.value is None:
        return "is missing"
    # TOML dates have no JSON form
    value = json.dumps(invalid.value, ensure_ascii=False, default=str)
    return f"is {shorten_middle(display_text(value), _MAX_VALUE_CELLS)}"


def _name_setting(setting: "InvalidSetting", *, main_file: str | None) -> str:
    """Name a setting, along with its source unless it is in the main file."""
    # The name of the variable holds the name of the setting
    if setting.is_environment_variable:
        return display_text(setting.source)
    if setting.source == main_file:
        return display_text(setting.key)
    return display_text(shorten_home(f"{setting.key} in {setting.source}"))


def _align_settings(
    settings: Sequence["InvalidSetting"], *, main_file: str | None, width: int
) -> list[str]:
    """Write one row for each setting: its name, what it holds, and what to use instead.

    Args:
        settings (Sequence[InvalidSetting]): The settings to list.
        main_file (str | None): The config file that rows need not name.
        width (int): The most terminal cells for a line.

    Returns:
        list[str]: The lines, with a long instruction continued under its first word.
    """
    names = [_name_setting(setting, main_file=main_file) for setting in settings]
    values = [describe_invalid_value(setting) for setting in settings]
    name_width = max(map(cell_len, names))
    value_width = max(map(cell_len, values))
    indent = name_width + value_width + 2 * len(_COLUMN_GAP)
    has_room = width - indent >= _MIN_INSTRUCTION_CELLS
    if not has_room:
        indent = 2 * len(_COLUMN_GAP)

    lines: list[str] = []
    for setting, name, value in zip(settings, names, values, strict=True):
        expected = display_text(setting.expected)
        first, *others = textwrap.wrap(
            f"use {expected}" if setting.is_known else DID_YOU_MEAN.format(match=expected).strip(),
            width=max(width - indent, _MIN_INSTRUCTION_CELLS),
            break_long_words=False,
            break_on_hyphens=False,
        )
        start = f"{pad_cells(name, name_width)}{_COLUMN_GAP}{pad_cells(value, value_width)}"
        if has_room:
            lines.append(f"{start}{_COLUMN_GAP}{first}")
        else:
            lines.extend((start.rstrip(), f"{' ' * indent}{first}"))
        lines.extend(f"{' ' * indent}{line}" for line in others)
    return lines


def _describe_settings(settings: Sequence["InvalidSetting"], *, needs: str) -> list[str]:
    """Build a heading with the number of settings, and the rows under it.

    Args:
        settings (Sequence[InvalidSetting]): The settings to list, at least one.
        needs (str): What the heading says about them, after the number of settings.

    Returns:
        list[str]: The heading, the rows, and the config file when only some settings are in it.
    """
    files = dict.fromkeys(
        setting.source for setting in settings if not setting.is_environment_variable
    )
    user_file = str(constants.USER_CONFIG_PATH)
    main_file = user_file if user_file in files else next(iter(files), None)
    all_in_main_file = all(setting.source == main_file for setting in settings)

    console = pp.err_console()
    # A log keeps each setting on one line, so it can be searched
    width = console.width - len(_COLUMN_GAP) if console.is_terminal else 10_000
    rows = _align_settings(settings, main_file=main_file, width=width)
    heading = f"{len(settings)} setting{'' if len(settings) == 1 else 's'} {needs}"
    if all_in_main_file:
        return [f"{heading} in {main_file}", *rows]
    if main_file is None:
        return [heading, *rows]
    return [heading, *rows, f"Settings file: {main_file}"]


def print_config_errors(error: "ConfigError", *, changes_files: bool) -> None:
    """Print every problem with the settings, with all bad settings under one heading.

    Args:
        error (ConfigError): The problems.
        changes_files (bool): Whether the command changes files, so a person wants to know that
            it changed none.
    """
    messages = [problem.splitlines() for problem in error.errors if isinstance(problem, str)]
    settings = [problem for problem in error.errors if not isinstance(problem, str)]
    if settings:
        needs = "needs fixing" if len(settings) == 1 else "need fixing"
        messages.append(_describe_settings(settings, needs=needs))
    if changes_files and (settings or error.has_unreadable_file):
        messages[-1].append(NO_FILES_CHANGED_MESSAGE)
    for problem, *help_lines in messages:
        print_error(problem, *help_lines)


def print_misspelled_settings(settings: Sequence["InvalidSetting"]) -> None:
    """Warn on standard error about settings that have no effect because of their names.

    Args:
        settings (Sequence[InvalidSetting]): The settings, each with the name it resembles.
    """
    if not settings:
        return
    needs = (
        "is misspelled and has no effect"
        if len(settings) == 1
        else "are misspelled and have no effect"
    )
    problem, *rows = _describe_settings(settings, needs=needs)
    symbol = symbols_for(pp.err_console()).attention
    _print_message(problem, rows, symbol=symbol, style="bold yellow")
