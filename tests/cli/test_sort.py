"""Tests for the sort command."""

from pathlib import Path

import cappa
import pytest
from cappa.base import invoke

from neatfile import constants
from neatfile.cli import NO_PROJECT_MESSAGE, NeatFile, configure_output
from neatfile.utils.model_download import NO_INTERNET_CAUSE


def test_sort_fail_no_project(create_file, capsys):
    """Verify sort command fails when no project is configured."""
    # Given: A test file exists in the source directory
    file = create_file("this is a foo file.txt")

    # When: Running sort command without specifying a project
    args = ["sort", str(file), "-v"]
    with pytest.raises(cappa.Exit) as e:
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: Command fails with error and file remains in original location
    _, stderr = capsys.readouterr()
    assert NO_PROJECT_MESSAGE.format(command="sort") in stderr
    assert e.value.code == 1
    assert file.exists()


def test_sort_command_jd_number(tmp_path, create_file):
    """Verify sorting files into project folder based on Johnny Decimal number."""
    # Given: A test file exists
    file = create_file("this is a foo file.txt")

    # When: Running sort command with JD number term
    args = ["sort", str(file), "--project", "mock_jd_project", "--term", "11.03", "-v"]
    with pytest.raises(cappa.Exit):
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: File is moved to folder matching JD number
    assert not file.exists()
    assert (
        tmp_path / "project" / "10-19 foo" / "11 bar" / "11.03 koala" / "this is a foo file.txt"
    ).exists()


def test_sort_dont_match_jd_number_in_filename(tmp_path, create_file):
    """Verify JD numbers in filenames are not used for folder matching."""
    # Given: A file exists with a JD number in its name
    file = create_file("12.03 lazy dog.txt")

    # When: Running sort command without explicit term
    args = ["sort", str(file), "--project", "mock_jd_project", "-vv"]
    with pytest.raises(cappa.Exit):
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: File is moved to matching folder
    assert not file.exists()
    assert (tmp_path / "project" / "40-49 dog" / "12.03 lazy dog.txt").exists()


@pytest.mark.parametrize("dry_run_args", [[], ["--dry-run"]], ids=["real", "dry-run"])
def test_tied_folders_leave_the_file_when_nobody_can_choose(create_file, capsys, dry_run_args):
    """Verify a script never moves a file whose folders tie, and learns that it was left."""
    # Given: A file that a term matches to two folders equally
    file = create_file("no matches.txt")

    # When: Sorting it while stdout is not a terminal
    args = ["sort", str(file), "--project", "mock_jd_project", "--term", "koala", *dry_run_args]
    with pytest.raises(cappa.Exit) as e:
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: The file stays, and both folders are named on stderr
    captured = capsys.readouterr()
    assert e.value.code == 1
    assert file.exists()
    assert not captured.out
    assert file.name in captured.err
    assert "11.03 koala" in captured.err
    assert "12.03 koala" in captured.err


def test_terminal_dry_run_previews_the_first_tied_folder(create_file, capsys, use_terminal):
    """Verify a person previewing a tie sees where the file would go unless they choose otherwise."""
    use_terminal()
    file = create_file("no matches.txt")

    args = ["sort", str(file), "--project", "mock_jd_project", "--term", "koala", "-n"]
    with pytest.raises(cappa.Exit) as e:
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    assert e.value.code == 0
    assert "11.03 koala/" in capsys.readouterr().out
    assert file.exists()


def test_sort_command_single_match(tmp_path, create_file):
    """Verify sorting files when exactly one matching folder is found."""
    # Given: A test file exists
    file = create_file("wheres_my_fox.txt")

    # When: Running sort command
    args = ["sort", str(file), "--project", "mock_jd_project", "-v"]
    with pytest.raises(cappa.Exit):
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: File is moved to single matching folder
    assert not file.exists()
    assert (
        tmp_path / "project" / "20-29_bar" / "20_foo" / "20.04 fox" / "wheres_my_fox.txt"
    ).exists()


def test_sort_command_single_match_folder(tmp_path, create_file):
    """Verify sorting files when exactly one matching folder is found."""
    # Given: A test file exists
    file = create_file("wheres_my_qux.txt")

    # When: Running sort command
    args = ["sort", str(file), "--project", "mock_folder_project", "-v"]
    with pytest.raises(cappa.Exit):
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: File is moved to single matching folder
    assert not file.exists()
    assert (tmp_path / "project" / "foo" / "bar" / "qux" / "wheres_my_qux.txt").exists()


