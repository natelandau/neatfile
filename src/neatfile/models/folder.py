"""Folder model."""

import functools
import re
from pathlib import Path

from nclutils import pp

from neatfile.constants import MATCHING_STOPWORDS, NEATFILE_IGNORE_NAME, NEATFILE_NAME, FolderType
from neatfile.utils.paths import path_exists
from neatfile.utils.strings import (
    remove_inner_apostrophes,
    strip_special_chars,
    strip_stopwords,
    tokenize_string,
)
from neatfile.utils.text import display_text


class Folder:
    """Represent a folder within a neatfile project.

    Args:
        path (Path): Path to the folder.
        folder_type (FolderType): Type of the folder.
        strip_stopwords (bool): Remove stopwords from the terms taken from the folder name.

    Attributes:
        path (Path): Path to the folder.
        type (FolderType): Type of the folder.
        number (str | None): The Johnny Decimal number of the folder.
        name (str): The name of the folder.
        terms (set[str]): Unique search terms from folder name and .neatfile contents.
    """

    def __init__(
        self,
        path: Path,
        folder_type: FolderType,
        *,
        strip_stopwords: bool,
    ) -> None:
        # Absolute but not resolved: resolving a symbolic link would place the folder outside its project
        self.path = Path(path).expanduser().absolute()
        self.type = folder_type
        self.strip_stopwords = strip_stopwords

    @functools.cached_property
    def is_ignored(self) -> bool:
        """Report whether files must not go to this folder.

        Returns:
            bool: True when the folder holds a `.neatfileignore` file, or cannot be entered, because
                then no file can go there.
        """
        marker = self.path / NEATFILE_IGNORE_NAME
        try:
            return path_exists(marker)
        except OSError as error:
            pp.warning(
                display_text(
                    f"Ignoring {self.path}: expected a folder that can be entered ({error})"
                )
            )
            return True

    @functools.cached_property
    def resolved_path(self) -> Path:
        """Return the folder's path with every link resolved, worked out once for many files.

        Returns:
            Path: The resolved path.
        """
        return self.path.resolve()

    def __str__(self) -> str:  # pragma: no cover
        """Return string representation of the folder.

        Returns:
            str: String representation in format "FOLDER: name (type): path"
        """
        return f"FOLDER: {self.path.name} ({self.type.value}): {self.path}"

    @functools.cached_property
    def name(self) -> str:
        """Extract the name portion of the folder by removing the Johnny Decimal prefix.

        Returns:
            str: Name of the folder with JD prefix removed.
        """
        if self.type == FolderType.OTHER:
            return self.path.name

        return re.sub(pattern=self.type.pattern, repl="", string=self.path.name).strip()

    @functools.cached_property
    def number(self) -> str | None:
        """Extract the Johnny Decimal number from the folder name.

        Returns:
            str | None: The JD number if folder is a JD type and its name carries a JD prefix, None otherwise.
        """
        if self.type == FolderType.OTHER:
            return None

        match = re.match(pattern=self.type.pattern, string=self.path.name)
        return match.group(0).strip("- _") if match else None

    @functools.cached_property
    def extra_words(self) -> tuple[str, ...]:
        """List the words of the folder's `.neatfile` file, so a person can see what else matches it.

        Blank lines and lines that start with `#` are left out, and a word that repeats, in any
        letter case, appears once at its first place.

        Returns:
            tuple[str, ...]: The words as written, in file order. Empty when the file is missing
                or cannot be read.
        """
        neatfile_path: Path = self.path / NEATFILE_NAME
        try:
            lines = neatfile_path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return ()
        except (OSError, UnicodeDecodeError) as error:
            pp.warning(
                display_text(
                    f"Ignoring {neatfile_path}: expected a readable UTF-8 text file ({error})"
                )
            )
            return ()
        words: dict[str, str] = {}
        for line in lines:
            word = line.strip()
            if word and not word.startswith("#"):
                words.setdefault(word.lower(), word)
        return tuple(words.values())

    @functools.cached_property
    def terms(self) -> set[str]:
        """Extract searchable terms from the folder name and .neatfile configuration.

        Process the folder name into searchable tokens by removing special characters and stopwords. Additionally parse any terms defined in a `.neatfile` configuration file, excluding comments and duplicates.

        Returns:
            set[str]: Normalized set of search terms with special characters removed and converted to lowercase
        """
        terms = tokenize_string(remove_inner_apostrophes(self.name))
        terms = strip_special_chars(terms)

        if self.strip_stopwords:
            filtered_tokens = strip_stopwords(terms, stopwords=MATCHING_STOPWORDS)
            # Keep original tokens if stripping stopwords would remove everything
            terms = filtered_tokens or terms

        terms.extend(self.extra_words)

        return {stripped for x in terms if (stripped := x.lower().strip())}
