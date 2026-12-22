"""Test the clean command."""

import io
import os
import sys
from datetime import datetime

import cappa
import pytest
from cappa.base import invoke

from neatfile import constants
from neatfile.approval import CLOSED_WITHOUT_CHANGES_MESSAGE, CONFIRMATION_NO_INPUT_MESSAGE
from neatfile.cli import NeatFile, configure_output
from neatfile.commands import NO_FILES_MESSAGE
from neatfile.config import NO_DATE_FORMAT_MESSAGE
from neatfile.features import journal_path, read_journal
from tests.cli.conftest import run_cli
from tests.metadata_files import pdf_with_creation_date

# Use local time to match how the `clean` command stamps filenames.
# UTC would disagree with the app during the evening US window, when
# UTC has rolled over to tomorrow but local time hasn't.
TODAY = datetime.now().astimezone().date().strftime("%Y-%m-%d")


@pytest.mark.parametrize(
    ("input_name", "output_name", "extraargs", "setting_update"),
    [
        pytest.param(
            "space separated words.txt",
            "",
            ["--date-format", ""],
            {},
            id="no-changes, ignore-case",
        ),
        pytest.param(
            "dot.separated.words.txt",
            f"{TODAY}-dot-separated-words.txt",
            ["--date-format", "%Y-%m-%d"],
            {"separator": "dash"},
            id="dash-separator, date-format",
        ),
        pytest.param(
            "dot.separated.words.txt",
            f"dot-separated-words-{TODAY}.txt",
            [],
            {"separator": "dash", "insert_location": "after", "date_format": "%Y-%m-%d"},
            id="dash-separator, keep-date, insert-after",
        ),
        pytest.param(
            "dot.separated.words.txt",
            f"{TODAY}-dot-separated-words.txt",
            ["--dry-run"],
            {"separator": "dash", "date_format": "%Y-%m-%d"},
            id="dash-separator, keep-date, dry-run",
        ),
        pytest.param(
            "the $#@BAR(#FOO)*&^.txt",
            "BAR.FOO.txt",
            ["--date-format", ""],
            {"separator": "period"},
            id="special-characters, strip-stopwords",
        ),
        pytest.param(
            "the $#@BAR(#FOO)*&^.txt",
            f"{TODAY} the $#@BAR(#FOO)&^.txt",
            ["--date-only"],
            {"separator": "ignore", "strip_stopwords": True, "date_format": "%Y-%m-%d"},
            id="date-only, ignore-separator",
        ),
        pytest.param(
            ".dotfile_test.txt",
            "",
            ["--date-format", ""],
            {"ignore_dotfiles": False},
            id="pass-dotfiles",
        ),
        pytest.param(
            "the file.txt",
            "",
            ["--date-format", ""],
            {"strip_stopwords": False},
            id="pass-stopwords",
        ),
        pytest.param(
            "FooBar.txt",
            "Foo_Bar.txt",
            ["--date-format", ""],
            {"split_words": True},
            id="split-words",
        ),
        pytest.param(
            "FooBar.txt",
            "",
            ["--date-format", ""],
            {"split_words": False},
            id="split-words-disabled",
        ),
        pytest.param(
            "café menü.pdf",
            "",
            ["--date-format", ""],
            {},
            id="non-ascii-letters",
        ),
        pytest.param(
            "big_archive.TAR.GZ",
            "big archive.tar.gz",
            ["--date-format", ""],
            {"separator": "space"},
            id="compound-extension",
        ),
        pytest.param(
            "Big Report.PDF",
            "Big Report.pdf",
            ["--date-format", ""],
            {},
            id="case-only-rename",
        ),
        pytest.param(
            "Foo&Bar.txt",
            "FOO_BAR.txt",
            ["--date-format", "", "--case", "upper"],
            {},
            id="cli-transform-case",
        ),
        pytest.param(
            "Foo Bar.txt",
            "Foo.Bar.txt",
            ["--date-format", "", "--separator", "PERIOD"],
            {},
            id="cli-separator",
        ),
        pytest.param(
            "2025-04-21 Foo Bar.txt",
            "20250421 Foo Bar.txt",
            ["--date-format", "%Y%m%d"],
            {},
            id="cli-date-format",
        ),
        pytest.param(
            "Foo Bar.txt",
            "20240329 Foo Bar.txt",
            ["--date", "2024-03-29", "--date-format", "%Y%m%d"],
            {},
            id="cli-date",
        ),
        pytest.param(
            "040325 Foo Bar.txt",
            "2025-03-04 Foo Bar.txt",
            ["-vv"],
            {"date_first": "day", "date_format": "%Y-%m-%d", "short_digit_dates": True},
            id="eu-ambiguous",
        ),
        pytest.param(
            "040325 Foo Bar.txt",
            "2025-04-03 Foo Bar.txt",
            ["-vv"],
            {"date_first": "month", "date_format": "%Y-%m-%d", "short_digit_dates": True},
            id="us-ambiguous",
        ),
        pytest.param(
            "040325 Foo Bar.txt",
            "2004-03-25 Foo Bar.txt",
            ["-vv"],
            {"date_first": "year", "date_format": "%Y-%m-%d", "short_digit_dates": True},
            id="jp-ambiguous",
        ),
    ],
)
def test_clean_single_file(
    create_file, write_user_config, input_name, output_name, setting_update, extraargs, capsys
):
    """Verify a cleaned file gets its new name on disk and one line in script output."""
    # Given: A file and settings
    filename = create_file(input_name)
    write_user_config(setting_update)

    # When: Cleaning the file
    with pytest.raises(cappa.Exit) as e:
        invoke(obj=NeatFile, argv=["clean", *extraargs, str(filename)], deps=[configure_output])

    # Then: Standard output has the old and new path and nothing else
    assert e.value.code == 0
    expected_output = f"{input_name}\t{output_name}\n" if output_name else ""
    assert capsys.readouterr().out == expected_output
    # Compare against listed names so case-only renames are detected on case-insensitive filesystems
    on_disk = {path.name for path in filename.parent.iterdir()}
    was_renamed = bool(output_name) and "--dry-run" not in extraargs
    assert (filename.name in on_disk) is not was_renamed
    assert (output_name in on_disk) is was_renamed


