"""Lay out the help text."""

import textwrap
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from cappa.arg import FinalArg
from cappa.command import FinalCommand
from cappa.help import ArgFormat, ArgFormats, ArgGroup, HelpFormattable
from cappa.output import Displayable
from rich.console import Console, ConsoleOptions, RenderResult
from rich.style import Style
from rich.text import Text

from neatfile.utils.paths import shorten_home
from neatfile.utils.text import display_text

from .text import linked

MAX_HELP_COLUMNS = 100
_NAME_CELLS = 26
_MIN_TEXT_CELLS = 20
_HEADING_STYLE = "bold"
_NAME_STYLE = "cyan"


@dataclass(frozen=True)
class ExampleResult:
    """Show what the example in a command's help does to one file."""

    before: str
    verb: str
    after: str


@dataclass(frozen=True)
class CommandHelp:
    """Hold what the help of one command says besides its options.

    Attributes:
        group (str): The heading the main help lists the command under.
        example (str): A command line a person can copy.
        arguments (str): What follows the command's name in the usage line.
        result (ExampleResult | None): What the example does to one file.
        note (str): A closing sentence, where `{settings_path}` stands for the user's config file.
        option_help (Mapping[str, str]): Text for options that mean something else for this
            command, by field name.
        options_without_effect (frozenset[str]): The field names of the options that the command
            accepts, because every command does, and does not use. Its help leaves them out.
    """

    group: str
    example: str
    arguments: str = "[options]"
    result: ExampleResult | None = None
    note: str = ""
    option_help: Mapping[str, str] = field(default_factory=dict)
    options_without_effect: frozenset[str] = frozenset()


def _wrap(text: str, *, width: int) -> list[str]:
    """Break text between words."""
    return textwrap.wrap(
        text,
        width=max(width, _MIN_TEXT_CELLS),
        break_long_words=False,
        break_on_hyphens=False,
    )


@dataclass(frozen=True)
class _Paragraph:
    """Lay out a sentence, with an optional label before it."""

    text: str
    label: str = ""
    style: str = ""
    indent: int = 0

    def lines(self, width: int) -> Iterator[Text]:
        """Yield the lines of the paragraph, continued under the start of its text."""
        indent = self.indent + len(self.label)
        for number, line in enumerate(_wrap(self.text, width=width - indent)):
            start = self.label if number == 0 else " " * len(self.label)
            yield Text.assemble(" " * self.indent, (start, _HEADING_STYLE), (line, self.style))


@dataclass(frozen=True)
class _Link:
    """Show a path or an address after a label, whole so that it can be copied."""

    label: str
    text: Text

    def lines(self, width: int) -> Iterator[Text]:  # noqa: ARG002
        """Yield the one line."""
        yield Text.assemble((self.label, _HEADING_STYLE), self.text)


@dataclass(frozen=True)
class _Section:
    """List names and what each one means under a heading."""

    heading: str
    rows: Sequence[tuple[str, str]]

    def lines(self, width: int) -> Iterator[Text]:
        """Yield the heading and the rows, with each explanation wrapped in its own column."""
        yield Text(self.heading, style=_HEADING_STYLE)
        for name, explanation in self.rows:
            column = max(_NAME_CELLS, len(name) + 2)
            first, *others = _wrap(explanation, width=width - column - 2)
            yield Text.assemble("  ", (name.ljust(column), _NAME_STYLE), first)
            yield from (Text(" " * (column + 2) + line) for line in others)


@dataclass(frozen=True)
class _HelpPage:
    """Print blocks with an empty line between them, no wider than is easy to read."""

    blocks: Sequence[Sequence[_Paragraph | _Link | _Section]]

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        """Yield every line, already broken to fit the console."""
        width = min(options.max_width, MAX_HELP_COLUMNS)
        for number, block in enumerate(self.blocks):
            if number:
                yield Text()
            for part in block:
                for line in part.lines(width):
                    line.no_wrap = True
                    line.overflow = "ignore"
                    yield line


def _option_name(arg: FinalArg[object]) -> str:
    """Write an option the way a person types it, with a name for its value."""
    takes_value = arg.num_args.n != 0
    return arg.names_str(", ") + (f" {arg.value_name}" if takes_value else "")


def _options_by_group(
    command: FinalCommand[object],
) -> Iterator[tuple[str, list[FinalArg[object]]]]:
    """Yield the name of each group of options and the options in it, in display order."""
    for group in ArgGroup.collect(command):
        options = [
            arg for fields in group.field_groups for arg in fields.args or () if arg.is_option
        ]
        if options:
            yield group.name, options


