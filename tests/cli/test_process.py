"""Test process command."""

import shlex
from dataclasses import replace
from datetime import UTC, datetime

import cappa
import pytest
from cappa.base import invoke, parse

from neatfile.cli import (
    NO_DATE_FORMAT_MESSAGE,
    NO_PROJECT_MESSAGE,
    NeatFile,
    ProcessCommand,
    configure_output,
)
from neatfile.commands import NO_FILES_MESSAGE
from neatfile.config import RunOptions
from neatfile.option_values import parse_command_line
from tests.cli.conftest import run_cli

TODAY = datetime.now(tz=UTC).date().strftime("%Y-%m-%d")


@pytest.mark.parametrize(
    ("input_name", "extraargs", "setting_update", "msg"),
    [
        pytest.param(
            ".dotfile_test.txt",
            ["--project", "mock_jd_project"],
            {"ignore_dotfiles": True},
            NO_FILES_MESSAGE.format(command="process", searched=".dotfile_test.txt"),
            id="fail-no-files, ignore-dotfiles",
        ),
        pytest.param(
            "file.txt",
            ["--date-only"],
            {"date_format": ""},
            NO_DATE_FORMAT_MESSAGE.format(flag="--date-only"),
            id="fail-no-date-format, date-only",
        ),
        pytest.param(
            "file.txt",
            ["--date", "2025-02-03"],
            {"date_format": ""},
            NO_DATE_FORMAT_MESSAGE.format(flag="--date"),
            id="fail-no-date-format, date",
        ),
        pytest.param(
            "file.txt",
            [],
            {},
            NO_PROJECT_MESSAGE.format(command="process"),
            id="fail-no-project",
        ),
    ],
)
def test_process_failure_states(
    create_file,
    write_user_config,
    input_name,
    setting_update,
    extraargs,
    msg,
    debug,
    capsys,
):
    """Verify process command handles failure states correctly."""
    # Given: A test file exists
    filename = create_file(input_name)

    # Given: Command arguments and settings are configured
    args = ["process", *extraargs, str(filename), "-vv"]
    write_user_config(setting_update)

    # When: Invoking the clean command
    with pytest.raises(cappa.Exit) as e:
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: Command output and exit code are verified
    _, stderr = capsys.readouterr()
    # debug(output, "output")

    assert e.value.code == 1
    if msg:
        assert msg in stderr


def test_process_command_match(tmp_path, create_file, capsys):
    """Verify a file is renamed and moved into the folder its name matches."""
    # Given: A file that matches one folder
    file = create_file("the lazy $$$$ dog.txt")

    # When: Processing the file
    args = ["process", str(file), "--project", "mock_jd_project", "-v", "--date-format", ""]
    with pytest.raises(cappa.Exit) as e:
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: The cleaned file is in the matching folder
    assert e.value.code == 0
    assert capsys.readouterr().out == ("the lazy $$$$ dog.txt\tproject/40-49 dog/lazy-dog.txt\n")
    assert not file.exists()
    assert (tmp_path / "project" / "40-49 dog" / "lazy-dog.txt").exists()


@pytest.mark.parametrize(
    "flags",
    [
        pytest.param(
            [
                "--term", "koala", "--case", "upper", "--sep", "space", "--date-format", "%Y",
                "--date", "2024-01-05", "--date-fallback", "modified", "--overwrite",
            ],
            id="every-planning-flag",
        ),
        pytest.param(["--term", "koala", "--date-format", ""], id="empty-value"),
    ],
)  # fmt: skip
def test_choose_folder_command_repeats_the_planning_flags(create_file, capsys, flags):
    """Verify the suggested command for a tied file plans the file the way this run did."""
    file = create_file("no matches.txt")
    argv = ["process", str(file), "-p", "mock_jd_project", *flags]
    ran = parse(NeatFile, argv=argv, backend=parse_command_line)

    run_cli(argv)

    captured = capsys.readouterr()
    line = next(
        line for line in (captured.out + captured.err).splitlines() if "neatfile process" in line
    )
    words = shlex.split(line[line.index("neatfile process") :])
    suggested = parse(NeatFile, argv=words[1:], backend=parse_command_line)
    assert isinstance(suggested.command, ProcessCommand)
    assert isinstance(ran.command, ProcessCommand)
    assert suggested.project_name == ran.project_name
    assert suggested.command.setting_flags() == ran.command.setting_flags()
    # The suggested command names the file relative to the working folder
    assert replace(suggested.command.run_options(RunOptions()), files=()) == replace(
        ran.command.run_options(RunOptions()), files=()
    )
