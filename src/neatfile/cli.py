"""The neatfile cli."""

from __future__ import annotations

import io
import shutil
import sys
from dataclasses import dataclass, fields, replace
from pathlib import Path  # noqa: TC003
from typing import TYPE_CHECKING, Annotated, get_type_hints

import cappa
from cappa import Dep
from cappa.base import command, invoke
from cappa.parser import BadArgumentError
from nclutils import pp
from rich.text import Text
from rich.traceback import install

from neatfile import constants
from neatfile.config import (
    ADD_DATE_FORMAT_HELP,
    UNREADABLE_DATE_MESSAGE,
    Config,
    ConfigError,
    RunOptions,
    Settings,
    choice_names,
    date_format_problem,
    describe_projects,
    join_with_or,
    load_settings,
)
from neatfile.constants import DateFallback, Mode, PrintLevel, Separator, TransformCase
from neatfile.option_values import (
    parse_choice,
    parse_command_line,
    parse_depth,
    parse_verbosity,
)
from neatfile.projects import UnusableProjectError, open_project
from neatfile.usage_errors import UsageError, describe_parser_error
from neatfile.utils.paths import shell_command, shorten_home
from neatfile.utils.text import display_text
from neatfile.views.help import CommandHelp, ExampleResult, NeatfileHelp
from neatfile.views.messages import (
    print_config_errors,
    print_error,
    print_misspelled_settings,
)
from neatfile.views.project_tree import print_project_tree
from neatfile.views.settings import print_settings
from neatfile.views.text import symbols_for

if TYPE_CHECKING:
    from neatfile.features import ProjectCatalog
    from neatfile.models import Project

STOPPED_MESSAGE = "Stopped"
NO_PROJECT_MESSAGE = "{command} needs a project to file into."
TREE_NO_PROJECT_MESSAGE = "tree needs a project to show."
SETTINGS_FILE_EXISTS_MESSAGE = "Your settings file already exists: {path}"
WOULD_CREATE_SETTINGS_FILE_MESSAGE = "Would create a settings file: {path}"
CREATED_SETTINGS_FILE_MESSAGE = "Created {path}"
DATE_EXAMPLE = "2025-03-31"
_MAX_PATHS_IN_EXAMPLE = 3

_NAMES = cappa.Group(order=0, name="Names")
_DATES = cappa.Group(order=1, name="Dates")
_FILES = cappa.Group(order=2, name="Files")
_RUNNING = cappa.Group(order=3, name="Running")
_EVERY_COMMAND = cappa.Group(order=3, name="Options for every command")

HELP_OPTION: cappa.Arg[bool] = cappa.Arg(
    short="-h", long="--help", help="Show help, also after any command", group=_EVERY_COMMAND
)

_PRINT_LEVEL_VERBOSITY: dict[PrintLevel, int] = {PrintLevel.DEBUG: 1, PrintLevel.TRACE: 2}


def configure_output(neatfile: NeatFile) -> None:
    """Prepare standard output and set the verbosity from the `-v` flags before any command prints.

    Args:
        neatfile (NeatFile): The parsed CLI arguments.
    """
    _accept_unprintable_characters()
    pp.configure(verbosity=_PRINT_LEVEL_VERBOSITY.get(neatfile.verbosity, 0))


def _accept_unprintable_characters() -> None:
    """Escape what standard output cannot encode, so it never stops a report once files have moved."""
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="backslashreplace")


def build_settings(neatfile: NeatFile) -> Settings:
    """Load the settings for this run, with the CLI flags that map to settings applied last.

    Args:
        neatfile (NeatFile): The parsed CLI arguments.

    Returns:
        Settings: The validated settings and where each came from.

    Raises:
        cappa.Exit: If any setting is invalid or the selected project is not found.
    """
    command = neatfile.command
    cli_overrides = command.cli_overrides() if isinstance(command, _FileArguments) else {}

    try:
        settings = load_settings(
            project_name=neatfile.project_name or None, cli_overrides=cli_overrides
        )
    except ConfigError as e:
        print_config_errors(e, changes_files=isinstance(command, _FileArguments))
        raise cappa.Exit(code=1) from e
    print_misspelled_settings(settings.misspelled)
    return settings


