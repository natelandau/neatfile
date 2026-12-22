"""Word the errors for a command line that neatfile cannot use."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import cappa
from cappa.arg import FinalArg
from cappa.subcommand import FinalSubcommand

from neatfile.views.messages import DID_YOU_MEAN, closest_match

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from cappa.command import FinalCommand
    from cappa.parser import BadArgumentError

FORCE_REMOVED_MESSAGE = "--force is now --yes."
CONFIRM_REMOVED_MESSAGE = (
    "--confirm is no longer needed. neatfile always asks before changing files."
)
EMPTY_FILE_NAME_MESSAGE = "A file name is empty."
EMPTY_FILE_NAME_HELP = 'A shell variable without a value can cause this, such as "$file".'
NEEDS_VALUE_MESSAGE = "{option} needs a value."
# Every command has these, so a word that only shares some letters must not lead to them
_GENERAL_OPTIONS: tuple[str, ...] = ("--help", "--version")
_GENERAL_OPTION_CUTOFF = 0.75


class UsageError(cappa.Exit):
    """Stop the run because of a command line that neatfile cannot use."""

    def __init__(self, problem: str, *help_lines: str) -> None:
        """Hold what is wrong and what to do, for the output to print.

        Args:
            problem (str): What is wrong, in one sentence.
            *help_lines (str): What to do about it, one line each.
        """
        self.problem = problem
        self.help_lines = help_lines
        super().__init__(problem, code=2)


def suggest(value: str, choices: Iterable[str]) -> str:
    """Offer the closest choice to a misspelled value.

    Args:
        value (str): What the user typed.
        choices (Iterable[str]): The values that are allowed.

    Returns:
        str: The question to add to an error, or an empty string when no choice is close.
    """
    match = closest_match(value, choices)
    return "" if match is None else DID_YOU_MEAN.format(match=match)


def _suggest_option(word: str, options: Sequence[str]) -> str:
    """Offer the closest option to a misspelled one, comparing the names without their dashes."""
    name = word.lstrip("-")
    # A single letter is too short to say that a longer word means it
    by_name = {
        option.lstrip("-"): option
        for option in options
        if option not in _GENERAL_OPTIONS and (option.startswith("--") or len(name) == 1)
    }
    general: dict[str, str] = {
        option.lstrip("-"): option for option in options if option in _GENERAL_OPTIONS
    }
    if match := closest_match(name, by_name):
        return DID_YOU_MEAN.format(match=by_name[match])
    if match := closest_match(name, general, cutoff=_GENERAL_OPTION_CUTOFF):
        return DID_YOU_MEAN.format(match=general[match])
    return ""


def describe_parser_error(error: BadArgumentError, *, prog: str) -> tuple[str, ...]:
    """Say what is wrong with a command line that cappa could not read, and what to do.

    Args:
        error (BadArgumentError): What cappa found.
        prog (str): The program and command, such as `neatfile clean`.

    Returns:
        tuple[str, ...]: The problem, then one line for each thing to do.
    """
    if isinstance(error.arg, FinalSubcommand):
        problem = (
            f"There is no command named {error.value}.{suggest(error.value, error.arg.names())}"
            if error.value
            else "neatfile needs a command."
        )
        return (problem, "All commands: neatfile --help")
    if isinstance(error.arg, FinalArg):
        return describe_missing_value(error.command, error.arg, prog=prog)
    if (removed := _removed_flag_message(error.value)) is not None:
        return (removed,)

    options = [
        name
        for arg in error.command.all_arguments
        if isinstance(arg, FinalArg)
        for name in arg.names()
    ]
    all_options = f"All options: {prog} --help"
    words = [error.value] if isinstance(error.value, str) else error.value
    # Several words are more likely paths than one misspelled option
    suggestion = _suggest_option(words[0], options) if len(words) == 1 else ""
    if isinstance(error.value, str):
        return (f"There is no option named {error.value}.{suggestion}", all_options)
    if any(isinstance(arg, FinalArg) for arg in error.command.positional_arguments):
        return (
            f"All files must be next to each other, but an option comes before {words[0]}.",
            f"Usage: {error.command.help_formatter.short(error.command, prog)}",
        )
    return (
        f"{error.command.real_name()} takes only options, not {' '.join(word or repr(word) for word in words)}.{suggestion}",
        all_options,
    )


def describe_missing_value(
    command: FinalCommand[object], arg: FinalArg[object], *, prog: str
) -> tuple[str, ...]:
    """Say which value a command line lacks, and how to write it.

    Args:
        command (FinalCommand[object]): The command that needs the value.
        arg (FinalArg[object]): The option without a value, or the files argument.
        prog (str): The program and command, such as `neatfile clean`.

    Returns:
        tuple[str, ...]: The problem, then one line for each thing to do.
    """
    if not arg.is_option:
        return (
            f"{command.real_name()} needs at least one file or folder.",
            f"Usage: {command.help_formatter.short(command, prog)}",
        )
    return (
        NEEDS_VALUE_MESSAGE.format(option=arg.names_str(", ")),
        f"Write it as: {arg.names()[-1]} {arg.value_name}",
        f"All options: {prog} --help",
    )


def _removed_flag_message(unrecognized: str | Sequence[str]) -> str | None:
    """Return what to tell a user who typed a flag that no longer exists.

    Args:
        unrecognized (str | Sequence[str]): The arguments cappa did not recognize.

    Returns:
        str | None: The message, or None when none of them is a removed flag.
    """
    for value in [unrecognized] if isinstance(unrecognized, str) else unrecognized:
        flag = str(value).partition("=")[0]
        if flag == "--force":
            return FORCE_REMOVED_MESSAGE
        # Cappa reports a lone letter when a short flag follows another, as in `-nc`
        if flag in {"--confirm", "c"} or re.fullmatch(r"-[^-]*c[^-]*", flag):
            return CONFIRM_REMOVED_MESSAGE
    return None
