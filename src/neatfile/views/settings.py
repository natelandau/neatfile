"""Print the settings in use and where each one comes from."""

import re
from collections.abc import Sequence
from dataclasses import dataclass, fields
from enum import Enum
from pathlib import Path
from zoneinfo import ZoneInfo

from rich.cells import cell_len
from rich.console import Console
from rich.text import Text

from neatfile import constants
from neatfile.config import (
    Config,
    ProjectConfig,
    Settings,
    SettingSource,
    SourceKind,
    describe_projects,
    load_package_defaults,
)
from neatfile.utils.paths import is_folder, path_exists, shorten_home
from neatfile.utils.text import display_text

from .text import fold_cells, output_width, pad_cells

CHANGED_HEADING = "Changed by you"
DEFAULTS_HEADING = "Defaults"
PROJECTS_HEADING = "Projects"
FILE_LABEL = "File:"
EMPTY_VALUE = "empty"
FOLDER_NOT_FOUND_NOTE = "folder not found"
NOT_A_FOLDER_NOTE = "not a folder"
FOLDER_CANNOT_BE_OPENED_NOTE = "folder cannot be opened"
NO_SETTINGS_FILE_MESSAGE = "You have no settings file, so these are the defaults."
CREATE_FILE_HINT = "Make one: neatfile config --create"
_INDENT = "  "
_COLUMN_GAP = "  "
_MIN_VALUE_CELLS = 20
# The pattern that `ignore_file_regex` takes for an empty setting, which matches no file name
_EMPTY_PATTERN = "^$"


@dataclass(frozen=True)
class _Row:
    """Hold what one line of a section says."""

    name: str
    value: str
    source: str = ""


def describe_value(value: object) -> str:
    """Write a setting's value the way a person would write it in a config file.

    Args:
        value (object): The value from the settings.

    Returns:
        str: `true` or `false` for a boolean, items separated by commas for a list, a word for an
            empty value, and otherwise the value as text. Safe to print.
    """
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, Enum):
        text = value.name.lower()
    elif isinstance(value, tuple | list):
        text = ", ".join(display_text(str(item)) for item in value)
    elif isinstance(value, re.Pattern):
        text = "" if value.pattern == _EMPTY_PATTERN else display_text(value.pattern)
    elif isinstance(value, ZoneInfo):
        text = value.key
    else:
        text = display_text(str(value))
    return text or EMPTY_VALUE


def name_source(source: SettingSource) -> str:
    """Name a source as a person knows it: a file by its name, a project section by the project.

    Args:
        source (SettingSource): The source.

    Returns:
        str: The name, safe to print.
    """
    if source.project_name is not None:
        return f"project {display_text(source.project_name)}"
    if source.kind is SourceKind.FILE:
        return display_text(Path(source.name).name)
    return display_text(source.name)


def _setting_rows(settings: Settings) -> tuple[list[_Row], list[_Row]]:
    """Split the settings into those that differ from the package defaults, and the rest.

    A merged list compares by its merged value. `tz` has no package default, so it counts as
    changed whenever a source sets it.

    Returns:
        tuple[list[_Row], list[_Row]]: The changed rows with their sources, then the default rows.
    """
    package_defaults = load_package_defaults()
    changed: list[_Row] = []
    defaults: list[_Row] = []
    for field in fields(Config):
        if field.name == "project":
            continue
        value = getattr(settings.config, field.name)
        origins = settings.origins.get(field.name, ())
        sources = [source for source in origins if not source.is_package_default]
        is_changed = (
            bool(sources) if field.name == "tz" else value != getattr(package_defaults, field.name)
        )
        if is_changed:
            names = dict.fromkeys(name_source(source) for source in sources or origins)
            changed.append(
                _Row(name=field.name, value=describe_value(value), source=", ".join(names))
            )
        else:
            defaults.append(_Row(name=field.name, value=describe_value(value)))
    return changed, defaults


def _project_value(project: ProjectConfig) -> str:
    """Show a project's folder, with a note when it is not a folder that exists."""
    shown = shorten_home(display_text(str(project.path)))
    folder = project.path.expanduser()
    try:
        if is_folder(folder):
            return shown
        note = NOT_A_FOLDER_NOTE if path_exists(folder) else FOLDER_NOT_FOUND_NOTE
    except OSError:
        note = FOLDER_CANNOT_BE_OPENED_NOTE
    return f"{shown} ({note})"


def _project_rows(settings: Settings) -> list[_Row]:
    """Describe each project by its name and its folder, or by what is wrong with its section."""
    values = {project.name: _project_value(project) for project in settings.projects}
    values.update(settings.project_problems)
    return [
        _Row(name=display_text(name), value=shorten_home(display_text(values[name])))
        for name in sorted(values, key=str.casefold)
    ]