def build_run_options(neatfile: NeatFile) -> RunOptions:
    """Collect the CLI-only values for this run that are not settings.

    Args:
        neatfile (NeatFile): The parsed CLI arguments.

    Returns:
        RunOptions: The values from the command line, with defaults for flags the command lacks.
    """
    command = neatfile.command
    options = RunOptions(dry_run=neatfile.dryrun)
    return command.run_options(options) if isinstance(command, _FileArguments) else options


def _example_with_project(mode_name: str, *, project_name: str, options: RunOptions) -> str:
    """Repeat the command a person ran, with a project added."""
    words = [
        "neatfile",
        mode_name,
        *(["-n"] if options.dry_run else []),
        "-p",
        project_name,
        *options.planning_flags,
    ]
    if len(options.files) > _MAX_PATHS_IN_EXAMPLE:
        return f"{shell_command(words)} FILES..."
    return shell_command(words, paths=options.files)


def _require_project(
    settings: Settings, *, command_name: str, options: RunOptions, message: str | None = None
) -> Project:
    """Build the selected project, or stop the run when no project is selected or its folder is missing.

    Args:
        settings (Settings): The settings for this run.
        command_name (str): The command, to show how to run it with a project.
        options (RunOptions): The CLI-only values for this run.
        message (str | None): The error to show when no project is selected. Defaults to saying
            that the command needs a project to file into.

    Returns:
        Project: The selected project. Its folders are scanned on first use.

    Raises:
        cappa.Exit: If no project is selected, or its path is not an existing folder.
    """
    if settings.config.project is None:
        project_names = sorted(settings.project_files, key=str.casefold)
        example = [
            _example_with_project(command_name, project_name=name, options=options)
            for name in project_names[:1]
        ]
        print_error(
            message or NO_PROJECT_MESSAGE.format(command=command_name),
            *(f"Try: {line}" for line in example),
            *describe_projects(project_names),
        )
        raise cappa.Exit(code=1)

    try:
        return open_project(settings)
    except UnusableProjectError as error:
        print_error(error.problem, *error.help_lines)
        raise cappa.Exit(code=1) from None


def _require_usable_date(config: Config, options: RunOptions) -> None:
    """Stop a run that renames files when its date options cannot work.

    Args:
        config (Config): The settings for this run.
        options (RunOptions): The CLI-only values for this run.

    Raises:
        UsageError: If `--date` is given and cannot be read.
        cappa.Exit: If `--date` or `--date-only` is given and `date_format` is empty.
    """
    _require_readable_date(config=config, options=options)
    _require_date_format(config=config, options=options)


def _require_date_format(config: Config, options: RunOptions) -> None:
    """Stop the run when `--date` or `--date-only` is given but no date format is set.

    Without a format, no date goes into the name, so the option would do nothing.

    Args:
        config (Config): The settings for this run.
        options (RunOptions): The CLI-only values for this run.

    Raises:
        cappa.Exit: If one of the options is given and `date_format` is empty.
    """
    problem = date_format_problem(config=config, options=options)
    if problem is not None:
        print_error(
            problem,
            ADD_DATE_FORMAT_HELP,
            f"To use it every time, set date_format in {constants.USER_CONFIG_PATH}",
        )
        raise cappa.Exit(code=1)


def _require_readable_date(config: Config, options: RunOptions) -> None:
    """Stop the run when the `--date` value holds no date.

    Args:
        config (Config): The settings for this run, which decide how a numeric date is read.
        options (RunOptions): The CLI-only values for this run.

    Raises:
        UsageError: If `--date` is given and cannot be read.
    """
    if options.date is None:
        return
    # Date parsing is slow to load, and only a run with --date needs it here
    from neatfile.features.cleaning import parse_date_option  # noqa: PLC0415

    if parse_date_option(options.date, config=config) is None:
        problem = UNREADABLE_DATE_MESSAGE.format(date=options.date)
        help_line = f"Write a full date, such as {DATE_EXAMPLE}, 'March 31 2025', or yesterday"
        raise UsageError(problem, help_line)