@pytest.mark.parametrize(
    ("input_name", "extraargs", "setting_update", "msg"),
    [
        pytest.param(
            ".dotfile_test.txt",
            [],
            {"ignore_dotfiles": True},
            NO_FILES_MESSAGE.format(command="clean", searched=".dotfile_test.txt"),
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
            ["--sep", "asdfsdf"],
            {},
            "",
            id="fail-invalid-cli-separator",
        ),
        pytest.param(
            "file.txt",
            ["--case", "asdfsdf"],
            {},
            "",
            id="fail-invalid-cli-case",
        ),
    ],
)
def test_clean_failure_states(
    create_file,
    write_user_config,
    input_name,
    setting_update,
    extraargs,
    msg,
    debug,
    capsys,
):
    """Verify clean command handles failure states correctly."""
    # Given: A test file exists
    filename = create_file(input_name)

    # Given: Command arguments and settings are configured
    args = ["clean", *extraargs, str(filename)]
    write_user_config(setting_update)

    # When: Invoking the clean command
    with pytest.raises(cappa.Exit) as e:
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: Command output and exit code are verified
    _, stderr = capsys.readouterr()
    # debug(stdout, "stdout")
    # debug(stderr, "stderr")

    assert isinstance(e.value.code, int)
    assert e.value.code > 0
    if msg:
        assert msg in stderr


def test_clean_multiple_files(create_file, write_user_config, capsys, debug):
    """Verify clean command processes multiple files correctly."""
    # Given: Multiple test files exist
    filenames = [
        ".dotfile_test.txt",
        f"{TODAY}-date.txt",
        "New File.txt",
    ]
    files = [str(create_file(f)) for f in filenames]

    # Given: Command arguments and settings are configured
    args = ["clean", "-v", *files]
    write_user_config({"separator": "dash", "date_format": "%Y-%m-%d"})

    # When: Invoking the clean command
    with pytest.raises(cappa.Exit):
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: Command output is verified
    captured = capsys.readouterr()
    assert ".dotfile_test.txt" in captured.err
    assert captured.out == f"New File.txt\t{TODAY}-New-File.txt\n"


