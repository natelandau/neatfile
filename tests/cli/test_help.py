"""Test the help text."""

import re
import shlex
from dataclasses import replace
from pathlib import Path

import pytest
from cappa.arg import FinalArg
from cappa.base import collect
from rich.console import Console

from neatfile import constants
from neatfile.cli import COMMAND_HELP, HELP_OPTION, NeatFile, command_help_formatter, run
from neatfile.constants import DateFallback, Separator, TransformCase
from neatfile.views.help import ExampleResult

# The layout must not depend on where the home folder of the test run is
SETTINGS_PATH = Path("/home/ana/.config/neatfile/config.toml")
HELP_FORMATTER = replace(command_help_formatter(), settings_path=SETTINGS_PATH)
ROOT_COMMAND = collect(NeatFile, help=HELP_OPTION, completion=False, help_formatter=HELP_FORMATTER)
assert ROOT_COMMAND.subcommand is not None
COMMANDS = ROOT_COMMAND.subcommand.options


def _option_names(command) -> list[str]:
    """Return every spelling of every option a command accepts."""
    return [
        name
        for arg in command.all_arguments
        if isinstance(arg, FinalArg) and arg.is_option
        for name in arg.names()
    ]


def _print_help(command, *, width, formatter=HELP_FORMATTER) -> list[str]:
    """Return the lines a console of the given width shows for the help of a command."""
    console = Console(width=width)
    prog = "neatfile" if command is ROOT_COMMAND else f"neatfile {command.real_name()}"
    with console.capture() as capture:
        for part in formatter.long(command, prog):
            # Uncropped like the real help, so a line that is too wide shows
            console.print(part, crop=False, highlight=False)
    return capture.get().splitlines()


def test_no_arguments_prints_the_main_help(capsys):
    """Verify neatfile on its own shows the help, on standard output and without styling."""
    outputs = []
    for argv in ([], ["--help"]):
        with pytest.raises(SystemExit) as exit_info:
            run(argv)
        assert exit_info.value.code == 0
        outputs.append(capsys.readouterr())

    assert outputs[0] == outputs[1]
    assert outputs[0].out
    assert "\x1b" not in outputs[0].out
    assert not outputs[0].err


def test_main_help_fits_80_by_40():
    """Verify the main help fits one screen and lists every command and option."""
    lines = _print_help(ROOT_COMMAND, width=80)

    assert len(lines) <= 40
    first_words = {line.split()[0] for line in lines if line.strip()}
    assert set(COMMANDS) <= first_words
    assert all(option in " ".join(lines) for option in _option_names(ROOT_COMMAND))


@pytest.mark.parametrize(
    ("name", "without_effect"),
    [
        ("clean", set()),
        ("sort", set()),
        ("process", set()),
        ("undo", {"-p", "--project", "-v"}),
        ("history", {"-n", "--dry-run", "-p", "--project", "-v"}),
        ("tree", {"-n", "--dry-run"}),
        ("config", {"-v"}),
    ],
)
def test_command_help_lists_every_option(name, without_effect, capsys):
    """Verify each command's help lists exactly the options that have an effect on it."""
    constants.USER_CONFIG_PATH.write_text("this is not toml")

    with pytest.raises(SystemExit) as exit_info:
        run([name, "--help"])

    output = capsys.readouterr().out
    assert exit_info.value.code == 0
    option_columns = [line[:28] for line in output.splitlines() if line.startswith("  -")]
    listed = set(re.findall(r"(?<!\S)--?[\w-]+", " ".join(option_columns)))
    assert listed == set(_option_names(COMMANDS[name])) - without_effect


def test_clean_help_lists_every_choice():
    """Verify the help names each value the choice options accept."""
    words = set(re.findall(r"\w+", "\n".join(_print_help(COMMANDS["clean"], width=80))))

    for choices in (TransformCase, Separator, DateFallback):
        assert {choice.name.lower() for choice in choices} <= words


@pytest.mark.parametrize("width", [60, 80, 160])
@pytest.mark.parametrize("command", [ROOT_COMMAND, *COMMANDS.values()], ids=["main", *COMMANDS])
def test_help_fits_the_width(command, width):
    """Verify no line is too wide and each option keeps its explanation on its own line."""
    lines = _print_help(command, width=width)

    assert max(map(len, lines)) <= min(width, 100)
    option_lines = [line for line in lines if re.match(r"  -", line)]
    assert option_lines
    assert all(re.match(r"  -.*\S  +\S", line) for line in option_lines)


@pytest.mark.parametrize("command", [ROOT_COMMAND, COMMANDS["clean"]], ids=["main", "clean"])
def test_long_settings_path_stays_whole(command):
    """Verify a settings path wider than the help is on one line, so a person can copy it."""
    settings_path = Path("/volumes") / ("n" * 120) / "config.toml"

    lines = _print_help(
        command, width=80, formatter=replace(HELP_FORMATTER, settings_path=settings_path)
    )

    too_wide = [line for line in lines if len(line) > 80]
    assert len(too_wide) == 1
    assert str(settings_path) in too_wide[0]


def _example_result(name) -> ExampleResult:
    """Return what the help of a command says its example does."""
    result = COMMAND_HELP[name].result
    assert result is not None
    return result


def _run_example(name, *, folder, more=()) -> None:
    """Run the example in a command's help on a folder in place of the one it names."""
    _, *argv = shlex.split(COMMAND_HELP[name].example)
    argv = [str(folder) if word.startswith("~") else word for word in argv]
    with pytest.raises(SystemExit) as exit_info:
        run([*argv, *more])
    assert exit_info.value.code == 0


@pytest.fixture
def work_project(tmp_path, render_project_section):
    """Return the folder of a project named work, as the examples expect."""
    folder = tmp_path / "work"
    for name in ("Admin/Insurance", "Finance/Budgets", "Finance/Invoices"):
        (folder / name).mkdir(parents=True)
    with constants.DEV_CONFIG_PATH.open("a") as config_file:
        config_file.write(render_project_section("work", path=folder, settings={}))
    return folder


def test_clean_and_undo_examples_are_true(tmp_path):
    """Verify the clean example gives the name it shows, and undo puts the old one back."""
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    cleaned, restored = _example_result("clean"), _example_result("undo")
    (downloads / cleaned.before).touch()

    _run_example("clean", folder=downloads)
    assert [path.name for path in downloads.iterdir()] == [cleaned.after]
    assert (restored.before, restored.after) == (cleaned.after, cleaned.before)

    _run_example("undo", folder=downloads, more=["--yes"])
    assert [path.name for path in downloads.iterdir()] == [restored.after]


@pytest.mark.parametrize("name", ["sort", "process"])
def test_project_examples_are_true(name, tmp_path, work_project):
    """Verify the sort and process examples file the file where they say."""
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    result = _example_result(name)
    (downloads / result.before).touch()

    _run_example(name, folder=downloads)

    moved = [path for path in work_project.rglob("*") if path.is_file()]
    assert [str(path.relative_to(work_project.parent)) for path in moved] == [result.after]