@command(name="neatfile")
class NeatFile:
    """A CLI tool that automatically normalizes and organizes your files based on customizable rules."""

    command: cappa.Subcommands[
        CleanCommand
        | SortCommand
        | ProcessCommand
        | UndoCommand
        | HistoryCommand
        | TreeCommand
        | ConfigCommand
    ]

    project_name: Annotated[
        str,
        cappa.Arg(
            long="project",
            short="p",
            value_name="NAME",
            help="Use a project from your settings",
            group=_EVERY_COMMAND,
            propagate=True,
        ),
    ] = ""
    dryrun: Annotated[
        bool,
        cappa.Arg(
            long="dry-run",
            short="-n",
            help="Show what would happen and change nothing",
            group=_EVERY_COMMAND,
            propagate=True,
        ),
    ] = False
    verbosity: Annotated[
        PrintLevel,
        cappa.Arg(
            short=True,
            count=True,
            help="Explain each change. -vv adds internal steps",
            choices=[],
            parse=parse_verbosity,
            num_args=0,
            group=_EVERY_COMMAND,
            propagate=True,
        ),
    ] = PrintLevel.INFO


_USER_TERMS_ARG = cappa.Arg(
    long="term",
    short="t",
    value_name="WORD",
    help="Match files to folders by this word. Repeat it for more words",
    group=_FILES,
)


# Flags that choose which files a run reads or whether it asks, not what it plans for each file
_NOT_PLANNING_FIELDS = frozenset({"files", "file_search_depth", "yes"})


def _long_flag(field_name: str, *, hint: object) -> str:
    """Return the first long flag of an argument, as cappa reads it from its annotation."""
    arg = next(
        (item for item in getattr(hint, "__metadata__", ()) if isinstance(item, cappa.Arg)), None
    )
    long = arg.long if arg is not None else False
    if isinstance(long, str):
        return f"--{long.removeprefix('--')}"
    if isinstance(long, list) and long:
        return f"--{long[0].removeprefix('--')}"
    # cappa names an option without a long flag after its field
    return f"--{field_name.replace('_', '-')}"


@dataclass
class _FileArguments:
    """Hold the arguments shared by every command that changes files."""

    files: Annotated[list[Path], cappa.Arg(required=True, group=_FILES)]

    file_search_depth: Annotated[
        int | None,
        cappa.Arg(
            long="depth",
            value_name="N",
            help=(f"How many folder levels to look in. Default {RunOptions.file_search_depth}"),
            group=_FILES,
            parse=parse_depth,
        ),
    ] = None
    overwrite: Annotated[
        bool,
        cappa.Arg(help="Replace existing files without keeping a backup", group=_FILES),
    ] = False
    yes: Annotated[
        bool,
        cappa.Arg(
            long="yes",
            short="y",
            help="Skip the review and apply every clear change",
            group=_RUNNING,
        ),
    ] = False

    def setting_flags(self) -> dict[str, object]:
        """Return the flags that override settings, by setting name, None for a flag not given.

        Returns:
            dict[str, object]: The raw flag values.
        """
        return {"overwrite_existing": self.overwrite or None}

    def cli_overrides(self) -> dict[str, object]:
        """Return the settings given on the command line, to load settings with these applied last.

        Returns:
            dict[str, object]: The raw values by setting name.
        """
        return {key: value for key, value in self.setting_flags().items() if value is not None}

    def planning_flags(self) -> list[str]:
        """Write the given flags that change what the run plans, to repeat them in a command.

        Returns:
            list[str]: `--flag` for a flag that is on, and `--flag=VALUE` for each value, which
                keeps a value that starts with a dash from reading as a flag.
        """
        hints = get_type_hints(type(self), include_extras=True)
        words: list[str] = []
        for field in fields(self):
            value = getattr(self, field.name)
            if field.name in _NOT_PLANNING_FIELDS or value is None or value is False:
                continue
            flag = _long_flag(field.name, hint=hints[field.name])
            if value is True:
                words.append(flag)
            elif isinstance(value, tuple | list):
                words.extend(f"{flag}={item}" for item in value)
            else:
                words.append(f"{flag}={value}")
        return words

    def run_options(self, options: RunOptions) -> RunOptions:
        """Add the values of the flags that are not settings to the options of a run.

        Args:
            options (RunOptions): The options from the arguments every command shares.

        Returns:
            RunOptions: The options with this command's flags applied.
        """
        return replace(
            options,
            files=tuple(self.files),
            yes=self.yes,
            planning_flags=tuple(self.planning_flags()),
            file_search_depth=options.file_search_depth
            if self.file_search_depth is None
            else self.file_search_depth,
        )