def test_overwrite_file(create_file):
    """Verify clean command overwrites existing files when --overwrite flag is used."""
    # Given: Two test files exist - one to clean and one to be overwritten
    new = create_file("file#$%.txt", content="foo bar baz")
    original = create_file("file.txt", content="to be overwritten")

    # Given: Command arguments configured with overwrite flag
    args = ["clean", "-v", "--date-format", "", "--overwrite", str(new)]

    # When: Invoking the clean command
    with pytest.raises(cappa.Exit):
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: The new content replaces the old, with no backup
    assert not list(new.parent.glob("*.bak"))
    assert not new.exists()
    assert original.read_text() == "foo bar baz"


def test_unique_filename_first(create_file, tmp_path):
    """Verify unique filename command works."""
    # Given: A test file exists
    original = create_file("file.txt")
    second = create_file("the file.txt")

    # Given: Command arguments include unique flag
    args = ["clean", "-v", "--date-format", "", str(second)]

    # When: Invoking the clean command
    with pytest.raises(cappa.Exit):
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: The replaced file is kept as a backup
    backup_file = None
    for file in tmp_path.iterdir():
        if file.name.endswith(".bak"):
            backup_file = file
            break

    assert backup_file is not None
    assert backup_file.exists()
    assert original.exists()
    assert not second.exists()


def test_unique_filename_directory(create_file, tmp_path):
    """Verify unique filename command works."""
    # Given: A test file exists
    directory = tmp_path / "directory"
    directory.mkdir()
    second = create_file("the directory")

    # Given: Command arguments include unique flag
    args = ["clean", "-v", "--date-format", "", str(second)]

    # When: Invoking the clean command
    with pytest.raises(cappa.Exit):
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    backup_dir = next((path for path in tmp_path.iterdir() if path.name.endswith(".bak")), None)

    # Then: The replaced folder is kept as a backup
    assert backup_dir is not None
    assert backup_dir.exists()
    assert backup_dir.is_dir()
    assert directory.exists()
    assert directory.is_file()
    assert not second.exists()


@pytest.mark.parametrize(
    ("overwrite_existing", "expect_backup"),
    [
        pytest.param(False, True, id="backup-by-default"),
        pytest.param(True, False, id="overwrite-from-config"),
    ],
)
def test_overwrite_existing_setting_controls_backup(
    create_file, write_user_config, capsys, overwrite_existing, expect_backup
):
    """Verify the overwrite_existing config value decides whether a clobbered file is backed up."""
    # Given: A file whose cleaned name already exists
    original = create_file("file#$%.txt")
    create_file("file.txt", content="keep me")
    write_user_config({"overwrite_existing": overwrite_existing})

    # When: Cleaning without the --overwrite flag
    args = ["clean", "--date-format", "", str(original)]
    with pytest.raises(cappa.Exit):
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: A backup exists only when overwriting is off
    backups = list(original.parent.glob("*.bak"))
    assert bool(backups) is expect_backup
    assert not original.exists()


def test_cli_flag_overrides_project_value(create_file):
    """Verify a CLI flag wins over the same setting in the selected project."""
    # Given: A project that sets the dash separator
    file = create_file("foo bar.txt")

    # When: Cleaning with a different separator on the command line
    args = ["clean", "-p", "mock_jd_project", "--sep", "underscore", str(file)]
    with pytest.raises(cappa.Exit) as e:
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: The file uses the separator from the flag
    assert e.value.code == 0
    assert (file.parent / "foo_bar.txt").exists()


def test_invalid_env_value_exits_with_error(create_file, capsys, monkeypatch):
    """Verify an invalid environment value stops the run with a message naming the variable."""
    # Given: An environment variable with a separator that does not exist
    monkeypatch.setenv("NEATFILE_SEPARATOR", "bogus")
    file = create_file("foo bar.txt")

    # When: Cleaning a file
    with pytest.raises(cappa.Exit) as e:
        invoke(obj=NeatFile, argv=["clean", str(file)], deps=[configure_output])

    # Then: The run fails with the variable name and the allowed values, and the file is untouched
    stderr = capsys.readouterr().err.replace("\n", " ")
    assert e.value.code == 1
    assert "NEATFILE_SEPARATOR" in stderr
    assert "dash" in stderr
    assert file.exists()