def _wrap(value: str, *, width: int, console: Console) -> list[str]:
    """Split a value into lines of at most `width` cells, breaking a word only when it is wider."""
    lines = Text(value).wrap(console, width=width, overflow="fold")
    return [line.plain.rstrip() for line in lines] or [""]


def _section_lines(heading: str, rows: Sequence[_Row], *, console: Console) -> list[Text]:
    """Lay out a heading and its rows, with every line within the width of the console.

    The name, value, and source sit in three columns when they fit. When the source does not fit
    beside the longest value, it goes under the value. When even a value does not fit beside the
    longest name, the name goes on a line of its own.

    Args:
        heading (str): The section's name.
        rows (Sequence[_Row]): The rows, at least one.
        console (Console): Where the lines print.

    Returns:
        list[Text]: The lines.
    """
    width = output_width(console)
    name_width = max(cell_len(row.name) for row in rows)
    source_width = max(cell_len(row.source) for row in rows)
    gap = len(_COLUMN_GAP)
    is_stacked = len(_INDENT) + name_width + gap + _MIN_VALUE_CELLS > width
    value_column = len(_INDENT) * 2 if is_stacked else len(_INDENT) + name_width + gap
    below_room = max(width - value_column, 1)
    beside_room = width - value_column - gap - source_width
    is_beside = bool(source_width) and not is_stacked and beside_room >= _MIN_VALUE_CELLS
    value_room = beside_room if is_beside else below_room
    wrapped = [_wrap(row.value, width=value_room, console=console) for row in rows]
    value_width = max(cell_len(line) for value_lines in wrapped for line in value_lines)

    lines = [Text(heading, style="bold")]
    for row, value_lines in zip(rows, wrapped, strict=True):
        if is_stacked:
            lines.extend(Text(_INDENT + chunk) for chunk in fold_cells(row.name, width - 2))
        for index, value_line in enumerate(value_lines):
            if is_stacked:
                line = Text(" " * value_column)
            else:
                name = pad_cells(row.name if index == 0 else "", name_width)
                line = Text(f"{_INDENT}{name}{_COLUMN_GAP}")
            line.append(pad_cells(value_line, value_width) if is_beside else value_line)
            if is_beside and index == 0:
                line.append(_COLUMN_GAP)
                line.append(row.source, style="dim")
            line.rstrip()
            lines.append(line)
        if not is_beside and row.source:
            lines.extend(
                Text(" " * value_column + chunk, style="dim")
                for chunk in fold_cells(row.source, below_room)
            )
    return lines


def _wrapped_lines(text: str, *, console: Console, indent: str = "") -> list[Text]:
    """Fold a line of text to the width of the console, keeping an indent on every line."""
    room = max(output_width(console) - len(indent), 1)
    return [Text(f"{indent}{line}") for line in _wrap(text, width=room, console=console)]


def print_settings(settings: Settings, *, console: Console) -> None:
    """Print every setting in use with its value, the changed ones first with their sources.

    Args:
        settings (Settings): The validated settings and where each came from.
        console (Console): Where to print. Anything but a terminal gets plain text, at least 80
            columns wide.
    """
    changed, defaults = _setting_rows(settings)
    sections: list[tuple[str, list[_Row]]] = []
    if changed:
        sections.append((CHANGED_HEADING, changed))
    sections.append((DEFAULTS_HEADING, defaults))
    has_projects = bool(settings.projects or settings.project_problems)
    if has_projects:
        sections.append((PROJECTS_HEADING, _project_rows(settings)))

    lines: list[Text] = []
    for heading, rows in sections:
        lines.extend(_section_lines(heading, rows, console=console))
        lines.append(Text())
    if not has_projects:
        lines.append(Text(PROJECTS_HEADING, style="bold"))
        for line in describe_projects((), suggest_creating_file=False):
            lines.extend(_wrapped_lines(shorten_home(line), console=console, indent=_INDENT))
        lines.append(Text())

    user_file = constants.USER_CONFIG_PATH
    if user_file.exists():
        label = f"{FILE_LABEL} "
        room = max(output_width(console) - len(label), 1)
        first, *rest = fold_cells(shorten_home(display_text(str(user_file))), room)
        lines.append(Text(f"{label}{first}"))
        lines.extend(Text(" " * len(label) + chunk) for chunk in rest)
    else:
        lines.extend(_wrapped_lines(NO_SETTINGS_FILE_MESSAGE, console=console))
        lines.extend(_wrapped_lines(CREATE_FILE_HINT, console=console))

    for line in lines:
        console.print(line, soft_wrap=True, highlight=False)
