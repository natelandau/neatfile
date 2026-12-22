"""Tests for the CLI settings dependencies and the config command."""

from collections.abc import Callable
from dataclasses import replace
from io import StringIO
from pathlib import Path
from typing import TypedDict

import cappa
import pytest
from cappa.base import invoke
from pytest_mock import MockerFixture
from rich.cells import cell_len
from rich.console import Console

from neatfile import constants
from neatfile.cli import (
    CleanCommand,
    NeatFile,
    SortCommand,
    build_run_options,
    build_settings,
    configure_output,
)
from neatfile.config import RunOptions, load_settings
from neatfile.views.settings import (
    CHANGED_HEADING,
    CREATE_FILE_HINT,
    DEFAULTS_HEADING,
    EMPTY_VALUE,
    FOLDER_CANNOT_BE_OPENED_NOTE,
    FOLDER_NOT_FOUND_NOTE,
    PROJECTS_HEADING,
    describe_value,
    print_settings,
)

WORK_PROJECT_SECTION = '[projects.work]\npath = "{path}"\nseparator = "underscore"\n'


@pytest.fixture(autouse=True)
def _output_wider_than_any_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep each row on one line, however long the path of the temporary folder is."""
    monkeypatch.setenv("COLUMNS", "2000")


def _run_config(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[str, str]:
    """Run neatfile with `argv` and return what it printed to standard output and error."""
    invoke(obj=NeatFile, argv=argv, deps=[configure_output])
    captured = capsys.readouterr()
    return captured.out, captured.err


def _section_lines(output: str, heading: str) -> list[str]:
    """Return the lines under a heading, up to the next empty line."""
    lines = output.splitlines()
    start = lines.index(heading) + 1
    end = next((i for i in range(start, len(lines)) if not lines[i].strip()), len(lines))
    return lines[start:end]


def _row(output: str, heading: str, name: str) -> str:
    """Return the row of a setting under a heading."""
    return next(line for line in _section_lines(output, heading) if line.split()[0] == name)


class CleanFlags(TypedDict, total=False):
    """Optional flags of the clean command that map to settings."""

    separator: str
    date_format: str
    overwrite: bool


@pytest.mark.parametrize(
    ("command_options", "expected_overrides"),
    [
        pytest.param({}, {}, id="no-flags"),
        pytest.param(
            {"separator": "UNDERSCORE", "date_format": "%Y", "overwrite": True},
            {"separator": "UNDERSCORE", "date_format": "%Y", "overwrite_existing": True},
            id="setting-flags",
        ),
    ],
)
def test_cli_settings_only_carry_defined_options(
    tmp_path: Path,
    mocker: MockerFixture,
    command_options: CleanFlags,
    expected_overrides: dict[str, object],
) -> None:
    """Verify only flags the user gave reach the loader, and run options hold only CLI values."""
    # Given: A clean command with some optional flags set
    load_settings = mocker.patch("neatfile.cli.load_settings")
    load_settings.return_value.misspelled = ()
    file = tmp_path / "file.txt"
    neatfile = NeatFile(command=CleanCommand(files=[file], **command_options))

    # When: Building the settings and run options for the command
    build_settings(neatfile)
    options = build_run_options(neatfile)

    # Then: The loader receives exactly the given flags and the run options hold only the file,
    # beside the flags that a suggested command repeats
    assert load_settings.call_args.kwargs["cli_overrides"] == expected_overrides
    assert replace(options, planning_flags=()) == RunOptions(files=(file,))


def test_cli_terms_override_only_when_given(tmp_path: Path, mocker: MockerFixture) -> None:
    """Verify --term values reach the loader as user_terms."""
    # Given: A sort command with one --term flag
    load_settings = mocker.patch("neatfile.cli.load_settings")
    load_settings.return_value.misspelled = ()
    neatfile = NeatFile(command=SortCommand(files=[tmp_path / "f.txt"], user_terms=("cat",)))

    # When: Building the settings
    build_settings(neatfile)

    # Then: Only the terms are passed as an override
    assert load_settings.call_args.kwargs["cli_overrides"] == {"user_terms": ("cat",)}


def test_config_shows_source_of_changed_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    write_user_config: Callable[[dict[str, object]], Path],
) -> None:
    """Verify a value from the file, the project, and the environment each print beside their source."""
    # Given: one setting from each place
    user_file = write_user_config({"date_format": "%Y-%m-%d"})
    with user_file.open("a") as handle:
        handle.write(WORK_PROJECT_SECTION.format(path=tmp_path / "project"))
    monkeypatch.setenv("NEATFILE_TRANSFORM_CASE", "lower")

    # When: showing the settings with the project applied
    output, _ = _run_config(["config", "-p", "work"], capsys)

    # Then: each changed setting names where it came from, and defaults are not changed settings
    assert _row(output, CHANGED_HEADING, "date_format").split()[1:] == ["%Y-%m-%d", "config.toml"]
    separator_row = _row(output, CHANGED_HEADING, "separator")
    assert "underscore" in separator_row
    assert separator_row.endswith("project work")
    transform_row = _row(output, CHANGED_HEADING, "transform_case")
    assert "lower" in transform_row
    assert transform_row.endswith("NEATFILE_TRANSFORM_CASE")
    assert "date_first" in "\n".join(_section_lines(output, DEFAULTS_HEADING))
    assert "date_format" not in "\n".join(_section_lines(output, DEFAULTS_HEADING))


def test_config_without_changes_has_no_changed_heading(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Verify the changed section is left out when nothing differs from the package defaults."""
    # Given: the development settings, which hold the same values as the defaults, are not loaded
    monkeypatch.setattr(constants, "DEV_CONFIG_PATH", Path("/nonexistent/dev-config.toml"))

    # When: showing the settings
    output, _ = _run_config(["config"], capsys)

    # Then: only the defaults print
    assert CHANGED_HEADING not in output
    assert DEFAULTS_HEADING in output