@dataclass
class _CleanArguments(_FileArguments):
    """Hold the arguments shared by the commands that rename files."""

    transform_case: Annotated[
        str | None,
        cappa.Arg(
            long="case",
            value_name="CASE",
            help=", ".join(choice_names(TransformCase)),
            group=_NAMES,
            parse=parse_choice(TransformCase, flag="--case"),
        ),
    ] = None
    separator: Annotated[
        str | None,
        cappa.Arg(
            long=["sep", "separator"],
            value_name="SEP",
            help=", ".join(choice_names(Separator)),
            group=_NAMES,
            parse=parse_choice(Separator, flag="--sep"),
        ),
    ] = None
    date: Annotated[
        str | None,
        cappa.Arg(
            long="date",
            short="d",
            value_name="DATE",
            help="Use this date instead of the one in the name",
            group=_DATES,
        ),
    ] = None
    date_format: Annotated[
        str | None,
        cappa.Arg(
            long="date-format",
            short="f",
            value_name="FORMAT",
            help="Write dates this way, such as %Y-%m-%d",
            group=_DATES,
        ),
    ] = None
    date_only: Annotated[
        bool,
        cappa.Arg(help="Add the date and leave the rest of the name alone", group=_DATES),
    ] = False
    date_fallback: Annotated[
        str | None,
        cappa.Arg(
            long="date-fallback",
            value_name="WHICH",
            help=f"{join_with_or(choice_names(DateFallback))}, when no other date is found",
            group=_DATES,
            parse=parse_choice(DateFallback, flag="--date-fallback"),
        ),
    ] = None

    def setting_flags(self) -> dict[str, object]:
        """Return the flags that override settings, by setting name, None for a flag not given.

        Returns:
            dict[str, object]: The raw flag values.
        """
        return {
            **super().setting_flags(),
            "date_fallback": self.date_fallback,
            "date_format": self.date_format,
            "separator": self.separator,
            "transform_case": self.transform_case,
        }

    def run_options(self, options: RunOptions) -> RunOptions:
        """Add the values of the flags that are not settings to the options of a run.

        Args:
            options (RunOptions): The options from the arguments every command shares.

        Returns:
            RunOptions: The options with this command's flags applied.
        """
        return replace(super().run_options(options), date=self.date, date_only=self.date_only)


@command(name="clean", help="Clean up filenames")
# A subclass of a dataclass needs its own decorator, or cappa skips the fields it adds
@dataclass
class CleanCommand(_CleanArguments):
    """Clean and normalize filenames."""

    def __call__(
        self,
        settings: Annotated[Settings, Dep(build_settings)],
        options: Annotated[RunOptions, Dep(build_run_options)],
    ) -> None:
        """Clean the names of the given files and apply the changes."""
        _require_usable_date(config=settings.config, options=options)
        # Only a command that changes files pays for loading what changes them
        from neatfile.commands import execute_command  # noqa: PLC0415

        execute_command(
            mode=Mode.CLEAN,
            settings=settings,
            options=options,
            project=None,
            catalog=_open_catalog(self, mode=Mode.CLEAN, settings=settings, options=options),
        )


