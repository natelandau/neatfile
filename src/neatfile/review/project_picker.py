"""Choose a project for one file."""

from collections.abc import Sequence
from dataclasses import dataclass

from neatfile.features import ProjectListing
from neatfile.utils.paths import shorten_home

from .search_list import SearchEntry, SearchList

NO_PROJECT_LABEL = "no project"
NO_PROJECT_FOUND_MESSAGE = "No project has all these words"
DOWNLOAD_NOTICE = "Choosing a project first downloads the word-matching model, needed once"


@dataclass(frozen=True)
class ProjectChoice:
    """Hold what a person chose in the list, apart from choosing nothing.

    Attributes:
        name (str | None): The project, or None for no project.
    """

    name: str | None


class ProjectPicker(SearchList[ProjectChoice]):
    """List every project, then the choice to have none."""

    def __init__(
        self, listings: Sequence[ProjectListing], *, current: str | None, needs_download: bool
    ) -> None:
        """Start on the current project, so Enter alone keeps or repeats it.

        Args:
            listings (Sequence[ProjectListing]): The projects, in the order to show them.
            current (str | None): The project to select first, or None for the first in the list.
            needs_download (bool): Whether choosing a project can take long, because it downloads
                what matching needs.
        """
        entries = [
            SearchEntry(
                value=ProjectChoice(listing.name),
                label=listing.name,
                name=listing.name,
                note="" if listing.path is None else shorten_home(str(listing.path)),
            )
            for listing in listings
        ]
        entries.append(
            SearchEntry(value=ProjectChoice(None), label=NO_PROJECT_LABEL, name=NO_PROJECT_LABEL)
        )
        names = [listing.name for listing in listings]
        super().__init__(
            entries,
            field_label="Project",
            nothing_found_message=NO_PROJECT_FOUND_MESSAGE,
            start=names.index(current) if current in names else 0,
            notice=DOWNLOAD_NOTICE if needs_download else None,
        )