def test_sort_skips_unmatched_file_and_exits_non_zero(tmp_path, create_file, capsys):
    """Verify one unmatched file does not stop the rest of the batch from being sorted."""
    # Given: One file with a single folder match and one with none
    matched = create_file("lazy dog.txt")
    unmatched = create_file("no matches.txt")

    # When: Sorting both in one run
    args = ["sort", str(matched), str(unmatched), "--project", "mock_jd_project"]
    with pytest.raises(cappa.Exit) as e:
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: The matched file moved, the unmatched file stayed, and the run reports failure
    stdout, stderr = capsys.readouterr()
    assert unmatched.name in stderr
    assert stdout == "lazy dog.txt\tproject/40-49 dog/lazy dog.txt\n"
    assert not matched.exists()
    assert (tmp_path / "project" / "40-49 dog" / "lazy dog.txt").exists()
    assert unmatched.exists()
    assert e.value.code == 1


@pytest.mark.parametrize(
    ("extra_args", "expected_folder"),
    [
        pytest.param([], Path("20-29_bar", "20_foo", "20.04 fox"), id="project-terms"),
        pytest.param(["--term", "cat"], Path("20-29_bar", "22 cat"), id="cli-term-replaces"),
    ],
)
def test_project_user_terms_used_for_sorting(
    tmp_path, create_file, render_project_section, extra_args, expected_folder
):
    """Verify a project's user_terms match files to folders and --term flags replace them."""
    # Given: A project whose user_terms match one folder
    project_path = tmp_path / "project"
    with constants.DEV_CONFIG_PATH.open("a") as dev_config:
        dev_config.write(
            render_project_section(
                "terms_project",
                path=project_path,
                settings={"type": "jd", "user_terms": ["fox"]},
            )
        )
    file = create_file("no matches.txt")

    # When: Sorting a file whose name matches no folder
    args = ["sort", str(file), "--project", "terms_project", *extra_args]
    with pytest.raises(cappa.Exit) as e:
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: The file moves to the folder that the active terms match
    assert e.value.code == 0
    assert not file.exists()
    assert (project_path / expected_folder / "no matches.txt").exists()


@pytest.fixture
def _no_model_and_no_connection(tmp_path, monkeypatch) -> None:
    """Take the model away, and point the download at an address where nothing answers."""
    monkeypatch.setenv("NEATFILE_MODEL_DIR", str(tmp_path / "models"))
    monkeypatch.setattr("huggingface_hub.constants.ENDPOINT", "http://127.0.0.1:1")


@pytest.mark.usefixtures("_no_model_and_no_connection")
@pytest.mark.parametrize("command", ["sort", "process"])
def test_failed_model_download_changes_no_files(create_file, capsys, command):
    """Verify a run that cannot get the model stops before it plans or moves a file."""
    file = create_file("lazy dog.txt")

    with pytest.raises(cappa.Exit) as error:
        invoke(
            obj=NeatFile,
            argv=[command, str(file), "--project", "mock_jd_project"],
            deps=[configure_output],
        )

    output = capsys.readouterr()
    assert error.value.code == 1
    assert file.exists()
    assert NO_INTERNET_CAUSE in output.err
    assert not output.out


@pytest.mark.parametrize(
    "args",
    [
        ["clean", "lazy dog.txt"],
        ["sort", "lazy dog.txt", "--project", "mock_jd_project", "--term", "11.03"],
        ["sort", "missing.txt", "--project", "mock_jd_project"],
        ["sort", "lazy dog.txt", "--project", "empty"],
    ],
    ids=["clean", "folder-number", "no-files", "no-folders"],
)
@pytest.mark.usefixtures("_no_model_and_no_connection")
def test_model_is_downloaded_only_when_the_run_needs_it(
    tmp_path, create_file, monkeypatch, capsys, render_project_section, args
):
    """Verify a run that compares no words never waits for the model."""
    (tmp_path / "empty").mkdir()
    with constants.DEV_CONFIG_PATH.open("a") as config:
        config.write(render_project_section("empty", path=tmp_path / "empty", settings={}))
    create_file("lazy dog.txt")
    monkeypatch.chdir(tmp_path)

    with pytest.raises(cappa.Exit):
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    assert NO_INTERNET_CAUSE not in capsys.readouterr().err
