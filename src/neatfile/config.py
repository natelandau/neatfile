"""Load and validate the settings for one run of the CLI."""

from __future__ import annotations

import json
import os
import re
import tomllib
from collections import ChainMap
from dataclasses import dataclass, fields
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from tzlocal import get_localzone

from neatfile import constants
from neatfile.constants import (
    DateFallback,
    DateFirst,
    InsertLocation,
    ProjectType,
    Separator,
    TransformCase,
)
from neatfile.utils.text import display_text
from neatfile.views.messages import (
    DID_YOU_MEAN,
    FIX_FILE_HELP,
    closest_match,
    describe_invalid_value,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence
    from datetime import tzinfo


_ENV_PREFIX = "NEATFILE_"


@dataclass(frozen=True)
class InvalidSetting:
    """Describe one setting that cannot be used.

    Attributes:
        key: The setting's name, starting with `projects.NAME.` when it is in a project section.
        source: The config file or environment variable that holds it.
        value: What it is set to, or None when a required setting is absent.
        expected: What it accepts, or the setting it resembles when `is_known` is False.
        is_known: Whether neatfile has a setting with this name.
    """

    key: str
    source: str
    value: object
    expected: str
    is_known: bool = True

    @property
    def is_environment_variable(self) -> bool:
        """Report whether an environment variable holds the setting, instead of a file."""
        return self.source == f"{_ENV_PREFIX}{self.key.upper()}"

    def __str__(self) -> str:
        """Describe the setting on one line, for logs and tracebacks."""
        problem = f"{self.value!r} is invalid" if self.is_known else "is not a setting"
        return f"`{self.key}` from {self.source}: {problem}; expected {self.expected}"


class ConfigError(Exception):
    """Report every problem found while loading the configuration.

    Attributes:
        errors: Each invalid setting, and as text every other problem. The first line of a text
            says what is wrong and the others what to do. Its values are safe to print.
        has_unreadable_file: Whether a config file could not be read, so settings are missing.
    """

    def __init__(
        self, errors: Sequence[InvalidSetting | str], *, has_unreadable_file: bool = False
    ) -> None:
        self.has_unreadable_file = has_unreadable_file
        self.errors: tuple[InvalidSetting | str, ...] = tuple(errors)
        super().__init__("\n".join(str(error) for error in self.errors))


@dataclass(frozen=True)
class ProjectConfig:
    """Describe the project folder selected with `--project`."""

    name: str
    path: Path
    depth: int
    project_type: ProjectType


@dataclass(frozen=True)
class Config:
    """Hold the resolved, validated settings for one run of the CLI."""

    date_fallback: DateFallback
    date_first: DateFirst
    date_format: str
    ignore_dotfiles: bool
    ignore_file_regex: re.Pattern[str]
    ignored_files: tuple[str, ...]
    insert_location: InsertLocation
    match_case_list: tuple[str, ...]
    overwrite_existing: bool
    separator: Separator
    short_digit_dates: bool
    split_words: bool
    stopwords: tuple[str, ...]
    strip_stopwords: bool
    transform_case: TransformCase
    tz: tzinfo
    undo_history_runs: int
    user_terms: tuple[str, ...]
    project: ProjectConfig | None


class SourceKind(Enum):
    """Name the kinds of place a setting's value can come from."""

    FILE = "file"
    ENVIRONMENT = "environment"
    COMMAND_LINE = "command line"


@dataclass(frozen=True)
class SettingSource:
    """Say where one value of a setting came from.

    Attributes:
        kind: Whether it is a config file, an environment variable, or a command-line flag.
        name: The path of the config file, the variable's name, or `CLI flag`.
        project_name: The project whose section of the file holds the value, if it is in one.
    """

    kind: SourceKind
    name: str
    project_name: str | None = None

    @property
    def is_package_default(self) -> bool:
        """Report whether the value is the one that ships with neatfile."""
        return (
            self.kind is SourceKind.FILE
            and self.project_name is None
            and self.name == str(constants.DEFAULT_CONFIG_PATH)
        )


@dataclass(frozen=True)
class Settings:
    """Hold the settings for one run together with where each value came from.

    Attributes:
        config: The validated settings.
        origins: Every source of each setting that a source sets, keyed by `Config` field name.
            A merged list has one entry for each source that contributed. A setting that no
            source sets, such as an unset `tz`, is absent.
        project_files: The config file that defines each project, by project name.
        projects: The projects whose sections are valid, ordered by name.
        project_problems: What is wrong with each other project section, by project name, in a
            sentence that is safe to print. Only the selected project's problems stop a run.
        misspelled: The settings that have no effect because their names are almost right.
    """

    config: Config
    origins: Mapping[str, tuple[SettingSource, ...]]
    project_files: Mapping[str, str]
    projects: tuple[ProjectConfig, ...]
    project_problems: Mapping[str, str]
    misspelled: tuple[InvalidSetting, ...]


@dataclass(frozen=True)
class RunOptions:
    """Hold the CLI-only values for one run that are not configuration settings.

    `planning_flags` holds the options the user typed that change what a run plans, so a command
    that neatfile suggests plans the same names.
    """

    files: tuple[Path, ...] = ()
    dry_run: bool = False
    yes: bool = False
    date: str | None = None
    date_only: bool = False
    file_search_depth: int = 1
    planning_flags: tuple[str, ...] = ()

    @property
    def option_needing_date_format(self) -> str | None:
        """Return the date option in use, which does nothing without a date format, or None."""
        if self.date_only:
            return "--date-only"
        return None if self.date is None else "--date"


_SETTING_NAMES: tuple[str, ...] = tuple(
    field.name for field in fields(Config) if field.name != "project"
)
CLI_SOURCE = "CLI flag"
# Lists that combine the global and project values instead of replacing one with the other
_MERGED_LIST_SETTINGS = frozenset({"ignored_files", "match_case_list", "stopwords"})
# Settings that cannot differ per project because the undo journal is one file shared by all projects
_GLOBAL_ONLY_SETTINGS = frozenset({"undo_history_runs"})
_DEFAULT_PROJECT_DEPTH = 3
_DEFAULT_PROJECT_TYPE = ProjectType.FOLDER
_PROJECT_KEYS = ("path", "depth", "type")
# A label the sample configuration documents and nothing reads
_PROJECT_LABEL_KEY = "name"
NO_DATE_FORMAT_MESSAGE = "{flag} needs a date format."
ADD_DATE_FORMAT_HELP = "Add one to the command, such as -f %Y-%m-%d"
WRITABLE_DATE_FORMAT = "a date format that this computer can write, such as %Y-%m-%d"
# Two-digit month and day give the longest output of formats such as `%m%d%y`
_SAMPLE_DATE = datetime(2000, 12, 31)  # noqa: DTZ001
UNREADABLE_DATE_MESSAGE = "--date cannot be {date}."
PROJECT_NOT_FOUND_MESSAGE = "There is no project named {project_name}."


@dataclass(frozen=True)
class _SourcedValue:
    """Pair a raw setting value with where it came from, for error messages."""

    value: object
    source: str
    project_name: str | None = None
    kind: SourceKind = SourceKind.FILE

    @property
    def origin(self) -> SettingSource:
        """Describe where the value came from."""
        return SettingSource(kind=self.kind, name=self.source, project_name=self.project_name)


@dataclass(frozen=True)
class _ProjectSection:
    """Hold one `[projects.NAME]` table and the file that defined it."""

    table: dict[str, object]
    source: str


class _InvalidValueError(Exception):
    """Signal that a raw value cannot convert, carrying what was expected."""

    def __init__(self, expected: str) -> None:
        self.expected = expected
        super().__init__(expected)


class _SettingError(Exception):
    """Signal that one setting has no valid value, carrying what to report for it."""

    def __init__(self, invalid: InvalidSetting) -> None:
        self.invalid = invalid
        super().__init__(str(invalid))


def _to_bool(sourced: _SourcedValue) -> bool:
    if isinstance(sourced.value, bool):
        return sourced.value
    msg = "true or false"
    raise _InvalidValueError(msg)


def _to_non_negative_int(sourced: _SourcedValue) -> int:
    # bool is an int subclass, so reject it explicitly
    if (
        isinstance(sourced.value, int)
        and not isinstance(sourced.value, bool)
        and sourced.value >= 0
    ):
        return sourced.value
    msg = "a whole number of 0 or more"
    raise _InvalidValueError(msg)


def _to_str(sourced: _SourcedValue) -> str:
    if isinstance(sourced.value, str):
        return sourced.value
    msg = "text in quotes"
    raise _InvalidValueError(msg)


def write_sample_date(date_format: str) -> str:
    """Write a date the way a format says, to see what a file gets before planning any name.

    Args:
        date_format (str): The format.

    Returns:
        str: The date.

    Raises:
        ValueError: If the system cannot use the format, as Windows cannot with `%Q`.
    """
    return _SAMPLE_DATE.strftime(date_format)


def _to_date_format(sourced: _SourcedValue) -> str:
    text = _to_str(sourced)
    try:
        write_sample_date(text)
    except ValueError as e:
        raise _InvalidValueError(WRITABLE_DATE_FORMAT) from e
    return text


def _to_str_tuple(sourced: _SourcedValue) -> tuple[str, ...]:
    value = sourced.value
    if isinstance(value, list | tuple) and all(isinstance(item, str) for item in value):
        return tuple(cast("list[str] | tuple[str, ...]", value))
    msg = 'a list of texts, such as ["one", "two"]'
    raise _InvalidValueError(msg)


def choice_names(enum_type: type[Enum]) -> tuple[str, ...]:
    """List the names a setting or option accepts for an enum, as a person writes them.

    Args:
        enum_type (type[Enum]): The enum that holds the choices.

    Returns:
        tuple[str, ...]: The names in lower case.
    """
    return tuple(name.lower() for name in enum_type.__members__)


def join_with_or(choices: Sequence[str]) -> str:
    """Join choices the way a sentence lists them.

    Args:
        choices (Sequence[str]): At least one choice.

    Returns:
        str: Such as `day, month, or year`.
    """
    if len(choices) <= 2:  # noqa: PLR2004
        return " or ".join(choices)
    return f"{', '.join(choices[:-1])}, or {choices[-1]}"


def _enum_converter[EnumT: Enum](enum_type: type[EnumT]) -> Callable[[_SourcedValue], EnumT]:
    def convert(sourced: _SourcedValue) -> EnumT:
        if isinstance(sourced.value, str) and sourced.value.upper() in enum_type.__members__:
            return enum_type[sourced.value.upper()]
        raise _InvalidValueError(join_with_or(choice_names(enum_type)))

    return convert


def _to_regex(sourced: _SourcedValue) -> re.Pattern[str]:
    pattern = _to_str(sourced) or "^$"
    try:
        return re.compile(pattern)
    except re.error as e:
        msg = f"a valid regular expression ({e})"
        raise _InvalidValueError(msg) from e


def _to_timezone(sourced: _SourcedValue) -> tzinfo:
    name = _to_str(sourced)
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as e:
        msg = "an IANA time zone name, such as America/New_York"
        raise _InvalidValueError(msg) from e


_to_date_fallback = _enum_converter(DateFallback)
_to_date_first = _enum_converter(DateFirst)
_to_insert_location = _enum_converter(InsertLocation)
_to_separator = _enum_converter(Separator)
_to_transform_case = _enum_converter(TransformCase)

# Converters for the settings that take the single highest-precedence value
_SCALAR_CONVERTERS: dict[str, Callable[[_SourcedValue], object]] = {
    "date_fallback": _to_date_fallback,
    "date_first": _to_date_first,
    "date_format": _to_date_format,
    "ignore_dotfiles": _to_bool,
    "ignore_file_regex": _to_regex,
    "insert_location": _to_insert_location,
    "overwrite_existing": _to_bool,
    "separator": _to_separator,
    "short_digit_dates": _to_bool,
    "split_words": _to_bool,
    "strip_stopwords": _to_bool,
    "transform_case": _to_transform_case,
    "undo_history_runs": _to_non_negative_int,
    "user_terms": _to_str_tuple,
}
_BOOL_SETTINGS = frozenset(
    key for key, convert in _SCALAR_CONVERTERS.items() if convert is _to_bool
)
_INTEGER_SETTINGS = frozenset(
    key for key, convert in _SCALAR_CONVERTERS.items() if convert is _to_non_negative_int
)
_LIST_SETTINGS = _MERGED_LIST_SETTINGS | {
    key for key, convert in _SCALAR_CONVERTERS.items() if convert is _to_str_tuple
}


def _parse_environment_value(key: str, text: str) -> object:
    """Turn environment text into the raw value a config file would hold for `key`.

    Only list settings parse as TOML, so text such as `2023-01-01` stays a string. Text that
    does not fit the setting is returned unchanged for the converter to reject.
    """
    if key in _INTEGER_SETTINGS and text.isascii() and text.isdigit():
        return int(text)
    if key in _BOOL_SETTINGS and text.lower() in {"true", "false"}:
        return text.lower() == "true"
    if key in _LIST_SETTINGS:
        try:
            return tomllib.loads(f"v = {text}")["v"]
        except tomllib.TOMLDecodeError:
            return text
    return text


def _find_misspelled_keys(
    table: Mapping[str, object],
    *,
    known: Sequence[str],
    source: str,
    section: str = "",
) -> list[InvalidSetting]:
    """Find the keys that are almost a setting, which would otherwise be skipped without a word.

    A key that resembles no setting is left alone, since a file may hold keys for other uses.
    """
    return [
        InvalidSetting(
            key=f"{section}{key}", source=source, value=value, expected=match, is_known=False
        )
        for key, value in table.items()
        if key not in known and (match := closest_match(key, known)) is not None
    ]


def toml_key(name: str) -> str:
    """Write a name the way a TOML file does, in quotes when it needs them.

    Args:
        name (str): The name, such as that of a project.

    Returns:
        str: The name as it appears in a section heading.
    """
    return name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else json.dumps(name, ensure_ascii=False)


def describe_projects(
    project_names: Iterable[str], *, suggest_creating_file: bool = True
) -> tuple[str, ...]:
    """Say which projects a person can choose from, or how to add the first one.

    Args:
        project_names (Iterable[str]): The name of every configured project.
        suggest_creating_file (bool): Whether to say how to make a settings file when there is none.

    Returns:
        tuple[str, ...]: The lines to print under an error. Their values are safe to print.
    """
    names = [display_text(name) for name in sorted(project_names, key=str.casefold)]
    if names:
        return (f"Your projects: {', '.join(names)}",)
    user_config = constants.USER_CONFIG_PATH
    create_step = (
        ()
        if user_config.is_file() or not suggest_creating_file
        else ("Make a settings file: neatfile config --create",)
    )
    return (
        "You have no projects yet.",
        *create_step,
        f"Add these lines to {display_text(str(user_config))}, with your own name and folder:",
        "  [projects.work]",
        '  path = "~/work"',
    )


def _project_not_found(name: str, project_names: Iterable[str]) -> str:
    """Build the error for a project that no config file defines."""
    names = tuple(project_names)
    problem = PROJECT_NOT_FOUND_MESSAGE.format(project_name=display_text(name))
    if match := closest_match(name, names):
        problem += DID_YOU_MEAN.format(match=display_text(match))
    return "\n".join((problem, *describe_projects(names)))


def _unreadable_file(path: Path, *, problem: str, reason: object, instruction: str) -> str:
    """Build the error for a config file that holds no usable settings."""
    return "\n".join(
        (f"{display_text(str(path))} {problem}", display_text(str(reason)), instruction)
    )


def _read_config_files(
    paths: Sequence[Path], *, errors: list[InvalidSetting | str], misspelled: list[InvalidSetting]
) -> tuple[dict[str, _SourcedValue], dict[str, _ProjectSection]]:
    settings_layer: dict[str, _SourcedValue] = {}
    projects: dict[str, _ProjectSection] = {}
    for path in paths:
        if not path.is_file():
            continue
        try:
            with path.open("rb") as handle:
                data = tomllib.load(handle)
        except tomllib.TOMLDecodeError as e:
            errors.append(
                _unreadable_file(
                    path, problem="is not valid TOML", reason=e, instruction=FIX_FILE_HELP
                )
            )
            continue
        except UnicodeDecodeError as e:
            errors.append(
                _unreadable_file(
                    path,
                    problem="is not UTF-8 text",
                    reason=e,
                    instruction="Save the file as UTF-8, then run the command again.",
                )
            )
            continue
        except OSError as e:
            errors.append(
                _unreadable_file(
                    path,
                    problem="cannot be read",
                    reason=e.strerror or e,
                    instruction="Check that you have permission to read the file.",
                )
            )
            continue
        source = str(path)
        settings_layer.update(
            {
                key: _SourcedValue(value=data[key], source=source)
                for key in _SETTING_NAMES
                if key in data
            }
        )
        misspelled.extend(
            _find_misspelled_keys(data, known=(*_SETTING_NAMES, "projects"), source=source)
        )
        project_tables = data.get("projects", {})
        if not isinstance(project_tables, dict):
            errors.append(
                InvalidSetting(
                    key="projects",
                    source=source,
                    value=project_tables,
                    expected="a section for each project, such as [projects.work]",
                )
            )
            continue
        for name, table in project_tables.items():
            if isinstance(table, dict):
                projects[name] = _ProjectSection(table=table, source=source)
            else:
                errors.append(
                    InvalidSetting(
                        key=f"projects.{toml_key(name)}",
                        source=source,
                        value=table,
                        expected=f"a section named [projects.{toml_key(name)}]",
                    )
                )
    return settings_layer, projects


def _read_environment(environ: Mapping[str, str]) -> dict[str, _SourcedValue]:
    layer: dict[str, _SourcedValue] = {}
    for key in _SETTING_NAMES:
        variable = f"{_ENV_PREFIX}{key.upper()}"
        if variable in environ:
            layer[key] = _SourcedValue(
                value=_parse_environment_value(key=key, text=environ[variable]),
                source=variable,
                kind=SourceKind.ENVIRONMENT,
            )
    return layer


def _build_project(
    name: str,
    section: _ProjectSection,
    *,
    errors: list[InvalidSetting | str],
    misspelled: list[InvalidSetting],
) -> tuple[ProjectConfig | None, dict[str, _SourcedValue]]:
    table = section.table
    prefix = f"projects.{toml_key(name)}."
    project_errors: list[InvalidSetting] = []
    misspelled.extend(
        _find_misspelled_keys(
            table,
            known=(*_PROJECT_KEYS, _PROJECT_LABEL_KEY, *_SETTING_NAMES),
            source=section.source,
            section=prefix,
        )
    )

    def reject(key: str, *, value: object, expected: str) -> None:
        project_errors.append(
            InvalidSetting(
                key=f"{prefix}{key}", source=section.source, value=value, expected=expected
            )
        )

    raw_path = table.get("path")
    path = Path(raw_path) if isinstance(raw_path, str) and raw_path else None
    if path is None:
        reject("path", value=raw_path, expected="the path of the project's folder")

    raw_depth = table.get("depth", _DEFAULT_PROJECT_DEPTH)
    depth = (
        raw_depth
        if isinstance(raw_depth, int) and not isinstance(raw_depth, bool) and raw_depth >= 1
        else None
    )
    if depth is None:
        reject("depth", value=raw_depth, expected="a whole number of 1 or more")

    project_type: ProjectType | None = _DEFAULT_PROJECT_TYPE
    if "type" in table:
        try:
            project_type = _enum_converter(ProjectType)(
                _SourcedValue(value=table["type"], source=section.source)
            )
        except _InvalidValueError as e:
            project_type = None
            reject("type", value=table["type"], expected=e.expected)

    for key in sorted(_GLOBAL_ONLY_SETTINGS & table.keys()):
        reject(key, value=table[key], expected="it above the project sections instead")

    if path is None or depth is None or project_type is None or project_errors:
        errors.extend(project_errors)
        return None, {}

    overrides = {
        key: _SourcedValue(value=table[key], source=section.source, project_name=name)
        for key in _SETTING_NAMES
        if key in table and key not in _GLOBAL_ONLY_SETTINGS
    }
    project = ProjectConfig(name=name, path=path, depth=depth, project_type=project_type)
    return project, overrides


class _SettingResolver:
    """Convert layered raw values into typed settings, raising one error per invalid setting."""

    def __init__(
        self,
        *,
        cli_layer: dict[str, _SourcedValue],
        environment_layer: dict[str, _SourcedValue],
        project_layer: dict[str, _SourcedValue],
        file_layer: dict[str, _SourcedValue],
    ) -> None:
        """Order the layers by precedence for single values and for merged lists."""
        self.values = ChainMap(cli_layer, environment_layer, project_layer, file_layer)
        # The project's list joins the global list, except that a CLI list replaces both
        self.global_lists = ChainMap(cli_layer, environment_layer, file_layer)
        self.project_lists = {
            key: sourced for key, sourced in project_layer.items() if key not in cli_layer
        }

    @staticmethod
    def _convert[T](key: str, sourced: _SourcedValue, converter: Callable[[_SourcedValue], T]) -> T:
        try:
            return converter(sourced)
        except _InvalidValueError as e:
            section = (
                ""
                if sourced.project_name is None
                else f"projects.{toml_key(sourced.project_name)}."
            )
            invalid = InvalidSetting(
                key=f"{section}{key}",
                source=sourced.source,
                value=sourced.value,
                expected=e.expected,
            )
            raise _SettingError(invalid) from e

    @staticmethod
    def _missing(key: str) -> _SettingError:
        return _SettingError(
            InvalidSetting(
                key=key,
                source=str(constants.DEFAULT_CONFIG_PATH),
                value=None,
                expected="the value from a fresh install of neatfile",
            )
        )

    def setting[T](self, key: str, converter: Callable[[_SourcedValue], T]) -> T:
        """Convert the value from the highest-precedence layer that sets `key`.

        Returns:
            T: The converted value.

        Raises:
            _SettingError: If no layer sets `key` or its value cannot convert.
        """
        sourced = self.values.get(key)
        if sourced is None:
            raise self._missing(key)
        return self._convert(key=key, sourced=sourced, converter=converter)

    def _lists_to_merge(self, key: str) -> list[_SourcedValue]:
        return [
            sourced
            for sourced in (self.global_lists.get(key), self.project_lists.get(key))
            if sourced is not None
        ]

    def origins(self) -> dict[str, tuple[SettingSource, ...]]:
        """List where each setting's value comes from, for messages that explain a setting.

        Returns:
            dict[str, tuple[SettingSource, ...]]: The sources of each setting that a layer sets.
        """
        origins: dict[str, tuple[SettingSource, ...]] = {}
        for key in _SETTING_NAMES:
            used = (
                self._lists_to_merge(key)
                if key in _MERGED_LIST_SETTINGS
                else [self.values[key]]
                if key in self.values
                else []
            )
            if used:
                origins[key] = tuple(sourced.origin for sourced in used)
        return origins

    def merged_list(self, key: str) -> tuple[str, ...]:
        """Combine the global and project lists for `key`, deduplicated and sorted.

        Returns:
            tuple[str, ...]: The combined list.

        Raises:
            _SettingError: If no layer sets `key` or a list cannot convert.
        """
        sourced_lists = self._lists_to_merge(key)
        if not sourced_lists:
            raise self._missing(key)
        items = {
            item
            for sourced in sourced_lists
            for item in self._convert(key=key, sourced=sourced, converter=_to_str_tuple)
        }
        return tuple(sorted(items))

    def timezone(self) -> tzinfo:
        """Convert `tz`, falling back to the local zone because the default file omits it.

        Returns:
            tzinfo: The configured or local time zone.
        """
        if "tz" not in self.values:
            return get_localzone()
        return self.setting(key="tz", converter=_to_timezone)

    def _convert_setting(self, key: str) -> object:
        """Convert one setting with the rule its kind needs.

        Raises:
            _SettingError: If no layer sets `key` or its value cannot convert.
        """
        if key == "tz":
            return self.timezone()
        if key in _MERGED_LIST_SETTINGS:
            return self.merged_list(key)
        return self.setting(key=key, converter=_SCALAR_CONVERTERS[key])

    def build(self, project: ProjectConfig | None) -> tuple[Config | None, list[InvalidSetting]]:
        """Convert every setting once, and build the settings when every one converts.

        Returns:
            tuple[Config | None, list[InvalidSetting]]: The settings, or None when a setting
                fails, and one error for each setting that fails, in field order.
        """
        # Each converter returns the type of its own field, which no single type names
        values: dict[str, Any] = {}
        errors: list[InvalidSetting] = []
        for key in _SETTING_NAMES:
            try:
                values[key] = self._convert_setting(key)
            except _SettingError as e:
                errors.append(e.invalid)
        if errors:
            return None, errors
        return Config(**values, project=project), errors


def date_format_problem(*, config: Config, options: RunOptions) -> str | None:
    """Say that a date option of the run needs a date format that the settings do not have.

    Args:
        config (Config): The settings that apply to the file or the run.
        options (RunOptions): The CLI-only values for this run.

    Returns:
        str | None: The problem, or None when there is none.
    """
    flag = options.option_needing_date_format
    if flag is None or config.date_format:
        return None
    return NO_DATE_FORMAT_MESSAGE.format(flag=flag)


def describe_invalid_settings(errors: Iterable[InvalidSetting | str], *, project_name: str) -> str:
    """Say on one line what is wrong with the settings of a project.

    Args:
        errors (Iterable[InvalidSetting | str]): The problems, as in `ConfigError.errors`.
        project_name (str): The project, whose settings are named without their section.

    Returns:
        str: The problems, safe to print.
    """
    prefix = f"projects.{toml_key(project_name)}."
    return "; ".join(
        f"{error.key.removeprefix(prefix)} {describe_invalid_value(error)}, "
        f"expected {display_text(error.expected)}"
        if isinstance(error, InvalidSetting)
        else error.splitlines()[0]
        for error in errors
    )


def _list_projects(
    sections: Mapping[str, _ProjectSection], *, selected: ProjectConfig | None
) -> tuple[tuple[ProjectConfig, ...], dict[str, str]]:
    """Build the project of every section, and say what is wrong with each one that cannot be built.

    Returns:
        tuple[tuple[ProjectConfig, ...], dict[str, str]]: The projects ordered by name, and the
            problem of each section left out, by project name.
    """
    projects: dict[str, ProjectConfig] = {}
    problems: dict[str, str] = {}
    for name, section in sections.items():
        if selected is not None and name == selected.name:
            projects[name] = selected
            continue
        errors: list[InvalidSetting | str] = []
        built, _ = _build_project(name, section, errors=errors, misspelled=[])
        if built is not None:
            projects[name] = built
            continue
        problems[name] = describe_invalid_settings(errors, project_name=name)
    return tuple(projects[name] for name in sorted(projects, key=str.casefold)), problems


def load_package_defaults() -> Config:
    """Build the settings that ship with neatfile, to tell which settings a person has changed.

    Returns:
        Config: The settings from the package default file alone.
    """
    return load_settings(config_paths=(constants.DEFAULT_CONFIG_PATH,), environ={}).config


def load_settings(
    *,
    config_paths: Sequence[Path] | None = None,
    environ: Mapping[str, str] | None = None,
    project_name: str | None = None,
    cli_overrides: Mapping[str, object] | None = None,
) -> Settings:
    """Build the validated settings for a run, and note where each came from.

    Layers apply in order, each overriding the ones before: config files, the selected
    `[projects.NAME]` section, `NEATFILE_*` environment variables, then CLI flags. The lists
    `match_case_list`, `stopwords`, and `ignored_files` combine the global and project values.

    Args:
        config_paths: Config files in precedence order. Missing files are skipped. Defaults to
            the package default, user, and development config files.
        environ: Environment variables to read. Defaults to `os.environ`.
        project_name: Name of the `[projects.NAME]` section to apply. Defaults to None.
        cli_overrides: Raw values from CLI flags, keyed by `Config` field name. Defaults to None.

    Returns:
        Settings: The resolved settings and the source of each.

    Raises:
        ConfigError: If any value is invalid or the project is not found, listing every problem.
        ValueError: If `cli_overrides` has a key that is not a `Config` field.
    """
    cli_overrides = cli_overrides or {}
    if unknown_keys := sorted(set(cli_overrides) - set(_SETTING_NAMES)):
        msg = (
            f"Unknown CLI override keys {unknown_keys}; "
            f"expected Config field names: {', '.join(_SETTING_NAMES)}"
        )
        raise ValueError(msg)
    if config_paths is None:
        config_paths = (
            constants.DEFAULT_CONFIG_PATH,
            constants.USER_CONFIG_PATH,
            constants.DEV_CONFIG_PATH,
        )
    environ = os.environ if environ is None else environ

    errors: list[InvalidSetting | str] = []
    misspelled: list[InvalidSetting] = []
    file_layer, project_sections = _read_config_files(
        config_paths, errors=errors, misspelled=misspelled
    )

    # The project may be defined in the file that could not be read
    has_unreadable_file = any(isinstance(error, str) for error in errors)

    project: ProjectConfig | None = None
    project_layer: dict[str, _SourcedValue] = {}
    if project_name is not None:
        if project_name in project_sections:
            project, project_layer = _build_project(
                name=project_name,
                section=project_sections[project_name],
                errors=errors,
                misspelled=misspelled,
            )
        elif not has_unreadable_file:
            errors.append(_project_not_found(project_name, project_sections))

    cli_layer = {
        key: _SourcedValue(value=value, source=CLI_SOURCE, kind=SourceKind.COMMAND_LINE)
        for key, value in cli_overrides.items()
    }
    resolver = _SettingResolver(
        cli_layer=cli_layer,
        environment_layer=_read_environment(environ),
        project_layer=project_layer,
        file_layer=file_layer,
    )
    config, setting_errors = resolver.build(project)
    errors.extend(setting_errors)
    if errors or config is None:
        raise ConfigError([*errors, *misspelled], has_unreadable_file=has_unreadable_file)
    projects, project_problems = _list_projects(project_sections, selected=project)
    return Settings(
        config=config,
        origins=resolver.origins(),
        projects=projects,
        project_problems=project_problems,
        project_files={name: section.source for name, section in project_sections.items()},
        misspelled=tuple(misspelled),
    )