@pytest.mark.parametrize(
    ("verbosity_args", "shows_steps"),
    [
        pytest.param([], False, id="default"),
        pytest.param(["-v"], False, id="verbose"),
        pytest.param(["-vv"], True, id="very-verbose"),
    ],
)
def test_clean_shows_cleaning_steps_at_very_verbose(
    create_file, capsys, verbosity_args: list[str], shows_steps: bool
) -> None:
    """Verify each cleaning step is printed with -vv so users can tune their settings."""
    filename = create_file("The Report.txt")
    args = ["clean", "--dry-run", "--date-format", "", *verbosity_args, str(filename)]

    with pytest.raises(cappa.Exit):
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    captured = capsys.readouterr()
    assert ("CLEAN (strip stopwords)" in captured.out + captured.err) is shows_steps


def test_date_fallback_flag_uses_modified_date(create_file):
    """Verify --date-fallback modified names an undated file by its modification time."""
    # Given: An undated file last modified on 2020-01-02
    file = create_file("notes.txt")
    modified = datetime(2020, 1, 2, 12, 0).astimezone().timestamp()
    os.utime(file, times=(modified, modified))

    # When: Cleaning with the modified-date fallback
    args = ["clean", "--date-format", "%Y-%m-%d", "--date-fallback", "modified", str(file)]
    with pytest.raises(cappa.Exit) as e:
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: The name carries the modification date
    assert e.value.code == 0
    assert (file.parent / "2020-01-02_notes.txt").exists()


@pytest.mark.parametrize(
    ("filename", "extra_args", "expected_name"),
    [
        pytest.param(
            "invoice.pdf", [], "2023-09-04_invoice.pdf", id="metadata names an undated file"
        ),
        pytest.param(
            "invoice 2021-05-06.pdf",
            [],
            "2021-05-06 invoice.pdf",
            id="filename date beats metadata",
        ),
        pytest.param(
            "invoice.pdf",
            ["--date", "2022-01-01"],
            "2022-01-01_invoice.pdf",
            id="--date beats metadata",
        ),
    ],
)
def test_clean_uses_metadata_date_after_name_and_override(
    tmp_path, filename, extra_args, expected_name
):
    """Verify a PDF's creation date names it only when --date and the filename give no date."""
    # Given: A PDF created on 2023-09-04
    file = tmp_path / filename
    file.write_bytes(pdf_with_creation_date("D:20230904120000"))

    # When: Cleaning with a date format
    args = ["clean", "--date-format", "%Y-%m-%d", *extra_args, str(file)]
    with pytest.raises(cappa.Exit) as e:
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: The name carries the highest-priority date
    assert e.value.code == 0
    assert (tmp_path / expected_name).exists()


CLEAN_ARGS = ["--separator", "dash", "--date-format", ""]


@pytest.mark.parametrize("dry_run_args", [[], ["--dry-run"]], ids=["real", "dry-run"])
def test_script_output_has_one_line_per_changed_file(create_file, capsys, dry_run_args):
    """Verify stdout holds only the changed files while every message goes to stderr."""
    # Given: Two files that change, one that does not, and one that is missing
    names = ["foo bar.txt", "baz qux.txt", "clean.txt"]
    files = [str(create_file(name)) for name in names]
    missing = "missing file.txt"

    # When: Cleaning them while stdout is not a terminal, with the most detail
    code = run_cli(["clean", *files, missing, *CLEAN_ARGS, *dry_run_args, "-vv"])

    # Then: Stdout has one line per change, and stderr names the missing file but no changed tree
    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == "baz qux.txt\tbaz-qux.txt\nfoo bar.txt\tfoo-bar.txt\n"
    assert missing in captured.err


@pytest.mark.parametrize("dry_run_args", [[], ["--dry-run"]], ids=["real", "dry-run"])
def test_terminal_output_goes_to_stdout(create_file, capsys, use_terminal, dry_run_args):
    """Verify a person at a terminal gets the whole report on stdout, not script lines."""
    use_terminal()
    file = create_file("foo bar.txt")

    code = run_cli(["clean", str(file), "missing.txt", *CLEAN_ARGS, *dry_run_args, "--yes"])

    captured = capsys.readouterr()
    assert code == 1
    assert not captured.err
    assert "\t" not in captured.out
    assert "foo-bar.txt" in captured.out
    assert "missing.txt" in captured.out