@command(name="config", help="Show or create your settings")
class ConfigCommand:
    """View and create a user configuration file."""

    create: Annotated[
        bool,
        cappa.Arg(help="Make a settings file with every default", group=_FILES),
    ] = False

    def __call__(
        self,
        neatfile: NeatFile,
        options: Annotated[RunOptions, Dep(build_run_options)],
    ) -> None:
        """Show the settings in use and where each comes from, or make the settings file with `--create`."""
        if self.create:
            self._create_settings_file(dry_run=options.dry_run)
            return
        print_settings(build_settings(neatfile), console=pp.console())

    @staticmethod
    def _create_settings_file(*, dry_run: bool) -> None:
        """Copy the package defaults to the user's settings file, which is never replaced.

        Args:
            dry_run (bool): Say what would be created and create nothing.

        Raises:
            cappa.Exit: With code 1 when the file already exists.
        """
        user_config = constants.USER_CONFIG_PATH
        shown = display_text(shorten_home(str(user_config)))
        if user_config.exists():
            pp.info(SETTINGS_FILE_EXISTS_MESSAGE.format(path=shown))
            raise cappa.Exit(code=1)
        if dry_run:
            pp.dryrun(WOULD_CREATE_SETTINGS_FILE_MESSAGE.format(path=shown))
            return
        user_config.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(constants.DEFAULT_CONFIG_PATH, user_config)
        success = symbols_for(pp.console()).success
        pp.console().print(
            Text.assemble(
                (success, "green"), " ", CREATED_SETTINGS_FILE_MESSAGE.format(path=shown)
            ),
            soft_wrap=True,
            highlight=False,
        )


def _open_catalog(
    arguments: _FileArguments, *, mode: Mode, settings: Settings, options: RunOptions
) -> ProjectCatalog:
    """Offer every configured project, each loaded with the flags of this run when it is chosen."""
    from neatfile.features import ProjectCatalog  # noqa: PLC0415

    def load_run_settings(name: str | None) -> Settings:
        project_settings = load_settings(project_name=name, cli_overrides=arguments.cli_overrides())
        # The run already warned about the settings outside of the projects
        print_misspelled_settings(
            [one for one in project_settings.misspelled if one not in settings.misspelled]
        )
        return project_settings

    return ProjectCatalog(
        settings=settings, load_settings=load_run_settings, options=options, mode=mode
    )


def _sort_files(
    arguments: _FileArguments, *, mode: Mode, settings: Settings, options: RunOptions
) -> None:
    """Sort files into the selected project, or let a person choose one for each file.

    Args:
        arguments (_FileArguments): The parsed arguments of the command.
        mode (Mode): Which steps to run on each file.
        settings (Settings): The settings for this run.
        options (RunOptions): The CLI-only values for this run.

    Raises:
        cappa.Exit: Always, once the run ends or cannot start.
    """
    # Only a command that changes files pays for loading what changes them
    from neatfile.commands import can_choose_projects, execute_command  # noqa: PLC0415

    project: Project | None = None
    if mode.cleans:
        _require_readable_date(config=settings.config, options=options)
    # The date format can come from a project, so it is checked when one is chosen on the screen
    if settings.config.project is not None or not can_choose_projects(
        settings=settings, options=options
    ):
        if mode.cleans:
            _require_date_format(config=settings.config, options=options)
        project = _require_project(settings, command_name=mode.value, options=options)
    execute_command(
        mode=mode,
        settings=settings,
        options=options,
        project=project,
        catalog=_open_catalog(arguments, mode=mode, settings=settings, options=options),
    )


@command(name="process", help="Clean up names, then file them")
# A subclass of a dataclass needs its own decorator, or cappa skips the fields it adds
@dataclass
class ProcessCommand(_CleanArguments):
    """Clean and sort files."""

    user_terms: Annotated[tuple[str, ...], _USER_TERMS_ARG] = ()

    def setting_flags(self) -> dict[str, object]:
        """Return the flags that override settings, by setting name, None for a flag not given.

        Returns:
            dict[str, object]: The raw flag values.
        """
        return {**super().setting_flags(), "user_terms": self.user_terms or None}

    def __call__(
        self,
        settings: Annotated[Settings, Dep(build_settings)],
        options: Annotated[RunOptions, Dep(build_run_options)],
    ) -> None:
        """Clean the names of the given files, sort them into the selected project or the ones chosen on the screen, and apply the changes."""
        _sort_files(self, mode=Mode.PROCESS, settings=settings, options=options)


