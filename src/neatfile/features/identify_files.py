"""Identify files which can be processed from a list of paths."""

import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from nclutils import pp

from neatfile.config import Config
from neatfile.constants import ALWAYS_IGNORE_FILES_REGEXES
from neatfile.utils.paths import PathMatcher, display_path, path_exists, shorten_home
from neatfile.utils.text import display_text

SYMLINK_SKIPPED_MESSAGE = "Skipped `{path}`: it is a symbolic link"


def _is_ignored_file(file: Path, config: Config) -> bool:
    """Check if a file matches any ignore patterns or rules.

    Evaluate the file against multiple ignore conditions including dotfiles, explicitly ignored files, regex patterns, and always-ignored file patterns. Used to filter out files that should not be processed.

    Args:
        file (Path): The file path to evaluate
        config (Config): The settings that hold the ignore rules

    Returns:
        bool: True if the file should be ignored, False if it should be processed
    """
    return (
        (config.ignore_dotfiles and file.name.startswith("."))
        or (file.name in config.ignored_files)
        or config.ignore_file_regex.search(file.name) is not None
        or any(re.search(regex, str(file)) for regex in ALWAYS_IGNORE_FILES_REGEXES)
    )


@dataclass(frozen=True)
class FoundFiles:
    """Hold the outcome of looking for processable files.

    Attributes:
        files (tuple[Path, ...]): Absolute paths of the files to process, each file once, sorted.
        sources (tuple[Path, ...]): The path of each file in `files`, with its folder resolved.
        not_found (tuple[Path, ...]): Paths named on the command line that do not exist.
        ignored_count (int): Files and folders skipped by an ignore rule or as symbolic links.
    """

    files: tuple[Path, ...]
    sources: tuple[Path, ...]
    not_found: tuple[Path, ...]
    ignored_count: int


def _warn_about_symlink(path: Path) -> None:
    """Say that a path was skipped because it is a symbolic link."""
    shown = shorten_home(str(display_path(path)))
    pp.warning(display_text(SYMLINK_SKIPPED_MESSAGE.format(path=shown)))


@dataclass
class _Search:
    """Collect what a search finds while it walks."""

    files: list[Path] = field(default_factory=list)
    not_found: list[Path] = field(default_factory=list)
    ignored_count: int = 0


def _process_file(path: Path, search: _Search, config: Config) -> None:
    """Add a file to the search results unless it is a symlink or matches an ignore rule.

    Args:
        path (Path): The file to evaluate
        search (_Search): Where found files and skips are collected
        config (Config): The settings that hold the ignore rules
    """
    if path.is_symlink():
        _warn_about_symlink(path)
        search.ignored_count += 1
        return

    if _is_ignored_file(file=path, config=config):
        pp.debug(display_text(f"Ignored: `{display_path(path)}`"))
        search.ignored_count += 1
        return

    search.files.append(path.absolute())


def _walk_directory(directory: Path, search: _Search, *, config: Config, max_depth: int) -> None:
    """Walk a directory down to the search depth and collect processable files.

    The ignore rules judge file names, so a directory named on the command line is always entered even when its own name would be ignored. Subdirectories met during the walk are pruned when their name matches an ignore rule or when they are symlinks.

    Args:
        directory (Path): The directory to walk
        search (_Search): Where found files and skips are collected
        config (Config): The settings that hold the ignore rules
        max_depth (int): Deepest directory level to collect files from, where 1 is the directory itself
    """
    for root, dirnames, filenames in os.walk(directory):
        root_path = Path(root)
        depth = len(root_path.relative_to(directory).parts) + 1  # depth of files directly in root

        if depth >= max_depth:
            dirnames.clear()
        if depth > max_depth:  # Only when the configured depth is below 1
            continue

        # Prune in place so os.walk never enters skipped subdirectories
        for dirname in list(dirnames):
            subdirectory = root_path / dirname
            if subdirectory.is_symlink():
                _warn_about_symlink(subdirectory)
                search.ignored_count += 1
                dirnames.remove(dirname)
            elif _is_ignored_file(file=subdirectory, config=config):
                pp.debug(display_text(f"Ignored: `{display_path(subdirectory)}`"))
                search.ignored_count += 1
                dirnames.remove(dirname)

        for filename in filenames:
            _process_file(path=root_path / filename, search=search, config=config)


def _process_path(path: Path, search: _Search, *, config: Config, max_depth: int) -> None:
    """Process a path and add any valid files to the search results.

    Args:
        path (Path): The path to process
        search (_Search): Where found files, missing paths, and skips are collected
        config (Config): The settings that hold the ignore rules
        max_depth (int): Deepest directory level to collect files from
    """
    try:
        exists = path_exists(path)
    except OSError as error:
        pp.warning(
            display_text(
                f"Skipping {display_path(path)}: expected a path that can be read ({error})"
            )
        )
        exists = False
    if not exists:
        search.not_found.append(path)
        return

    # A person who names a link to a folder means the folder
    if path.is_dir():
        _walk_directory(directory=path, search=search, config=config, max_depth=max_depth)
        return

    _process_file(path=path, search=search, config=config)


def find_processable_files(paths: Sequence[Path], *, config: Config, max_depth: int) -> FoundFiles:
    """Recursively find all processable files from a list of paths.

    Search through the provided paths and their subdirectories to find files that should be processed, excluding symlinks and ignored files. A symlink to a directory is searched only when `paths` names it. For directories, only search to `max_depth`. A file reached through more than one path is listed once.

    Args:
        paths (Sequence[Path]): File or directory paths to search
        config (Config): The settings that hold the ignore rules
        max_depth (int): Deepest directory level to collect files from, where 1 is the directory itself

    Returns:
        FoundFiles: The files to process, the paths that do not exist, and the count of skipped entries.
    """
    search = _Search()
    for path in paths:
        file_path = path.expanduser().absolute()
        _process_path(path=file_path, search=search, config=config, max_depth=max_depth)

    # A link, `..`, or another letter case on a case-insensitive disk names a file a second time
    resolved_folders: dict[Path, Path] = {}
    matcher = PathMatcher()
    distinct: dict[Path, tuple[Path, Path]] = {}
    for file in search.files:
        if file.parent not in resolved_folders:
            resolved_folders[file.parent] = file.parent.resolve()
        source = resolved_folders[file.parent] / file.name
        distinct.setdefault(matcher.representative(source), (source, file))

    found = sorted(distinct.values())
    return FoundFiles(
        files=tuple(file for _, file in found),
        sources=tuple(source for source, _ in found),
        not_found=tuple(search.not_found),
        ignored_count=search.ignored_count,
    )