def test_config_lists_a_setting_equal_to_its_default_under_defaults(
    capsys: pytest.CaptureFixture[str], write_user_config: Callable[[dict[str, object]], Path]
) -> None:
    """Verify a file that sets a value to its default changes nothing."""
    write_user_config({"separator": "ignore", "stopwords": []})

    output, _ = _run_config(["config"], capsys)

    assert CHANGED_HEADING not in output
    assert "separator" in "\n".join(_section_lines(output, DEFAULTS_HEADING))


def test_config_after_create_shows_nothing_changed_until_a_value_is_edited(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify the file that --create makes changes nothing, and one edited value is all that changes."""
    _run_config(["config", "--create"], capsys)

    output, _ = _run_config(["config"], capsys)
    assert CHANGED_HEADING not in output

    text = constants.USER_CONFIG_PATH.read_text()
    assert "split_words = false" in text
    constants.USER_CONFIG_PATH.write_text(text.replace("split_words = false", "split_words = true"))

    output, _ = _run_config(["config"], capsys)
    changed = [row.split()[0] for row in _section_lines(output, CHANGED_HEADING)]
    assert changed == ["split_words"]


def test_config_lists_a_time_zone_as_changed_when_a_source_sets_it(
    capsys: pytest.CaptureFixture[str], write_user_config: Callable[[dict[str, object]], Path]
) -> None:
    """Verify `tz`, which has no package default, is changed whenever a source sets it."""
    write_user_config({"tz": "UTC"})

    output, _ = _run_config(["config"], capsys)

    assert _row(output, CHANGED_HEADING, "tz").endswith("config.toml")


def test_config_names_every_source_of_a_merged_list(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    write_user_config: Callable[[dict[str, object]], Path],
) -> None:
    """Verify a list that joins the file and the project names both."""
    user_file = write_user_config({"stopwords": ["foo"]})
    with user_file.open("a") as handle:
        handle.write(
            WORK_PROJECT_SECTION.format(path=tmp_path / "project") + 'stopwords = ["bar"]\n'
        )

    output, _ = _run_config(["config", "-p", "work"], capsys)

    row = _row(output, CHANGED_HEADING, "stopwords")
    assert "bar, foo" in row
    assert row.endswith("config.toml, project work")


def test_config_names_the_development_file(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify a value from the development settings file names that file."""
    constants.DEV_CONFIG_PATH.write_text("split_words = true\n")

    output, _ = _run_config(["config"], capsys)

    assert _row(output, CHANGED_HEADING, "split_words").endswith(constants.DEV_CONFIG_PATH.name)


def test_config_lists_projects(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    write_user_config: Callable[[dict[str, object]], Path],
) -> None:
    """Verify every project prints with its folder, not only the selected one."""
    user_file = write_user_config({})
    with user_file.open("a") as handle:
        handle.write(WORK_PROJECT_SECTION.format(path=tmp_path / "project"))
        handle.write(f'[projects.home]\npath = "{tmp_path / "home"}"\n')

    output, _ = _run_config(["config"], capsys)

    rows = _section_lines(output, PROJECTS_HEADING)
    names = [row.split()[0] for row in rows]
    assert {"home", "work"} <= set(names)
    assert names == sorted(names)
    assert next(row for row in rows if row.split()[0] == "home").split()[1].endswith("home")


def test_config_reports_invalid_settings(
    capsys: pytest.CaptureFixture[str], write_user_config: Callable[[dict[str, object]], Path]
) -> None:
    """Verify invalid settings print their errors and stop with exit code 1."""
    write_user_config({"ignore_dotfiles": "false", "split_words": 3})

    with pytest.raises(cappa.Exit) as exit_info:
        invoke(obj=NeatFile, argv=["config"], deps=[configure_output])

    _, error = capsys.readouterr()
    assert exit_info.value.code == 1
    assert "ignore_dotfiles" in error
    assert "split_words" in error


def test_config_warns_about_misspelled_settings(
    capsys: pytest.CaptureFixture[str], write_user_config: Callable[[dict[str, object]], Path]
) -> None:
    """Verify a setting name that is almost right prints the usual warning and the command goes on."""
    write_user_config({"separatr": "dash"})

    output, error = _run_config(["config"], capsys)

    assert "separatr" in error
    assert DEFAULTS_HEADING in output


def test_config_without_a_settings_file_says_how_to_make_one(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify missing settings print the defaults and the way to make a file, without making one."""
    output, _ = _run_config(["config"], capsys)

    assert DEFAULTS_HEADING in output
    assert CREATE_FILE_HINT in output
    assert not constants.USER_CONFIG_PATH.exists()


def test_config_with_a_settings_file_names_it(
    capsys: pytest.CaptureFixture[str], write_user_config: Callable[[dict[str, object]], Path]
) -> None:
    """Verify an existing settings file prints its path, and no hint to make one."""
    write_user_config({"split_words": True})

    output, _ = _run_config(["config"], capsys)

    assert str(constants.USER_CONFIG_PATH.name) in output.splitlines()[-1]
    assert CREATE_FILE_HINT not in output


def test_config_create_makes_the_file_and_never_replaces_one(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify --create writes the file once, and a second run leaves it alone and exits 1."""
    output, _ = _run_config(["config", "--create"], capsys)
    assert constants.USER_CONFIG_PATH.is_file()
    assert constants.USER_CONFIG_PATH.name in output

    constants.USER_CONFIG_PATH.write_text("split_words = true\n")
    with pytest.raises(cappa.Exit) as exit_info:
        invoke(obj=NeatFile, argv=["config", "--create"], deps=[configure_output])

    assert exit_info.value.code == 1
    assert constants.USER_CONFIG_PATH.read_text() == "split_words = true\n"


def test_config_create_works_when_settings_are_invalid(
    capsys: pytest.CaptureFixture[str], write_user_config: Callable[[dict[str, object]], Path]
) -> None:
    """Verify --create does not need valid settings, so it cannot be blocked by a broken file."""
    constants.USER_CONFIG_PATH.unlink(missing_ok=True)
    constants.DEV_CONFIG_PATH.write_text('split_words = "yes"\n')

    _run_config(["config", "--create"], capsys)

    assert constants.USER_CONFIG_PATH.is_file()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(True, "true", id="true"),
        pytest.param(False, "false", id="false"),
        pytest.param(("a", "b c"), "a, b c", id="list"),
        pytest.param((), EMPTY_VALUE, id="empty-list"),
        pytest.param("", EMPTY_VALUE, id="empty-text"),
        pytest.param(0, "0", id="zero"),
        pytest.param("%Y-%m-%d", "%Y-%m-%d", id="text"),
        pytest.param("bad\x1b[31mname", "bad\ufffd[31mname", id="control-characters"),
    ],
)
def test_describe_value_writes_values_as_a_person_would(value: object, expected: str) -> None:
    """Verify booleans, lists, and empty values print in plain words."""
    assert describe_value(value) == expected


