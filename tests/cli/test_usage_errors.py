"""Test the messages for command lines and settings that neatfile cannot use."""

import itertools
import json
import re
import shlex
from dataclasses import replace

import pytest
from cappa.base import parse

from neatfile import constants
from neatfile.cli import DATE_EXAMPLE, NeatFile, ProcessCommand, run
from neatfile.option_values import DEPTH_HELP, parse_command_line
from neatfile.usage_errors import (
    CONFIRM_REMOVED_MESSAGE,
    EMPTY_FILE_NAME_MESSAGE,
    FORCE_REMOVED_MESSAGE,
    NEEDS_VALUE_MESSAGE,
)
from neatfile.views.messages import (
    DID_YOU_MEAN,
    FIX_FILE_HELP,
    NO_FILES_CHANGED_MESSAGE,
)
from neatfile.views.text import UNICODE_SYMBOLS

FAILURE_SYMBOL = UNICODE_SYMBOLS.failure
CLEAN_ARGS = ["--separator", "DASH", "--date-format", ""]


@pytest.mark.parametrize(
    ("flag", "message"),
    [
        ("--force", FORCE_REMOVED_MESSAGE),
        ("--confirm", CONFIRM_REMOVED_MESSAGE),
        ("--confirm=yes", CONFIRM_REMOVED_MESSAGE),
        ("-c", CONFIRM_REMOVED_MESSAGE),
        ("-cn", CONFIRM_REMOVED_MESSAGE),
        ("-nc", CONFIRM_REMOVED_MESSAGE),
    ],
)
@pytest.mark.parametrize("command", ["clean", "sort", "process"])
def test_removed_flag_explains_itself(flag, message, command, create_file, capsys):
    """Verify a removed flag stops the run before any file changes, with only its message."""
    file = create_file("foo bar.txt")

    with pytest.raises(SystemExit) as exit_info:
        run([command, str(file), flag, *CLEAN_ARGS])

    captured = capsys.readouterr()
    assert exit_info.value.code == 2
    assert not captured.out
    assert message in " ".join(captured.err.split())
    assert file.exists()


def test_removed_flag_on_undo(capsys):
    """Verify `undo --force` points to `--yes`."""
    with pytest.raises(SystemExit) as exit_info:
        run(["undo", "--force"])

    assert exit_info.value.code == 2
    assert FORCE_REMOVED_MESSAGE in capsys.readouterr().err


def _run_and_fail(argv, capsys) -> tuple[str | int | None, str]:
    """Run neatfile, expect it to stop, and return the exit code and standard error on one line."""
    with pytest.raises(SystemExit) as exit_info:
        run(argv)
    captured = capsys.readouterr()
    assert not captured.out
    return exit_info.value.code, " ".join(captured.err.split())


@pytest.mark.parametrize(
    ("argv", "code", "suggestion"),
    [
        (["cleanx", "x"], 2, "clean"),
        (["histor"], 2, "history"),
        (["clean", "--case", "lowr", "x"], 2, "lower"),
        (["clean", "--date-fallback", "create", "x"], 2, "created"),
        (["clean", "--sepp", "dash", "x"], 2, "--sep"),
        (["undo", "--yess"], 2, "--yes"),
        (["tree", "--projectt", "x"], 2, "--project"),
        (["history", "--dryrun"], 2, "--dry-run"),
        (["config", "--creat"], 2, "--create"),
        (["config", "create"], 2, "--create"),
        (["sort", "-p", "mock_jd_projectt", "x"], 1, "mock_jd_project"),
        (["clean", "--case", "qqqq", "x"], 2, None),
        (["clean", "--helpp"], 2, "--help"),
        (["qqqq"], 2, None),
        (["sort", "--sepp", "x"], 2, None),
        (["undo", "--sepp"], 2, None),
        (["config", "--sepp"], 2, None),
        (["clean", "--qqqq", "x"], 2, None),
        (["tree", "-p", "qqqq"], 1, None),
    ],
)
def test_error_suggests_the_closest_match(argv, code, suggestion, capsys):
    """Verify a misspelling gets the closest match, and nonsense gets none."""
    exit_code, error = _run_and_fail(argv, capsys)

    assert exit_code == code
    if suggestion is None:
        assert DID_YOU_MEAN.partition("{match}")[0].strip() not in error
    else:
        assert DID_YOU_MEAN.format(match=suggestion).strip() in error


