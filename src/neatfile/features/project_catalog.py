"""Plan files against projects that are loaded when somebody first chooses them."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from neatfile.config import (
    NO_DATE_FORMAT_MESSAGE,
    UNREADABLE_DATE_MESSAGE,
    ConfigError,
    describe_invalid_settings,
)
from neatfile.projects import UnusableProjectError, open_project

from .cleaning import parse_date_option
from .planning import plan_file

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from datefind import FoundDate

    from neatfile.config import RunOptions, Settings
    from neatfile.constants import Mode
    from neatfile.models import FilePlan, Project

UNUSABLE_PROJECT_MESSAGE = "Project {name} cannot be used: {problem}"


@dataclass(frozen=True)
class ProjectListing:
    """Hold what a person needs to recognize a project.

    Attributes:
        name (str): The project's name.
        path (Path | None): Its folder as the settings give it, or None when its section has a problem.
    """

    name: str
    path: Path | None


@dataclass(frozen=True)
class _OpenedProject:
    """Hold what planning a file against one project needs."""

    settings: Settings
    project: Project
    override_date: FoundDate | None


class ProjectCatalog:
    """Load each project at most once, so choosing it again for another file costs nothing."""

    def __init__(
        self,
        *,
        settings: Settings,
        load_project_settings: Callable[[str], Settings],
        options: RunOptions,
        mode: Mode,
    ) -> None:
        """Know every configured project without loading any.

        Args:
            settings (Settings): The settings of the run, loaded without a project.
            load_project_settings (Callable[[str], Settings]): Loads the settings with the named
                project applied. It can raise `ConfigError`.
            options (RunOptions): The CLI-only values for this run.
            mode (Mode): Which steps the run takes.
        """
        self._settings = settings
        self._load_project_settings = load_project_settings
        self._options = options
        self._mode = mode
        self._opened: dict[str, _OpenedProject | UnusableProjectError] = {}

    @property
    def listings(self) -> tuple[ProjectListing, ...]:
        """Return every configured project by name, also those that cannot be used."""
        paths = {project.name: project.path for project in self._settings.projects}
        return tuple(
            ProjectListing(name=name, path=paths.get(name))
            for name in sorted(self._settings.project_files, key=str.casefold)
        )

    def settings_for(self, name: str) -> Settings:
        """Return the run's settings with a project applied.

        Args:
            name (str): The project's name.

        Returns:
            Settings: The settings.

        Raises:
            UnusableProjectError: If the project cannot be used in this run.
        """
        return self._open(name).settings

    def plan_file(self, source: Path, *, project_name: str) -> FilePlan:
        """Plan one file the way a run with `--project` would.

        Args:
            source (Path): The file's absolute path, with its parent resolved.
            project_name (str): The project to match the file to.

        Returns:
            FilePlan: Everything planned for the file.

        Raises:
            UnusableProjectError: If the project cannot be used in this run.
        """
        opened = self._open(project_name)
        return plan_file(
            source,
            source=source,
            config=opened.settings.config,
            options=self._options,
            mode=self._mode,
            override_date=opened.override_date,
            project=opened.project,
        )

    def find_problems(self) -> tuple[UnusableProjectError, ...]:
        """Say what is wrong with every project when none can be used.

        Returns:
            tuple[UnusableProjectError, ...]: One error per project, or nothing as soon as one works.
        """
        problems: list[UnusableProjectError] = []
        for listing in self.listings:
            try:
                self._open(listing.name)
            except UnusableProjectError as error:
                problems.append(error)
            else:
                return ()
        return tuple(problems)

    def _open(self, name: str) -> _OpenedProject:
        """Load a project, or raise the error from the first time it could not be used."""
        if name not in self._opened:
            try:
                self._opened[name] = self._load(name)
            except UnusableProjectError as error:
                self._opened[name] = error
        opened = self._opened[name]
        if isinstance(opened, UnusableProjectError):
            raise opened
        return opened

    def _load(self, name: str) -> _OpenedProject:
        """Load a project's settings and make sure that this run can use them."""
        try:
            settings = self._load_project_settings(name)
        except ConfigError as error:
            raise UnusableProjectError(
                UNUSABLE_PROJECT_MESSAGE.format(
                    name=name,
                    problem=describe_invalid_settings(error.errors, project_name=name),
                ),
                f"Fix it in {self._settings.project_files[name]}",
            ) from error
        project = open_project(settings)

        override_date: FoundDate | None = None
        if self._mode.cleans:
            self._require_date_format(name, settings=settings)
            override_date = parse_date_option(self._options.date, config=settings.config)
            if self._options.date is not None and override_date is None:
                raise UnusableProjectError(
                    UNUSABLE_PROJECT_MESSAGE.format(
                        name=name, problem=UNREADABLE_DATE_MESSAGE.format(date=self._options.date)
                    )
                )
        return _OpenedProject(settings=settings, project=project, override_date=override_date)

    def _require_date_format(self, name: str, *, settings: Settings) -> None:
        """Refuse a project in which a date option of this run would do nothing."""
        flag = self._options.option_needing_date_format
        if flag is not None and not settings.config.date_format:
            raise UnusableProjectError(
                UNUSABLE_PROJECT_MESSAGE.format(
                    name=name, problem=NO_DATE_FORMAT_MESSAGE.format(flag=flag)
                ),
                "Add one to the command, such as -f %Y-%m-%d",
            )