def test_failed_move_exits_1(create_file, capsys, mocker):
    """Verify a file that cannot move is reported and changes the exit code."""
    file = create_file("foo bar.txt")
    mocker.patch(
        "neatfile.features.applying.move_file",
        side_effect=PermissionError(13, "Permission denied"),
    )

    code = run_cli(["clean", str(file), *CLEAN_ARGS])

    captured = capsys.readouterr()
    assert code == 1
    assert not captured.out
    assert file.name in captured.err
    assert "permission denied" in captured.err
    assert file.exists()


def test_missing_path_does_not_stop_the_run(create_file, capsys):
    """Verify the files that exist are renamed when another path does not."""
    file = create_file("foo bar.txt")

    code = run_cli(["clean", "nope.txt", str(file), *CLEAN_ARGS])

    assert code == 1
    assert file.with_name("foo-bar.txt").exists()
    assert "nope.txt" in capsys.readouterr().err


def test_path_in_a_locked_folder_does_not_stop_the_run(tmp_path, create_file, capsys):
    """Verify the other files are renamed when a path cannot be checked, and the reason is shown."""
    file = create_file("foo bar.txt")
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0)

    try:
        code = run_cli(["clean", str(locked / "secret.txt"), str(file), *CLEAN_ARGS])
    finally:
        locked.chmod(0o700)

    assert code == 1
    assert file.with_name("foo-bar.txt").exists()
    assert "Permission denied" in capsys.readouterr().err


@pytest.mark.parametrize("dry_run_args", [[], ["--dry-run"]], ids=["real", "dry-run"])
def test_file_named_in_two_letter_cases_is_planned_once(
    tmp_path, case_blind_folder, capsys, dry_run_args
):
    """Verify a file reached through a folder and again in another letter case is cleaned once."""
    (case_blind_folder / "foo bar.txt").write_text("content")
    other_case = tmp_path / "docs"

    code = run_cli(
        [
            "clean",
            "--yes",
            str(other_case),
            str(other_case / "FOO BAR.txt"),
            *CLEAN_ARGS,
            *dry_run_args,
        ]
    )

    output = capsys.readouterr()
    assert code == 0
    assert "not found" not in output.err
    assert "foo-bar-2" not in output.out + output.err
    expected = ["foo bar.txt"] if dry_run_args else ["foo-bar.txt"]
    assert sorted(path.name for path in case_blind_folder.iterdir()) == expected


def test_two_files_with_one_name_are_both_kept(create_file):
    """Verify two files that clean to one name both keep their content, with no backup."""
    first = create_file("foo bar.txt", content="first")
    second = create_file("foo&bar.txt", content="second")

    code = run_cli(["clean", str(first), str(second), *CLEAN_ARGS])

    assert code == 0
    contents = {path.name: path.read_text() for path in first.parent.glob("foo*")}
    assert contents == {"foo-bar.txt": "first", "foo-bar-2.txt": "second"}


def test_name_the_terminal_cannot_encode_does_not_stop_the_report(
    create_file, monkeypatch, use_terminal
):
    """Verify a terminal without Unicode still gets the report after the file moved."""
    # Given: A terminal that prints only ASCII
    use_terminal()
    buffer = io.BytesIO()
    monkeypatch.setattr("sys.stdout", io.TextIOWrapper(buffer, encoding="ascii"))
    file = create_file("note\u00e9 bar.txt")

    # When: Cleaning a file whose name is not ASCII
    code = run_cli(["clean", str(file), *CLEAN_ARGS, "--yes"])

    # Then: The file moved, is recorded, and the report printed
    sys.stdout.flush()
    assert code == 0
    assert len(read_journal(journal_path()).entries) == 1
    assert b"bar.txt" in buffer.getvalue()


def test_very_verbose_steps_replace_control_characters(create_file, capsys):
    """Verify a name with an escape sequence cannot reach the terminal through the internal steps."""
    file = create_file("The \x1b[2J Report.txt")
    ignored = create_file(".hidden\x1b[2J.txt")

    run_cli(["clean", str(file), str(ignored), "--date-format", "", "-vv"])

    assert "\x1b" not in capsys.readouterr().err
    assert not file.exists()