@command(name="sort", help="File into a project's folders, names unchanged")
# A subclass of a dataclass needs its own decorator, or cappa skips the fields it adds
@dataclass
class SortCommand(_FileArguments):
    """Sort files into a project folder."""

    user_terms: Annotated[tuple[str, ...], _USER_TERMS_ARG] = ()

    def setting_flags(self) -> dict[str, object]:
        """Return the flags that override settings, by setting name, None for a flag not given.

        Returns:
            dict[str, object]: The raw flag values.
        """
        return {**super().setting_flags(), "user_terms": self.user_terms or None}

    def __call__(
        self,
        settings: Annotated[Settings, Dep(build_settings)],
        options: Annotated[RunOptions, Dep(build_run_options)],
    ) -> None:
        """Sort the given files into the selected project or the ones chosen on the screen, and apply the changes."""
        _sort_files(self, mode=Mode.SORT, settings=settings, options=options)


@command(name="tree", help="Show a project's folders")
class TreeCommand:
    """Print a tree representation of the project folder."""

    def __call__(
        self,
        settings: Annotated[Settings, Dep(build_settings)],
        options: Annotated[RunOptions, Dep(build_run_options)],
    ) -> None:
        """Print the selected project's folder tree."""
        project = _require_project(
            settings, command_name="tree", options=options, message=TREE_NO_PROJECT_MESSAGE
        )
        print_project_tree(project, console=pp.console())


@command(name="undo", help="Put the last run back")
class UndoCommand:
    """Revert the last run of clean, sort, or process."""

    yes: Annotated[
        bool,
        cappa.Arg(
            long="yes",
            short="y",
            help="Skip the review and put back every file it can",
            group=_RUNNING,
        ),
    ] = False

    def __call__(self, options: Annotated[RunOptions, Dep(build_run_options)]) -> None:
        """Move the files of the newest run in the undo journal back to their original paths."""
        from neatfile.undo_commands import execute_undo  # noqa: PLC0415

        execute_undo(dry_run=options.dry_run, yes=self.yes)


@command(name="history", help="List past runs")
class HistoryCommand:
    """List the runs that undo can still revert."""

    def __call__(self, settings: Annotated[Settings, Dep(build_settings)]) -> None:
        """Print each run in the undo journal, newest first."""
        from neatfile.undo_commands import execute_history  # noqa: PLC0415

        execute_history(keeps_journal=settings.config.undo_history_runs > 0)


_CHANGE_FILES = "Change files"
_LOOK_THINGS_UP = "Look things up"
_SETTINGS_NOTE = "Options you do not pass come from {settings_path}"

COMMAND_HELP: dict[str, CommandHelp] = {
    "clean": CommandHelp(
        group=_CHANGE_FILES,
        arguments="FILES... [options]",
        example="neatfile clean ~/Downloads --case lower --sep underscore -f %Y-%m-%d",
        result=ExampleResult(
            before="Invoice for ACME March 3 2025.PDF",
            verb="becomes",
            after="2025-03-03_invoice_acme.pdf",
        ),
        note=_SETTINGS_NOTE,
    ),
    "sort": CommandHelp(
        group=_CHANGE_FILES,
        arguments="FILES... -p NAME [options]",
        example="neatfile sort ~/Downloads -p work",
        result=ExampleResult(
            before="ACME Invoices 2025.pdf",
            verb="goes to",
            after="work/Finance/Invoices/ACME Invoices 2025.pdf",
        ),
        note=_SETTINGS_NOTE,
        option_help={
            "project_name": "The project to file into",
            "verbosity": "Say which files are ignored. -vv adds internal steps",
        },
    ),
    "process": CommandHelp(
        group=_CHANGE_FILES,
        arguments="FILES... -p NAME [options]",
        example="neatfile process ~/Downloads -p work --case lower --sep dash",
        result=ExampleResult(
            before="The ACME Invoices.PDF",
            verb="becomes",
            after="work/Finance/Invoices/acme-invoices.pdf",
        ),
        note=_SETTINGS_NOTE,
        option_help={"project_name": "The project to file into"},
    ),
    "undo": CommandHelp(
        group=_CHANGE_FILES,
        example="neatfile undo",
        result=ExampleResult(
            before="2025-03-03_invoice_acme.pdf",
            verb="goes back to",
            after="Invoice for ACME March 3 2025.PDF",
        ),
        note="Run it again to put back the run before that. neatfile history lists them",
        options_without_effect=frozenset({"project_name", "verbosity"}),
    ),
    "history": CommandHelp(
        group=_LOOK_THINGS_UP,
        example="neatfile history",
        result=ExampleResult(before="2 hours ago", verb="clean  3 files", after="/home/me/inbox"),
        note=(
            "For scripts, output that is not a terminal has one line for each run, with tabs "
            "between the fields: time, command, number of files, and each folder"
        ),
        options_without_effect=frozenset({"dryrun", "project_name", "verbosity"}),
    ),
    "tree": CommandHelp(
        group=_LOOK_THINGS_UP,
        arguments="-p NAME [options]",
        example="neatfile tree -p work",
        option_help={
            "project_name": "The project to show",
            "verbosity": "Pass it twice, as -vv, to see internal steps",
        },
        options_without_effect=frozenset({"dryrun"}),
    ),
    "config": CommandHelp(
        group=_LOOK_THINGS_UP,
        example="neatfile config --create",
        option_help={"project_name": "Show the settings with a project applied"},
        options_without_effect=frozenset({"verbosity"}),
    ),
}


