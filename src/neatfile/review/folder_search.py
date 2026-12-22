"""Find a project folder by typing parts of its path."""

from pathlib import Path

from neatfile.models import Project

from .search_list import SearchEntry, SearchList

NO_FOLDER_FOUND_MESSAGE = "No folder has all these words"


class FolderSearch(SearchList[Path]):
    """Let a person send a file to any folder of its project, not only to those that matched."""

    def __init__(self, project: Project):
        """List the project's folders, except ignored ones and those below its depth.

        Args:
            project (Project): The project to search.
        """
        super().__init__(
            [
                SearchEntry(
                    value=folder.path,
                    label=str(folder.path.relative_to(project.path)),
                    name=folder.path.name,
                    depth=len(folder.path.parts),
                )
                for folder in project.matchable_folders
            ],
            field_label="Folder",
            nothing_found_message=NO_FOLDER_FOUND_MESSAGE,
        )

    @property
    def selected(self) -> Path | None:
        """Return the resolved path of the selected folder, or None when nothing was found."""
        folder = super().selected
        return None if folder is None else folder.resolve()
