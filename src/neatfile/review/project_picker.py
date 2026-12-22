"""Choose a project for one file."""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum, auto

from neatfile.features import ProjectListing
from neatfile.utils.paths import shorten_home

from .search_list import SearchEntry, SearchList

NO_PROJECT_LABEL = "no project"
CLEAN_ONLY_LABEL = "clean only"
NO_PROJECT_FOUND_MESSAGE = "No project has all these words"


@dataclass(frozen=True)
class ProjectChoice:
    """Hold the project a person chose for a file.

    Attributes:
        name (str): The project.
    """

    name: str


class WithoutProject(Enum):
    """Name what can happen to a file that goes to no project."""

    CLEAN_ONLY = auto()
    UNTOUCHED = auto()


type Assignment = ProjectChoice | WithoutProject


class ProjectPicker(SearchList[Assignment]):
    """List every project, then what can happen to a file without one."""

    def __init__(
        self,
        listings: Sequence[ProjectListing],
        *,
        current: Assignment | None,
        offers_clean_only: bool,
    ) -> None:
        """Start on the current choice, so Enter alone keeps or repeats it.

        Args:
            listings (Sequence[ProjectListing]): The projects, in the order to show them.
            current (Assignment | None): The entry to select first, or None for the first in the
                list.
            offers_clean_only (bool): Whether a file can be cleaned without a project.
        """
        entries: list[SearchEntry[Assignment]] = [
            SearchEntry(
                value=ProjectChoice(listing.name),
                label=listing.name,
                name=listing.name,
                note="" if listing.path is None else shorten_home(str(listing.path)),
            )
            for listing in listings
        ]
        if offers_clean_only:
            entries.append(
                SearchEntry(
                    value=WithoutProject.CLEAN_ONLY, label=CLEAN_ONLY_LABEL, name=CLEAN_ONLY_LABEL
                )
            )
        entries.append(
            SearchEntry(
                value=WithoutProject.UNTOUCHED, label=NO_PROJECT_LABEL, name=NO_PROJECT_LABEL
            )
        )
        values = [entry.value for entry in entries]
        super().__init__(
            entries,
            field_label="Project",
            nothing_found_message=NO_PROJECT_FOUND_MESSAGE,
            start=values.index(current) if current in values else 0,
        )