@dataclass
class NeatfileHelp(HelpFormattable):
    """Write the help for neatfile and for each command, in place of cappa's own.

    Attributes:
        summary (str): What neatfile does.
        guide_url (str): Where to read more.
        settings_path (Path): The user's config file.
        commands (Mapping[str, CommandHelp]): What each command's help says, by command name.
        option_help (Mapping[str, str]): Text that replaces an option's own in the help of every
            command, by field name.
        group_names (Mapping[str, str]): The heading that replaces a group's own in the help of
            every command.
        last_options (Sequence[str]): The field names of the options that end the last group of a
            command, in order.
    """

    summary: str
    guide_url: str
    settings_path: Path
    commands: Mapping[str, CommandHelp]
    option_help: Mapping[str, str]
    group_names: Mapping[str, str]
    last_options: Sequence[str]

    # Cappa uses these for shell completion, which neatfile turns off
    left_padding: tuple[int, int, int, int] = (0, 0, 0, 0)
    arg_format: ArgFormat | ArgFormats = "{help}"
    default_format: str = ""

    def long(self, command: FinalCommand[object], prog: str) -> list[Displayable]:
        """Build the full help.

        Args:
            command (FinalCommand[object]): The command to describe.
            prog (str): The words that start it, such as `neatfile clean`.

        Returns:
            list[Displayable]: The page to print.
        """
        if command.subcommand is not None:
            return [self._main_page(command, prog=prog)]
        return [self._command_page(command, prog=prog)]

    def short(self, command: FinalCommand[object], prog: str) -> Displayable:
        """Build the usage line.

        Args:
            command (FinalCommand[object]): The command to describe.
            prog (str): The words that start it, such as `neatfile clean`.

        Returns:
            Displayable: The line to print.
        """
        if command.subcommand is not None:
            return Text(f"{prog} COMMAND [options]")
        return Text(f"{prog} {self.commands[command.real_name()].arguments}")

    def _main_page(self, command: FinalCommand[object], *, prog: str) -> _HelpPage:
        """Describe neatfile: its commands in groups, then the options every command takes."""
        rows_by_group: dict[str, list[tuple[str, str]]] = {}
        if command.subcommand is not None:
            for option in command.subcommand.available_options():
                name = option.real_name()
                rows_by_group.setdefault(self.commands[name].group, []).append(
                    (name, option.help or "")
                )
        sections = [
            *rows_by_group.items(),
            *(
                (heading, [(_option_name(arg), arg.help or "") for arg in options])
                for heading, options in _options_by_group(command)
            ),
        ]
        return _HelpPage(
            [
                [_Paragraph(self.summary)],
                [_Paragraph(str(self.short(command, prog)), label="Usage  ")],
                *([_Section(heading, rows)] for heading, rows in sections),
                [
                    _Link("Settings  ", self._settings_link()),
                    _Link("Guide     ", Text(self.guide_url, style=Style(link=self.guide_url))),
                ],
            ]
        )

    def _command_page(self, command: FinalCommand[object], *, prog: str) -> _HelpPage:
        """Describe one command: an example with its result, then its options in groups."""
        command_help = self.commands[command.real_name()]
        option_help = {**self.option_help, **command_help.option_help}
        result = command_help.result
        blocks: list[Sequence[_Paragraph | _Link | _Section]] = [
            [_Paragraph(command.help or "")],
            [
                _Paragraph(str(self.short(command, prog)), label="Usage    "),
                _Paragraph(command_help.example, label="Example  "),
            ],
        ]
        if result is not None:
            outcome = f"{result.before}  {result.verb}  {result.after}"
            blocks.append([_Paragraph(outcome, style="dim", indent=2)])
        options_by_heading: dict[str, list[FinalArg[object]]] = {}
        for group_name, options in _options_by_group(command):
            heading = self.group_names.get(group_name, group_name)
            options_by_heading.setdefault(heading, []).extend(options)
        for heading, options in options_by_heading.items():
            rows = [
                (_option_name(arg), option_help.get(arg.field_name) or arg.help or "")
                for arg in sorted(options, key=self._display_order)
                if arg.field_name not in command_help.options_without_effect
            ]
            blocks.append([_Section(heading, rows)])
        if command_help.note:
            settings_path = display_text(shorten_home(str(self.settings_path)))
            blocks.append([_Paragraph(command_help.note.format(settings_path=settings_path))])
        return _HelpPage(blocks)

    def _display_order(self, arg: FinalArg[object]) -> int:
        """Place the options every command shares last, in the same order for each command."""
        if arg.field_name in self.last_options:
            return self.last_options.index(arg.field_name) + 1
        return 0

    def _settings_link(self) -> Text:
        """Build the path of the user's config file as a link."""
        return linked(shorten_home(str(self.settings_path)), self.settings_path)
