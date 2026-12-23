"""Tests for the identify_files controller."""

import re
from dataclasses import replace
from pathlib import Path

import cappa
import pytest
from cappa.base import invoke
from nclutils import pp

from neatfile.cli import NeatFile, configure_output
from neatfile.commands import NO_FILES_MESSAGE, VERBOSE_HINT
from neatfile.features import find_processable_files
from neatfile.features.identify_files import SYMLINK_SKIPPED_MESSAGE


@pytest.fixture
def mock_files(tmp_path: Path) -> Path:
    """Create a test directory with a few files and directories.

    Returns:
        The path to the test directory.
    """
    dirs = [
        tmp_path / "one",
        tmp_path / "two",
        tmp_path / "two" / "three",
        tmp_path / "two" / "four",
        tmp_path / "two" / "four" / "five",
        tmp_path / ".hidden",
        tmp_path / "two" / ".hidden",
    ]

    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)

    files = [
        tmp_path / "file1.txt",
        tmp_path / "file2.txt",
        tmp_path / ".dotfile",
        tmp_path / "one" / "file1.txt",
        tmp_path / "one" / "file2.txt",
        tmp_path / "two" / "file1.txt",
        tmp_path / "two" / "three" / "file1.txt",
        tmp_path / "two" / "four" / "file1.txt",
        tmp_path / "two" / "four" / "five" / "file1.txt",
        tmp_path / ".hidden" / "file1.txt",
        tmp_path / "two" / ".hidden" / "file1.txt",
    ]
    for file in files:
        file.touch()

    tmp_path.joinpath("file3.txt").symlink_to(tmp_path.joinpath("file2.txt"))
    tmp_path.joinpath("two", "linked_dir").symlink_to(tmp_path.joinpath("one"))

    return tmp_path


def test_respect_ignore_file_regex(mock_files, default_config, debug):
    """Verify ignore_file_regex is respected."""
    # Given: ignore_file_regex is configured to ignore file2.txt
    config = replace(default_config, ignore_file_regex=re.compile("^file2.txt$"))

    # When: Finding processable files
    files = find_processable_files([mock_files], config=config, max_depth=1).files

    # Then: Only file1.txt is found, file2.txt is ignored
    assert len(files) == 1
    assert files == (mock_files / "file1.txt",)
    assert mock_files / "file2.txt" not in files


def test_respect_ignore_files(mock_files, default_config, debug):
    """Verify ignore_files is respected."""
    # Given: ignored_files is configured to ignore file2.txt
    config = replace(default_config, ignored_files=("file2.txt",))

    # When: Finding processable files
    files = find_processable_files([mock_files], config=config, max_depth=1).files

    # Then: Only file1.txt is found, file2.txt is ignored
    assert len(files) == 1
    assert files == (mock_files / "file1.txt",)
    assert mock_files / "file2.txt" not in files


def test_dont_find_symlink(mock_files, capsys, debug):
    """Verify symlinks are skipped and not processed."""
    # Given: A symlink file path
    args = ["clean", "-v", f"{mock_files}/file3.txt"]

    # When: Attempting to process the symlink
    with pytest.raises(cappa.Exit):
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: Warning is shown and no files are found
    _, stderr = capsys.readouterr()
    assert SYMLINK_SKIPPED_MESSAGE.format(path="file3.txt") in stderr
    assert NO_FILES_MESSAGE.format(command="clean", searched="file3.txt") in stderr


def test_dont_find_dotfiles(mock_files, capsys, debug):
    """Verify dotfiles are ignored and not processed."""
    # Given: A dotfile path
    args = ["clean", "-v", f"{mock_files}/.dotfile"]

    # When: Attempting to process the dotfile
    with pytest.raises(cappa.Exit):
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: File is ignored and no files are found
    stdout, stderr = capsys.readouterr()
    assert not stdout
    assert "Ignored: `.dotfile`" in stderr
    assert NO_FILES_MESSAGE.format(command="clean", searched=".dotfile") in stderr


def test_find_multiple_files_in_directory_path(mock_files, default_config, debug):
    """Verify multiple files in a directory are found and processed."""
    files = find_processable_files([mock_files / "one"], config=default_config, max_depth=1).files
    # debug(mock_files / "one")
    # debug(files)
    assert len(files) == 2
    assert files == (mock_files / "one" / "file1.txt", mock_files / "one" / "file2.txt")


def test_find_files_in_directory_path(mock_files, default_config, debug):
    """Verify files in a directory are found and processed."""
    files = find_processable_files([mock_files / "two"], config=default_config, max_depth=1).files
    # debug(files)
    assert len(files) == 1
    assert files == (mock_files / "two" / "file1.txt",)


def test_missing_path_does_not_stop_the_rest(mock_files, default_config, debug):
    """Verify a path that does not exist is reported while the other paths are still searched."""
    missing = mock_files / "two" / "does_not_exist"
    real = mock_files / "file1.txt"

    found = find_processable_files([missing, real], config=default_config, max_depth=1)

    assert found.not_found == (missing,)
    assert found.files == (real,)