def test_settings_wrap_long_values_in_their_column(
    write_user_config: Callable[[dict[str, object]], Path],
) -> None:
    """Verify a long list wraps inside its column, with nothing cut and no line over the width."""
    words = [f"word{number:02d}" for number in range(40)]
    write_user_config({"stopwords": words})
    output = StringIO()
    console = Console(file=output, width=60, force_terminal=True, color_system=None)

    print_settings(load_settings(environ={}), console=console)

    lines = output.getvalue().splitlines()
    assert all(word in output.getvalue() for word in words)
    assert max(len(line) for line in lines if "word" in line) <= 60
    first = next(line for line in lines if "word00" in line)
    continued = next(line for line in lines if "word39" in line)
    assert continued.index("word") == first.index("word00")


def test_settings_print_plain_text_when_output_is_not_a_terminal(
    write_user_config: Callable[[dict[str, object]], Path],
) -> None:
    """Verify a log gets no styling, and a line is as wide as it needs to be up to 80 columns."""
    write_user_config({"stopwords": [f"word{number:02d}" for number in range(12)]})
    output = StringIO()
    console = Console(file=output, width=30, force_terminal=False)

    print_settings(load_settings(environ={}), console=console)

    assert "\x1b" not in output.getvalue()
    word_lines = [line for line in output.getvalue().splitlines() if "word" in line]
    assert max(len(line) for line in word_lines) > 30
    assert max(len(line) for line in word_lines) <= 80