def test_name_that_is_not_valid_text_moves_with_exact_bytes(tmp_path, capfdbinary):
    """Verify a file whose name is not UTF-8 is renamed and reported with its real bytes."""
    source = tmp_path / os.fsdecode(b"note\xe9.txt")
    try:
        source.touch()
    except OSError:
        pytest.skip("the disk accepts only names that are valid UTF-8")

    args = ["clean", "--date-only", "--date", "2024-01-02", "--date-format", "%Y-%m-%d"]
    code = run_cli([*args, str(source)])

    assert code == 0
    assert [os.fsencode(path.name) for path in tmp_path.glob("*.txt")] == [
        b"2024-01-02_note\xe9.txt"
    ]
    old, new = capfdbinary.readouterr().out.rstrip(b"\n").split(b"\t")
    assert old == os.fsencode(source)
    assert new.endswith(b"2024-01-02_note\xe9.txt")


@pytest.mark.parametrize(
    ("args", "expected_source"),
    [
        pytest.param(["--case", "upper"], "--case", id="flag"),
        pytest.param(["-p", "case_project"], "project case_project", id="project"),
        pytest.param([], "NEATFILE_TRANSFORM_CASE", id="environment"),
    ],
)
def test_verbose_run_says_where_the_case_setting_comes_from(
    tmp_path,
    create_file,
    capsys,
    monkeypatch,
    use_terminal,
    render_project_section,
    args,
    expected_source,
):
    """Verify -v names the setting to change when a name gets the wrong case."""
    # Given: The same case set in the environment, or by something that overrides it
    use_terminal()
    monkeypatch.setenv("COLUMNS", "400")
    if expected_source.startswith("project"):
        with constants.DEV_CONFIG_PATH.open("a") as dev_config:
            dev_config.write(
                render_project_section(
                    "case_project", path=tmp_path / "project", settings={"transform_case": "upper"}
                )
            )
    else:
        monkeypatch.setenv("NEATFILE_TRANSFORM_CASE", "upper")
    file = create_file("foo bar.txt")

    # When: Previewing the change with detail
    code = run_cli(["clean", str(file), "--dry-run", "-v", *args])

    # Then: The source is named
    assert code == 0
    assert expected_source in capsys.readouterr().out


def test_script_paths_are_absolute(create_file, tmp_path, monkeypatch, capfdbinary):
    """Verify a file named by a relative path is reported with its full old and new path."""
    file = create_file("foo bar.txt")
    monkeypatch.chdir(tmp_path)

    run_cli(["clean", file.name, *CLEAN_ARGS])

    # Not `capsys`, which removes `tmp_path` and would hide a relative path
    moves = f"{file}\t{file.with_name('foo-bar.txt')}\n"
    assert capfdbinary.readouterr().out == moves.encode()


@pytest.mark.parametrize("dry_run_args", [[], ["--dry-run"]], ids=["real", "dry-run"])
@pytest.mark.parametrize("extra_args", [[], ["--overwrite"]], ids=["backup", "overwrite"])
def test_script_run_reports_a_replaced_file_on_stderr(
    create_file, capsys, extra_args, dry_run_args
):
    """Verify a script run never replaces a file without a line on stderr that names it."""
    file = create_file("foo bar.txt", content="new")
    replaced = create_file("foo-bar.txt", content="old")

    run_cli(["clean", str(file), *CLEAN_ARGS, *extra_args, *dry_run_args])

    captured = capsys.readouterr()
    assert captured.out == "foo bar.txt\tfoo-bar.txt\n"
    assert sum(replaced.name in line for line in captured.err.splitlines()) == 1


def test_script_run_reports_a_numbered_name_on_stderr(create_file, capsys):
    """Verify a script run says which name got a number."""
    files = [create_file(name) for name in ("foo bar.txt", "foo&bar.txt")]

    run_cli(["clean", *map(str, files), *CLEAN_ARGS])

    lines = capsys.readouterr().err.splitlines()
    assert sum("foo-bar-2.txt" in line for line in lines) == 1