@pytest.mark.parametrize(
    ("argv", "named"),
    [
        (["clean"], "clean"),
        (["clean", "--date"], "--date"),
        (["clean", "--depth", "two", "x"], "two"),
        (["undo", "extra"], "extra"),
        (["clean", "one", "-n", "two"], "two"),
        (["-n"], "neatfile --help"),
        (["bad\x1b[2Jname"], "[2Jname"),
    ],
)
def test_wrong_usage_says_what_is_wrong(argv, named, capsys):
    """Verify every other usage error names the problem, exits with 2, and prints it safely."""
    exit_code, error = _run_and_fail(argv, capsys)

    assert exit_code == 2
    assert named in error
    assert "\x1b" not in error
    assert "[-p" not in error, "cappa's own usage block is shown"


@pytest.mark.parametrize("command", ["sort", "process"])
def test_missing_project_lists_projects(command, create_file, capsys):
    """Verify a run without a project names every project and leaves the file alone."""
    file = create_file("foo.txt")

    exit_code, error = _run_and_fail([command, str(file)], capsys)

    assert exit_code == 1
    assert "mock_folder_project" in error
    assert "mock_jd_project" in error
    assert file.exists()


def test_missing_project_offers_the_only_one(tmp_path, render_project_section, capsys):
    """Verify the command to try is complete when just one project exists, spaces included."""
    constants.DEV_CONFIG_PATH.write_text(
        render_project_section('"my work"', path=tmp_path, settings={})
    )

    exit_code, error = _run_and_fail(["sort", "in box"], capsys)

    assert exit_code == 1
    assert "neatfile sort -p 'my work' 'in box'" in error


def test_missing_project_command_keeps_the_planning_flags(tmp_path, render_project_section, capsys):
    """Verify the command to try plans the file the way the run that was asked for would."""
    constants.DEV_CONFIG_PATH.write_text(render_project_section("work", path=tmp_path, settings={}))
    argv = ["process", "-n", "--term", "koala", "--case", "upper", "--date-format", "", "in box"]

    _, error = _run_and_fail(argv, capsys)

    tried = shlex.split(error[error.index("neatfile process") :].split(" Your projects")[0])
    asked = parse(NeatFile, argv=argv, backend=parse_command_line)
    suggested = parse(NeatFile, argv=tried[1:], backend=parse_command_line)
    assert isinstance(suggested.command, ProcessCommand)
    assert suggested.project_name == "work"
    assert suggested.dryrun == asked.dryrun
    assert suggested.command == replace(asked.command, files=suggested.command.files)
    assert [path.name for path in suggested.command.files] == ["in box"]


@pytest.mark.parametrize("argv", [["sort", "x"], ["tree"], ["sort", "-p", "work", "x"]])
def test_no_projects_says_how_to_add_one(argv, capsys):
    """Verify someone without projects learns where a project goes."""
    constants.DEV_CONFIG_PATH.write_text("")

    exit_code, error = _run_and_fail(argv, capsys)

    assert exit_code == 1
    assert "[projects.work]" in error
    assert constants.USER_CONFIG_PATH.name in error


