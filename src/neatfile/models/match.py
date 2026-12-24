"""Dataclasses for neatfile."""

from dataclasses import dataclass

from neatfile.models import Folder


@dataclass
class MatchResult:
    """Result of matching a filename against a folder."""

    folder: Folder
    score: float
    matched_terms: set[str]


@dataclass(frozen=True)
class NameWords:
    """Hold the words of a filename that say what the file is about.

    Attributes:
        whole (tuple[str, ...]): The words as written.
        split (tuple[str, ...]): The same words, split at the capitals that join them, as in
            `quarterlyBudget`.
    """

    whole: tuple[str, ...]
    split: tuple[str, ...]