@pytest.mark.parametrize(
    "terminal_changes", [{"is_dumb": True}, {"columns": 50}], ids=["dumb", "narrow"]
)
@pytest.mark.parametrize(
    ("answer", "expected_code", "is_renamed"),
    [("y\n", 0, True), ("yes\n", 0, True), ("n\n", 0, False), ("\n", 0, False), ("", 1, False)],
    ids=["y", "yes", "n", "empty", "end-of-input"],
)
def test_question_applies_only_on_yes(
    create_file,
    capsys,
    monkeypatch,
    use_terminal,
    terminal_changes,
    answer,
    expected_code,
    is_renamed,
):
    """Verify a person at a terminal that cannot show the screen decides before any file changes."""
    use_terminal(**terminal_changes)
    monkeypatch.setattr("sys.stdin", io.StringIO(answer))
    file = create_file("foo bar.txt")

    code = run_cli(["clean", str(file), *CLEAN_ARGS])

    captured = capsys.readouterr()
    assert code == expected_code
    assert file.with_name("foo-bar.txt").exists() is is_renamed
    assert file.exists() is not is_renamed
    if answer == "":
        assert "--yes" in captured.err
    elif not is_renamed:
        assert CLOSED_WITHOUT_CHANGES_MESSAGE in captured.out


@pytest.mark.parametrize(
    ("name", "expected_code"), [("foo bar.txt", 1), ("foo-bar.txt", 0)], ids=["changes", "clean"]
)
def test_clean_terminal_without_keyboard_changes_nothing(
    create_file, capsys, use_terminal, name, expected_code
):
    """Verify a terminal where nobody can approve stops when there is something to approve."""
    use_terminal(can_read_keys=False)
    file = create_file(name)

    code = run_cli(["clean", str(file), *CLEAN_ARGS])

    assert code == expected_code
    assert sorted(path.name for path in file.parent.glob("foo*")) == [name]
    assert (CONFIRMATION_NO_INPUT_MESSAGE in capsys.readouterr().err) is (expected_code == 1)


def test_question_is_skipped_when_nothing_changes(create_file, monkeypatch, use_terminal):
    """Verify a person is not asked about a run that changes no file."""
    use_terminal(is_dumb=True)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    file = create_file("foo-bar.txt")

    code = run_cli(["clean", str(file), *CLEAN_ARGS])

    assert code == 0
    assert file.exists()


def test_yes_applies_without_asking_in_a_terminal(create_file, use_terminal):
    """Verify `--yes` applies the changes without a question."""
    use_terminal(is_dumb=True)
    file = create_file("foo bar.txt")

    code = run_cli(["clean", str(file), *CLEAN_ARGS, "--yes"])

    assert code == 0
    assert file.with_name("foo-bar.txt").exists()


class _InterruptedInput(io.StringIO):
    """Stand in for input where the user presses Ctrl-C."""

    def readline(self, size: int | None = -1, /) -> str:
        raise KeyboardInterrupt


@pytest.mark.parametrize("answers_on_keyboard", [False, True], ids=["stdin", "keyboard"])
def test_question_interrupted_changes_nothing(
    create_file, monkeypatch, use_terminal, answers_on_keyboard
):
    """Verify Ctrl-C at the question exits 1 with the file and the journal untouched."""
    use_terminal(is_dumb=True)
    if answers_on_keyboard:
        monkeypatch.setattr("neatfile.approval.open_keyboard", _InterruptedInput)
        monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    else:
        monkeypatch.setattr("sys.stdin", _InterruptedInput())
    file = create_file("foo bar.txt")

    code = run_cli(["clean", str(file), *CLEAN_ARGS])

    assert code == 1
    assert file.exists()
    assert not file.with_name("foo-bar.txt").exists()
    assert read_journal(journal_path()).entries == ()


def test_question_is_answered_on_the_keyboard_when_stdin_carries_data(
    create_file, monkeypatch, use_terminal
):
    """Verify the answer comes from the keyboard device and piped input stays unread."""
    use_terminal(is_dumb=True)
    piped = io.StringIO("n\n")
    monkeypatch.setattr("sys.stdin", piped)
    monkeypatch.setattr("neatfile.approval.open_keyboard", lambda: io.StringIO("y\n"))
    file = create_file("foo bar.txt")

    code = run_cli(["clean", str(file), *CLEAN_ARGS])

    assert code == 0
    assert file.with_name("foo-bar.txt").exists()
    assert piped.tell() == 0