def test_skipped_files_and_folders_are_counted(tmp_path, default_config, debug):
    """Verify ignored entries and symbolic links are counted, not listed."""
    root = tmp_path / "counted"
    (root / ".hidden").mkdir(parents=True)
    (root / ".hidden" / "inside.txt").touch()
    (root / "real").mkdir()
    (root / "real" / "kept.txt").touch()
    (root / ".dotfile").touch()
    (root / "linked_dir").symlink_to(root / "real")
    (root / "linked_file.txt").symlink_to(root / "real" / "kept.txt")

    found = find_processable_files([root], config=default_config, max_depth=3)

    # The hidden folder, the hidden file, and the two symbolic links
    assert found.ignored_count == 4
    assert found.files == (root / "real" / "kept.txt",)


def test_find_files_in_directory_path_with_depth_2(mock_files, default_config, debug):
    """Verify files in a directory are found and processed."""
    files = find_processable_files([mock_files / "two"], config=default_config, max_depth=2).files
    # debug(files)
    assert len(files) == 3
    assert files == (
        mock_files / "two" / "file1.txt",
        mock_files / "two" / "four" / "file1.txt",
        mock_files / "two" / "three" / "file1.txt",
    )


def test_find_files_in_directory_path_with_depth_3(mock_files, default_config, debug):
    """Verify files in a directory are found and processed."""
    files = find_processable_files([mock_files / "two"], config=default_config, max_depth=3).files
    # debug(files)
    assert len(files) == 4
    assert files == (
        mock_files / "two" / "file1.txt",
        mock_files / "two" / "four" / "file1.txt",
        mock_files / "two" / "four" / "five" / "file1.txt",
        mock_files / "two" / "three" / "file1.txt",
    )


def test_walk_explicit_dot_directory(mock_files, default_config, debug):
    """Verify a dot-directory named on the command line is walked even when ignore_dotfiles is true."""
    files = find_processable_files(
        [mock_files / ".hidden"], config=default_config, max_depth=1
    ).files
    assert files == (mock_files / ".hidden" / "file1.txt",)


def test_prune_dot_directories_during_walk(mock_files, default_config, debug):
    """Verify dot-directories met below the start path are skipped when ignore_dotfiles is true."""
    files = find_processable_files([mock_files / "two"], config=default_config, max_depth=2).files
    assert mock_files / "two" / ".hidden" / "file1.txt" not in files
    assert len(files) == 3


def test_walk_dot_directories_when_dotfiles_allowed(mock_files, default_config, debug):
    """Verify dot-directories below the start path are walked when ignore_dotfiles is false."""
    config = replace(default_config, ignore_dotfiles=False)
    files = find_processable_files([mock_files / "two"], config=config, max_depth=2).files
    assert mock_files / "two" / ".hidden" / "file1.txt" in files
    assert len(files) == 4


def test_dont_descend_symlinked_directory(mock_files, default_config, capsys, debug):
    """Verify a symlinked directory met during the walk is reported and not entered."""
    pp.configure(verbosity=1)
    files = find_processable_files([mock_files / "two"], config=default_config, max_depth=3).files
    _, stderr = capsys.readouterr()
    assert SYMLINK_SKIPPED_MESSAGE.format(path="two/linked_dir") in stderr
    assert not any("linked_dir" in str(f) for f in files)
    assert len(files) == 4


def test_hard_links_of_one_file_are_each_found(tmp_path, default_config):
    """Verify two names of one file are both found, while a second path to one name counts once."""
    first = tmp_path / "first.txt"
    first.write_text("content")
    second = tmp_path / "second.txt"
    second.hardlink_to(first)
    through_parent = tmp_path / "inner" / ".." / "first.txt"
    (tmp_path / "inner").mkdir()

    found = find_processable_files([tmp_path, through_parent], config=default_config, max_depth=1)

    assert found.files == (first, second)


def test_named_link_to_a_folder_is_searched(tmp_path, default_config):
    """Verify a linked folder named on the command line is entered, and links inside it are not."""
    folder = tmp_path / "real"
    (folder / "sub").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    for file in (folder / "a.txt", folder / "sub" / "b.txt", outside / "c.txt"):
        file.touch()
    (folder / "linked_dir").symlink_to(outside)
    (folder / "linked_file.txt").symlink_to(outside / "c.txt")
    link = tmp_path / "link"
    link.symlink_to(folder)

    found = find_processable_files([link], config=default_config, max_depth=5)

    assert found.files == (link / "a.txt", link / "sub" / "b.txt")
    assert found.sources == (folder.resolve() / "a.txt", folder.resolve() / "sub" / "b.txt")
    assert found.ignored_count == 2


@pytest.mark.parametrize("flags", [[], ["-v"]], ids=["quiet", "verbose"])
def test_hint_about_verbose_output_only_when_it_helps(tmp_path, capsys, flags):
    """Verify the error suggests -v only to a person who did not pass it."""
    dotfile = tmp_path / ".dotfile"
    dotfile.touch()

    with pytest.raises(cappa.Exit):
        invoke(obj=NeatFile, argv=["clean", *flags, str(dotfile)], deps=[configure_output])

    assert (VERBOSE_HINT in capsys.readouterr().err) is not bool(flags)