def command_help_formatter() -> NeatfileHelp:
    """Build what lays out the help for neatfile and each command.

    Returns:
        NeatfileHelp: The formatter, with the path of the user's config file.
    """
    return NeatfileHelp(
        summary="neatfile cleans up filenames and files them into folders",
        guide_url="https://github.com/natelandau/neatfile",
        settings_path=constants.USER_CONFIG_PATH,
        commands=COMMAND_HELP,
        option_help={
            "project_name": "Use a project's settings",
            "verbosity": "Explain each change",
            "help": "Show this help",
        },
        group_names={_EVERY_COMMAND.name: _RUNNING.name},
        last_options=("dryrun", "project_name", "verbosity", "help"),
    )


class NeatfileOutput(cappa.output.Output):
    """Print help and errors the way the rest of neatfile prints, in place of cappa's own layout."""

    def exit(
        self,
        e: cappa.Exit,
        help: list[cappa.output.Displayable] | None = None,  # noqa: A002, ARG002
        short_help: cappa.output.Displayable | None = None,  # noqa: ARG002
    ) -> None:
        """Print what an exit has to say: help on standard output, an error on standard error.

        Args:
            e (cappa.Exit): The exit cappa is about to print.
            help (list[Displayable] | None): The help cappa would print under an error. Not used.
            short_help (Displayable | None): The usage cappa would print under an error. Not used.
        """
        if e.message is None:
            return
        if e.code == 0:
            _accept_unprintable_characters()
            for part in e.message if isinstance(e.message, list) else [e.message]:
                pp.console().print(part, crop=False, highlight=False)
            return
        # Cappa turns its parser error into an exit while handling it
        cause = e.__context__
        if isinstance(e, UsageError):
            print_error(e.problem, *e.help_lines)
        elif isinstance(cause, BadArgumentError):
            print_error(*describe_parser_error(cause, prog=e.prog or "neatfile"))
        else:
            print_error(str(e.message))


def run(argv: list[str] | None = None) -> None:
    """Parse the command line and run the command it names, or show the help when it is empty.

    Args:
        argv (list[str] | None): The arguments after the program name. Defaults to `sys.argv`.
    """
    invoke(
        obj=NeatFile,
        argv=(sys.argv[1:] if argv is None else argv) or ["--help"],
        backend=parse_command_line,
        output=NeatfileOutput(),
        help=HELP_OPTION,
        help_formatter=command_help_formatter(),
        deps=[configure_output],
        completion=False,
    )


def main() -> None:
    """Initialize and execute the command line interface.

    Parse command line arguments, configure settings, and execute the appropriate command. Handle keyboard interrupts gracefully by exiting with a status code of 1.

    Raises:
        cappa.Exit: If a keyboard interrupt occurs.
    """
    install(show_locals=False)

    try:
        run()
    except KeyboardInterrupt as e:
        pp.warning(STOPPED_MESSAGE)
        raise cappa.Exit(code=1) from e


if __name__ == "__main__":  # pragma: no cover
    main()
