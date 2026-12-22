"""Read the values of command line arguments."""

from __future__ import annotations

from typing import TYPE_CHECKING

from cappa.arg import FinalArg
from cappa.parser import backend

from neatfile.config import choice_names
from neatfile.constants import PrintLevel
from neatfile.usage_errors import (
    EMPTY_FILE_NAME_HELP,
    EMPTY_FILE_NAME_MESSAGE,
    UsageError,
    describe_missing_value,
    suggest,
)
from neatfile.views.messages import NO_FILES_CHANGED_MESSAGE

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from enum import Enum

    import cappa
    from cappa.command import FinalCommand
    from cappa.parser import ParseState

DEPTH_HELP = "Use a whole number of 1 or more. 1 looks only in the folder itself"
# An empty date format is how the command line turns off the configured one
_OPTIONS_THAT_MAY_BE_EMPTY = frozenset({"date_format"})


def parse_choice(enum_type: type[Enum], flag: str) -> Callable[[str], str]:
    """Build the parser for an option that accepts the names in an enum, in any letter case.

    Args:
        enum_type (type[Enum]): The enum that holds the choices.
        flag (str): The option, to name it in the error.

    Returns:
        Callable[[str], str]: A function that returns the enum name, and raises `UsageError` with
            the choices and the closest match when there is none.
    """

    def parse(value: str) -> str:
        if value.upper() in enum_type.__members__:
            return value.upper()
        choices = choice_names(enum_type)
        problem = f"{flag} cannot be {value}.{suggest(value, choices)}"
        raise UsageError(problem, f"Choices: {', '.join(choices)}")

    return parse


def parse_depth(value: str) -> int:
    """Read the number of folder levels.

    Args:
        value (str): What the user typed.

    Returns:
        int: The number.

    Raises:
        UsageError: If it is not a whole number of 1 or more.
    """
    try:
        depth = int(value)
    except ValueError:
        depth = 0
    if depth < 1:
        problem = f"--depth cannot be {value}."
        raise UsageError(problem, DEPTH_HELP)
    return depth


def parse_verbosity(count: int) -> PrintLevel:
    """Turn the number of `-v` flags into a level, where more flags than levels mean the highest.

    Args:
        count (int): How many times the user typed the flag.

    Returns:
        PrintLevel: The level.
    """
    return PrintLevel(min(count, max(level.value for level in PrintLevel)))


def _value_option_names(command: FinalCommand[object]) -> frozenset[str]:
    """Collect the spelling of every option that takes a value, on a command and its subcommands."""
    own_names = {
        name
        for arg in command.all_arguments
        if isinstance(arg, FinalArg) and _takes_value(arg)
        for name in arg.names()
    }
    subcommands = command.subcommand.available_options() if command.subcommand else []
    return frozenset(own_names).union(*(_value_option_names(option) for option in subcommands))


def _takes_value(arg: FinalArg[object]) -> bool:
    """Report whether an argument is an option that a value follows."""
    return arg.is_option and arg.num_args.n != 0


def _ends_with_option(word: str, *, value_options: frozenset[str]) -> bool:
    """Report whether a word is an option that takes a value, or short flags that end with one."""
    if word in value_options:
        return True
    letters = "" if word.startswith("--") else word[1:]
    # The first short option that takes a value reads the rest of the word as that value
    takes_value = [f"-{letter}" in value_options for letter in letters]
    return word.startswith("-") and takes_value.count(True) == 1 and takes_value[-1]


def _separate_empty_values(argv: Sequence[str], *, value_options: frozenset[str]) -> list[str]:
    """Write `--option=` as the option and an empty word, since cappa reads the next word otherwise."""
    separated: list[str] = []
    for position, word in enumerate(argv):
        if word == "--":
            return [*separated, *argv[position:]]
        if word.endswith("=") and _ends_with_option(word[:-1], value_options=value_options):
            separated.extend((word[:-1], ""))
        else:
            separated.append(word)
    return separated


def parse_command_line(
    command: FinalCommand[object],
    argv: list[str],
    output: cappa.output.Output,
    prog: str,
    provide_completions: bool = False,  # noqa: FBT001, FBT002
) -> tuple[ParseState, FinalCommand[object], dict[str, object]]:
    """Parse the arguments like cappa, and stop when a value is empty.

    An empty file name would otherwise stand for the current folder.

    Args:
        command (FinalCommand[object]): The root command.
        argv (list[str]): The arguments after the program name.
        output (Output): Where cappa prints.
        prog (str): The name of the program.
        provide_completions (bool): Whether to complete a word instead of running a command.

    Returns:
        tuple[ParseState, FinalCommand[object], dict[str, object]]: The parser state, the command
            to run, and the text of each argument.

    Raises:
        UsageError: If a file name or the value of an option is empty.
    """
    words = _separate_empty_values(argv, value_options=_value_option_names(command))
    state, parsed_command, values = backend(
        command, words, output=output, prog=prog, provide_completions=provide_completions
    )
    subcommand_values = next((v for v in values.values() if isinstance(v, dict)), {})
    all_values = {**values, **subcommand_values}
    for arg in parsed_command.all_arguments:
        if not isinstance(arg, FinalArg) or arg.field_name in _OPTIONS_THAT_MAY_BE_EMPTY:
            continue
        value = all_values.get(arg.field_name)
        if not any(
            isinstance(text, str) and not text.strip()
            for text in (value if isinstance(value, list) else [value])
        ):
            continue
        if arg.is_option:
            raise UsageError(*describe_missing_value(parsed_command, arg, prog=state.prog))
        raise UsageError(EMPTY_FILE_NAME_MESSAGE, EMPTY_FILE_NAME_HELP, NO_FILES_CHANGED_MESSAGE)
    return state, parsed_command, values
