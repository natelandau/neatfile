"""Plan files against projects that are loaded when somebody first chooses them."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from neatfile.config import (
    ADD_DATE_FORMAT_HELP,
    UNREADABLE_DATE_MESSAGE,
    ConfigError,
    date_format_problem,
    describe_invalid_settings,
)
from neatfile.constants import Mode
from neatfile.projects import UnusableProjectError, UnusableSettingsError, open_project
from neatfile.utils import model_download

from .cleaning import parse_date_option
from .planning import plan_file
from .sorting import needs_model

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from datefind import FoundDate

    from neatfile.config import RunOptions, Settings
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
        load_settings: Callable[[str | None], Settings],
        options: RunOptions,
        mode: Mode,
    ) -> None:
        """Know every configured project without loading any.

        Args:
            settings (Settings): The settings of the run.
            load_settings (Callable[[str | None], Settings]): Loads the settings with the named
                project applied, or with none. It can raise `ConfigError`.
            options (RunOptions): The CLI-only values for this run.
            mode (Mode): Which steps the run takes.
        """
        self._settings = settings
        self._load_settings = load_settings
        self._options = options
        self._mode = mode
        self._settings_without_project = settings if settings.config.project is None else None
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
    def needs_download(self) -> bool:
        """Report whether choosing a project can download the similarity model first."""
        return not model_download.is_model_present()

    def settings_without_project(self) -> Settings:
        """Return the settings that no project changes.

        They load on first use, because a project can replace a global setting that is wrong.

        Returns:
            Settings: The settings.

        Raises:
            UnusableSettingsError: If a setting is wrong.
        """
        if self._settings_without_project is None:
            try:
                self._settings_without_project = self._load_settings(None)
            except ConfigError as error:
                raise UnusableSettingsError(str(error)) from error
        return self._settings_without_project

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

    def plan_file(
        self, source: Path, *, project_name: str, user_terms: tuple[str, ...] | None = None
    ) -> FilePlan:
        """Plan one file the way a run with `--project` would.

        Args:
            source (Path): The file's absolute path, with its parent resolved.
            project_name (str): The project to match the file to.
            user_terms (tuple[str, ...] | None): The words to match besides the name, or None for
                those in the settings.

        Returns:
            FilePlan: Everything planned for the file.

        Raises:
            OSError: If the file cannot be read.
            UnusableProjectError: If the project cannot be used in this run.
        """
        opened = self._open(project_name)
        config = opened.settings.config
        if user_terms is not None:
            config = replace(config, user_terms=user_terms)
        self._prepare_model(project=opened.project, user_terms=config.user_terms)
        return plan_file(
            source,
            source=source,
            config=config,
            options=self._options,
            # Choosing a project always files, also in a run that otherwise only cleans
            mode=Mode.PROCESS if self._mode.cleans else Mode.SORT,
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

    @staticmethod
    def _prepare_model(*, project: Project, user_terms: tuple[str, ...]) -> None:
        """Download the similarity model when matching needs it, trying again after a failure."""
        if not needs_model(project=project, user_terms=user_terms):
            return
        try:
            model_download.fetch_model(is_screen_open=True)
        except model_download.ModelDownloadError as error:
            problem = f"{error.problem}."
            raise UnusableProjectError(problem, error.advice) from error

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
            settings = self._load_settings(name)
        except ConfigError as error:
            problem = describe_invalid_settings(error.errors, project_name=name)
            raise _unusable_project(
                name, problem, f"Fix it in {self._settings.project_files[name]}"
            ) from error
        project = open_project(settings)

        override_date: FoundDate | None = None
        if self._mode.cleans:
            format_problem = date_format_problem(config=settings.config, options=self._options)
            if format_problem is not None:
                raise _unusable_project(name, format_problem, ADD_DATE_FORMAT_HELP)
            override_date = parse_date_option(self._options.date, config=settings.config)
            if self._options.date is not None and override_date is None:
                raise _unusable_project(
                    name, UNREADABLE_DATE_MESSAGE.format(date=self._options.date)
                )
        return _OpenedProject(settings=settings, project=project, override_date=override_date)
