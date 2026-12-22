"""Path utilities."""

import re
import shlex
import stat
import sys
from collections.abc import Sequence
from pathlib import Path

from neatfile.utils.strings import comparable_text


def comparison_key(path: Path) -> str:
    """Return a key that is equal for paths a case-insensitive or normalizing disk treats as one.

    Args:
        path (Path): The path to compare.

    Returns:
        str: The path in Unicode normal form C, with case folded.
    """
    return comparable_text(str(path))


def display_path(path: Path) -> Path:
    """Shorten a path for messages by making it relative to the current directory when possible.

    Args:
        path (Path): The path to shorten.

    Returns:
        Path: The path relative to the current directory, or the original path when it lies outside it.
    """
    try:
        return path.relative_to(Path.cwd())
    except ValueError:
        return path


def shorten_home(text: str) -> str:
    """Write each path under the home folder with `~`, so a message is shorter and easier to read.

    Args:
        text (str): A path, or a message that may hold paths.

    Returns:
        str: The text with the home folder shortened where a path starts with it.
    """
    home = str(Path.home())
    if home == Path.home().anchor:
        return text
    # A path starts the text or follows a space, a quote, a bracket, or a colon
    pattern = rf"(?:(?<=[\s'\"`(\[:])|^){re.escape(home)}(?=[/\\'\"`):]|$)"
    return re.sub(pattern, "~", text)


def shell_command(words: Sequence[str], *, paths: Sequence[Path] = ()) -> str:
    """Write a command that a person can paste into a shell, such as one neatfile suggests.

    Args:
        words (Sequence[str]): The program, the command, and its options.
        paths (Sequence[Path]): The paths that end the command.

    Returns:
        str: The command, with every word quoted where the shell needs it. A path under the home
            folder starts with `~/` for the shell to expand, and a relative path that starts with
            a dash gets `./`, so it is not read as an option.
    """
    return " ".join([*map(shlex.quote, words), *map(_shell_path, paths)])


def _shell_path(path: Path) -> str:
    """Quote one path for a shell, writing the home folder as `~`."""
    if path.is_absolute() and path.is_relative_to(Path.home()) and Path.home() != path.anchor:
        inside = path.relative_to(Path.home()).as_posix()
        return f"~/{shlex.quote(inside)}" if inside != "." else "~"
    text = str(path)
    return shlex.quote(f"./{text}" if text.startswith("-") else text)


def path_exists(path: Path) -> bool:
    """Report whether a path exists, raising when the answer is unknown, so a file is never treated as gone by mistake.

    `Path.exists` returns False for some errors, such as a folder without read permission on newer
    Python versions.

    Args:
        path (Path): The path to check.

    Returns:
        bool: True when the path exists, False when it or a parent folder is absent.

    Raises:
        OSError: If `path` cannot be checked for a reason other than being absent.
    """
    try:
        path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def is_folder(path: Path) -> bool:
    """Report whether a path leads to a folder, raising when the answer is unknown, so a locked folder is never treated as absent.

    `Path.is_dir` returns False for some errors, such as a folder without read permission on newer
    Python versions.

    Args:
        path (Path): The path to check. Links are followed.

    Returns:
        bool: True when the path is a folder or a link to one.

    Raises:
        OSError: If `path` cannot be checked for a reason other than being absent.
    """
    try:
        return stat.S_ISDIR(path.stat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False


def is_case_only_rename(source: Path, destination: Path) -> bool:
    """Report whether `source` exists only because a case-insensitive disk resolves it to `destination`.

    Call it before treating an existing `source` as a different file. Hard links also pass
    `samefile`, but they are two real names, so the names must match too.

    Args:
        source (Path): The path that appears to exist.
        destination (Path): The path it may resolve to.

    Returns:
        bool: True when both paths name one file in one folder and differ only in letter case or
            Unicode normal form.

    Raises:
        OSError: If either path cannot be checked.
    """
    return (
        source.samefile(destination)
        and source.parent.samefile(destination.parent)
        and comparison_key(Path(source.name)) == comparison_key(Path(destination.name))
    )


class PathMatcher:
    """Tell whether two paths name one file, by the rules of the disk they are on.

    Every answer is remembered, and no answer changes when files move.
    """

    def __init__(self) -> None:
        self._representatives: dict[Path, Path] = {}
        self._spellings: dict[str, list[Path]] = {}
        self._case_blind_folders: dict[Path, bool] = {}

    def representative(self, path: Path) -> Path:
        """Return one path that stands for every spelling the disk treats as the same.

        Args:
            path (Path): The absolute path to look up.

        Returns:
            Path: The first spelling seen, so equal results mean the same place on disk.
        """
        known = self._representatives.get(path)
        if known is not None:
            return known
        spellings = self._spellings.setdefault(comparison_key(path), [])
        match = next((other for other in spellings if self._is_same(path, other)), None)
        if match is None:
            spellings.append(path)
            match = path
        self._representatives[path] = match
        return match

    def is_same(self, path: Path, other: Path) -> bool:
        """Report whether the disk treats two paths as one, such as names in another letter case.

        Args:
            path (Path): One absolute path.
            other (Path): The other absolute path.

        Returns:
            bool: True when both name the same place.
        """
        return self.representative(path) == self.representative(other)

    def _is_same(self, path: Path, other: Path) -> bool:
        """Report whether the disk treats two spellings of a path as one."""
        try:
            path_is_there, other_is_there = path_exists(path), path_exists(other)
            if path_is_there and other_is_there:
                return path.samefile(other)
            if path_is_there or other_is_there:
                return False
            return self._is_case_blind(path.parent) and self._is_case_blind(other.parent)
        except OSError:
            # Treating two files as one only makes undo leave both alone
            return True

    def _is_case_blind(self, folder: Path) -> bool:
        """Report whether names in a folder are equal in any letter case.

        A folder that does not exist follows the nearest one above it that does.

        Raises:
            OSError: If the folder cannot be read.
        """
        if folder not in self._case_blind_folders:
            self._case_blind_folders[folder] = self._probe_case(folder)
        return self._case_blind_folders[folder]

    def _probe_case(self, folder: Path) -> bool:
        """Look up a name the folder has in the other letter case.

        Raises:
            OSError: If the folder cannot be read.
        """
        if not path_exists(folder):
            return self._is_case_blind(folder.parent)
        for child in folder.iterdir():
            other_case = child.with_name(child.name.swapcase())
            if other_case.name != child.name and path_exists(child):
                return path_exists(other_case) and child.samefile(other_case)
        # The name of the folder itself follows the rules of the disk its parent is on
        is_mount_point = (
            folder.parent == folder or folder.stat().st_dev != folder.parent.stat().st_dev
        )
        if is_mount_point:
            return sys.platform in {"darwin", "win32"}
        return self._is_case_blind(folder.parent)