def test_all_invalid_settings_print_together(
    create_file, write_user_config, monkeypatch, tmp_path, capsys
):
    """Verify one block shows every bad setting once with its value and source, and no good one."""
    file = create_file("foo bar.txt")
    write_user_config({"separator": "underscor", "strip_stopwords": "yes", "date_first": "day"})
    monkeypatch.setenv("NEATFILE_TRANSFORM_CASE", "lowr")
    constants.DEV_CONFIG_PATH.write_text(
        f'[projects.work]\npath = {json.dumps(str(tmp_path))}\ninsert_location = "middle"\n'
    )

    exit_code, error = _run_and_fail(["process", "-p", "work", str(file)], capsys)

    assert exit_code == 1
    for shown in (
        "separator",
        "strip_stopwords",
        "NEATFILE_TRANSFORM_CASE",
        "projects.work.insert_location",
        '"underscor"',
        '"lowr"',
        '"middle"',
        "underscore",
        constants.USER_CONFIG_PATH.name,
        constants.DEV_CONFIG_PATH.name,
    ):
        assert len(re.findall(rf"(?<!\w){re.escape(shown)}(?!\w)", error)) == 1, shown
    assert "date_first" not in error
    assert error.count(FAILURE_SYMBOL) == 1
    assert error.startswith(f"{FAILURE_SYMBOL} 4 ")
    assert error.count(NO_FILES_CHANGED_MESSAGE) == 1
    assert file.exists()


@pytest.mark.parametrize(
    ("toml", "argv", "suggestion"),
    [
        ('separatr = "dash"', ["clean"], "separator"),
        (
            '[projects.work]\npath = "/tmp"\ntransfrom_case = "lower"',
            ["clean", "-p", "work"],
            "transform_case",
        ),
        ('[project.work]\npath = "/tmp"', ["clean"], "projects"),
    ],
)
def test_misspelled_setting_name_warns_and_continues(toml, argv, suggestion, create_file, capsys):
    """Verify a typo in a setting's name is reported once on standard error, and the run goes on."""
    constants.USER_CONFIG_PATH.write_text(toml)
    file = create_file("foo  bar.txt")

    with pytest.raises(SystemExit) as exit_info:
        run([*argv, str(file)])

    captured = capsys.readouterr()
    error = " ".join(captured.err.split())
    assert exit_info.value.code == 0
    assert not file.exists()
    assert len(captured.out.splitlines()) == 1
    assert error.count(DID_YOU_MEAN.format(match=suggestion).strip()) == 1
    assert constants.USER_CONFIG_PATH.name in error
    assert suggestion not in captured.out


def test_misspelled_setting_name_joins_the_invalid_settings(write_user_config, capsys):
    """Verify a run that must stop lists the misspelled name with the bad values."""
    write_user_config({"separatr": "dash", "split_words": "yes"})

    exit_code, error = _run_and_fail(["clean", "x"], capsys)

    assert exit_code == 1
    assert error.startswith(f"{FAILURE_SYMBOL} 2 ")
    assert error.count("separatr ") == 1
    assert "split_words" in error


@pytest.mark.parametrize(
    ("argv", "changes_files"), [(["sort", "-p", "work", "x"], True), (["tree"], False)]
)
def test_broken_settings_file_names_the_place(argv, changes_files, capsys):
    """Verify a syntax error keeps its line, says what to do, and is not blamed on the project."""
    constants.USER_CONFIG_PATH.write_text('separator = "dash"\nsplit_words = \n')

    exit_code, error = _run_and_fail(argv, capsys)

    assert exit_code == 1
    assert "line 2, column" in error
    assert FIX_FILE_HELP in error
    assert (NO_FILES_CHANGED_MESSAGE in error) is changes_files
    assert "project" not in error


@pytest.mark.parametrize("name", ["", "  "])
@pytest.mark.parametrize("command", ["clean", "sort", "process"])
def test_empty_file_name_is_an_error(command, name, create_file, monkeypatch, capsys):
    """Verify an empty name never stands for the current folder, and stops the valid files too."""
    file = create_file("foo  bar.txt")
    monkeypatch.chdir(file.parent)

    exit_code, error = _run_and_fail([command, "-p", "mock_jd_project", str(file), name], capsys)

    assert exit_code == 2
    assert EMPTY_FILE_NAME_MESSAGE in error
    assert file.exists()