def test_settings_print_the_home_folder_as_a_tilde(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify a path under the home folder prints with `~`."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(constants, "DEV_CONFIG_PATH", tmp_path / "no-development-file.toml")
    constants.USER_CONFIG_PATH.write_text("split_words = true\n")
    output = StringIO()

    print_settings(load_settings(environ={}), console=Console(file=output, width=100))

    assert str(tmp_path) not in output.getvalue()


def _visible(console_output: str) -> list[str]:
    """Split output into lines."""
    return console_output.splitlines()


def test_settings_fit_a_narrow_terminal_when_the_source_is_long(
    tmp_path: Path, write_user_config: Callable[[dict[str, object]], Path]
) -> None:
    """Verify a source that does not fit beside its value goes under it, and no line is wider."""
    user_file = write_user_config({"overwrite_existing": True, "stopwords": ["foo"]})
    with user_file.open("a") as handle:
        handle.write(
            f'[projects.work]\npath = "{tmp_path / "project"}"\noverwrite_existing = true\nstopwords = ["bar"]\n'
            f'[projects.{"n" * 50}]\npath = "{tmp_path / "project"}"\n'
        )
    output = StringIO()
    console = Console(file=output, width=60, force_terminal=True, color_system=None)

    print_settings(load_settings(project_name="work", environ={}), console=console)

    lines = _visible(output.getvalue())
    assert max(cell_len(line) for line in lines) <= 60
    row = next(line for line in lines if line.split()[:1] == ["stopwords"])
    assert "project work" not in row
    below = lines[lines.index(row) + 1]
    assert below.strip() == "config.toml, project work"
    assert below.index("config") == row.index("bar")
    # Nothing is cut: the long project name and the file path stay whole across their lines
    joined = "".join(line.strip() for line in lines)
    assert "n" * 50 in joined
    assert str(constants.USER_CONFIG_PATH) in joined.replace(" ", "")


def test_config_lists_a_project_with_a_problem_and_says_what_is_wrong(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    write_user_config: Callable[[dict[str, object]], Path],
) -> None:
    """Verify every project of the file is listed, a broken one with its problem, and exit code 0."""
    user_file = write_user_config({})
    with user_file.open("a") as handle:
        handle.write(f'[projects.gone]\npath = "{tmp_path / "nowhere"}"\n')
        handle.write('[projects.broken]\ndepth = "a\\u001bb"\n')
        handle.write(f'[projects.locked]\npath = "{tmp_path / "private" / "files"}"\n')
    (tmp_path / "private" / "files").mkdir(parents=True)
    (tmp_path / "private").chmod(0)

    try:
        output, _ = _run_config(["config"], capsys)
    finally:
        (tmp_path / "private").chmod(0o700)

    rows = {row.split()[0]: row for row in _section_lines(output, PROJECTS_HEADING)}
    assert {"gone", "broken", "locked"} <= set(rows)
    assert FOLDER_CANNOT_BE_OPENED_NOTE in rows["locked"]
    assert FOLDER_NOT_FOUND_NOTE in rows["gone"]
    assert "path" in rows["broken"]
    assert "depth" in rows["broken"]
    assert "\x1b" not in output


def test_config_stops_for_the_selected_project_when_it_has_a_problem(
    capsys: pytest.CaptureFixture[str], write_user_config: Callable[[dict[str, object]], Path]
) -> None:
    """Verify a problem in the project chosen with -p is still an error."""
    user_file = write_user_config({})
    with user_file.open("a") as handle:
        handle.write("[projects.broken]\ndepth = 0\n")

    with pytest.raises(cappa.Exit) as exit_info:
        invoke(obj=NeatFile, argv=["config", "-p", "broken"], deps=[configure_output])

    assert exit_info.value.code == 1


def test_config_with_no_projects_and_no_file_says_how_to_make_a_file_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Verify the way to make a settings file is printed one time, at the bottom."""
    monkeypatch.setattr(constants, "DEV_CONFIG_PATH", Path("/nonexistent/dev-config.toml"))

    output, _ = _run_config(["config"], capsys)

    assert output.count(CREATE_FILE_HINT) == 1
    assert output.count("neatfile config --create") == 1
    assert output.rstrip().endswith(CREATE_FILE_HINT)
