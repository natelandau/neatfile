"""Open the project that the settings select, or say why it cannot be used."""

from __future__ import annotations

from typing import TYPE_CHECKING

from neatfile.config import toml_key
from neatfile.models import Project
from neatfile.utils.paths import is_folder, path_exists

if TYPE_CHECKING:
    from neatfile.config import Settings

PROJECT_FOLDER_NOT_FOUND_MESSAGE = "The folder for project {name} was not found: {path}"
PROJECT_PATH_NOT_FOLDER_MESSAGE = "The path of project {name} is not a folder: {path}"
PROJECT_FOLDER_UNREACHABLE_MESSAGE = (
    "The folder for project {name} cannot be opened: {path} ({reason})"
)


class UnusableSettingsError(Exception):
    """Report why the settings that apply to a file cannot be used in this run.

    Attributes:
        problem: What is wrong, in one sentence.
        help_lines: What to do about it, one line each.
    """

    def __init__(self, problem: str, *help_lines: str) -> None:
        self.problem = problem
        self.help_lines = help_lines
        super().__init__("\n".join((problem, *help_lines)))


class UnusableProjectError(UnusableSettingsError):
    """Report why no file can go into a project."""


def open_project(settings: Settings) -> Project:
    """Build the selected project once its folder is known to exist.

    Args:
        settings (Settings): Settings loaded with a project.

    Returns:
        Project: The selected project. Its folders are scanned on first use.

    Raises:
        UnusableProjectError: If the project's path is not an existing folder, or cannot be checked.
        ValueError: If the settings select no project.
    """
    config = settings.config
    if config.project is None:
        msg = "Expected settings loaded with a project, got settings without one"
        raise ValueError(msg)

    name = config.project.name
    help_line = f"Fix path under [projects.{toml_key(name)}] in {settings.project_files[name]}"
    try:
        project = Project.from_config(
            project=config.project, strip_stopwords=config.strip_stopwords
        )
        is_usable = is_folder(project.path)
        exists = path_exists(project.path)
    except (OSError, RuntimeError) as error:
        # pathlib raises RuntimeError for the home folder of an unknown user and for a link loop
        reason = (error.strerror if isinstance(error, OSError) else None) or error
        raise UnusableProjectError(
            PROJECT_FOLDER_UNREACHABLE_MESSAGE.format(
                name=name, path=config.project.path, reason=reason
            ),
            help_line,
        ) from error
    if not is_usable:
        path = config.project.path.expanduser().absolute()
        problem = PROJECT_PATH_NOT_FOLDER_MESSAGE if exists else PROJECT_FOLDER_NOT_FOUND_MESSAGE
        raise UnusableProjectError(problem.format(name=name, path=path), help_line)
    return project