@pytest.mark.parametrize(
    ("option", "form"),
    [
        *itertools.product(
            ["--project", "-p", "--date", "-d", "--case", "--sep", "--date-fallback", "--depth"],
            ["separate", "joined"],
        ),
        ("-d", "after a flag"),
    ],
)
def test_empty_option_value_is_an_error(option, form, create_file, capsys):
    """Verify an empty value is reported, and never replaced by the word after it."""
    file = create_file("foo  bar.txt")
    empty = {
        "separate": [option, ""],
        "joined": [f"{option}="],
        "after a flag": [f"-n{option.removeprefix('-')}="],
    }[form]

    exit_code, error = _run_and_fail(["clean", *empty, str(file)], capsys)

    assert exit_code == 2
    assert NEEDS_VALUE_MESSAGE.format(option="").strip() in error
    assert option in error
    assert file.exists()


def test_empty_term_is_an_error(create_file, capsys):
    """Verify an empty word to match folders with is reported."""
    file = create_file("foo.txt")

    exit_code, error = _run_and_fail(
        ["sort", "-p", "mock_jd_project", str(file), "-t", "fox", "--term", ""], capsys
    )

    assert exit_code == 2
    assert "--term" in error
    assert file.exists()


def test_empty_date_format_turns_dates_off(create_file, write_user_config):
    """Verify an empty format still overrides the configured one, in both ways to write it."""
    write_user_config({"date_format": "%Y"})
    for number, option in enumerate((["--date-format", ""], ["--date-format="])):
        file = create_file(f"foo  bar {number}.txt")
        with pytest.raises(SystemExit) as exit_info:
            run(["clean", *option, str(file)])
        assert exit_info.value.code == 0
        assert (file.parent / f"foo bar {number}.txt").exists()


@pytest.mark.parametrize("value", ["0", "-1"])
def test_depth_that_finds_nothing_is_an_error(value, create_file, capsys):
    """Verify a depth below the folder itself is reported with the accepted range."""
    file = create_file("foo  bar.txt")

    exit_code, error = _run_and_fail(["clean", "--depth", value, str(file)], capsys)

    assert exit_code == 2
    assert DEPTH_HELP in error
    assert file.exists()


@pytest.mark.parametrize("command", ["clean", "process"])
def test_invalid_date_is_an_error(command, create_file, capsys):
    """Verify a date neatfile cannot read stops the run and shows one that it can."""
    file = create_file("foo  bar.txt")

    exit_code, error = _run_and_fail(
        [command, "-p", "mock_jd_project", "-d", "garbage", str(file)], capsys
    )

    assert exit_code == 2
    assert "garbage" in error
    assert DATE_EXAMPLE in error
    assert file.exists()


def test_more_than_two_verbose_flags_act_as_two(create_file, capsys):
    """Verify `-vvv` prints the same as `-vv`."""
    file = create_file("foo  bar.txt")
    outputs = []
    for flag in ("-vv", "-vvv", "-vvvvv"):
        with pytest.raises(SystemExit) as exit_info:
            run(["clean", "-n", flag, str(file)])
        assert exit_info.value.code == 0
        captured = capsys.readouterr()
        # Each step ends with the time since the start
        outputs.append((captured.out, re.sub(r"\s*\[\+[\d.]+s\]", "", captured.err)))

    assert outputs[0] == outputs[1] == outputs[2]
    assert outputs[0][1]


def test_missing_project_folder_names_the_setting(tmp_path, monkeypatch, capsys):
    """Verify a project whose folder is gone is found by its section, with paths under home short."""
    monkeypatch.setenv("HOME", str(tmp_path))
    constants.USER_CONFIG_PATH.write_text('[projects.work]\npath = "~/gone"\n')

    exit_code, error = _run_and_fail(["sort", "-p", "work", "x"], capsys)

    assert exit_code == 1
    assert "~/gone" in error
    assert "[projects.work]" in error
    assert "~/config_files/config.toml" in error
