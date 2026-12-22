"""Plan files against projects that are loaded when somebody first chooses them."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from neatfile.config import (
    ADD_DATE_FORMAT_HELP,
    NO_DATE_FORMAT_MESSAGE,
    UNREADABLE_DATE_MESSAGE,
    ConfigError,
    describe_invalid_settings,
)
from neatfile.constants import Mode
from neatfile.projects import UnusableProjectError, UnusableSettingsError, open_project

from .cleaning import parse_date_option
from .planning import plan_file

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from datefind import FoundDate

    from neatfile.config import Config, RunOptions, Settings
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


def _unusable_project(name: str, problem: str, *help_lines: str) -> UnusableProjectError:
    """Build the error for a project that exists but cannot work in this run."""
    return UnusableProjectError(
        UNUSABLE_PROJECT_MESSAGE.format(name=name, problem=problem), *help_lines
    )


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

    @property
    def can_clean(self) -> bool:
        """Report whether the run cleans names, so a file can also be cleaned without a project."""
        return self._mode.cleans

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
            OSError: If the file cannot be read.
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

    def clean_file(self, source: Path) -> FilePlan:
        """Plan a clean name for a file that stays in its folder, with the settings of no project.

        Args:
            source (Path): The file's absolute path, with its parent resolved.

        Returns:
            FilePlan: Everything planned for the file.

        Raises:
            OSError: If the file cannot be read.
            UnusableSettingsError: If a date option needs a date format and the settings have none.
        """
        config = self._settings.config
        problem = self._date_format_problem(config)
        if problem is not None:
            raise UnusableSettingsError(problem, ADD_DATE_FORMAT_HELP)
        return plan_file(
            source,
            source=source,
            config=config,
            options=self._options,
            mode=Mode.CLEAN,
            override_date=parse_date_option(self._options.date, config=config),
            project=None,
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

    def _date_format_problem(self, config: Config) -> str | None:
        """Say that a date option of the run needs a date format, or return None when it has one."""
        flag = self._options.option_needing_date_format
        if flag is None or config.date_format:
            return None
        return NO_DATE_FORMAT_MESSAGE.format(flag=flag)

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
            problem = describe_invalid_settings(error.errors, project_name=name)
            raise _unusable_project(
                name, problem, f"Fix it in {self._settings.project_files[name]}"
            ) from error
        project = open_project(settings)

        override_date: FoundDate | None = None
        if self._mode.cleans:
            format_problem = self._date_format_problem(settings.config)
            if format_problem is not None:
                raise _unusable_project(name, format_problem, ADD_DATE_FORMAT_HELP)
            override_date = parse_date_option(self._options.date, config=settings.config)
            if self._options.date is not None and override_date is None:
                raise _unusable_project(
                    name, UNREADABLE_DATE_MESSAGE.format(date=self._options.date)
                )
        return _OpenedProject(settings=settings, project=project, override_date=override_date)
