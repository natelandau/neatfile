"""Plan one file again each time a person changes what should happen to it."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from neatfile.config import (
    ADD_DATE_FORMAT_HELP,
    UNREADABLE_DATE_MESSAGE,
    WRITABLE_DATE_FORMAT,
    date_format_problem,
    write_sample_date,
)
from neatfile.constants import Mode
from neatfile.models import (
    DateSource,
    Decision,
    FileChoices,
    LeftReason,
    NoDate,
    PlannedChange,
)
from neatfile.projects import UnusableSettingsError
from neatfile.utils.strings import byte_length

from .cleaning import (
    DEFAULT_DATE_FORMAT,
    MAX_FILENAME_BYTES,
    parse_date_option,
    written_date,
)
from .date_options import DateOption, list_date_options
from .planning import (
    NameRules,
    default_name_rules,
    plan_name,
    plan_unassigned_file,
    starting_decision,
    unassigned_name_rules,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from datefind import FoundDate

    from neatfile.config import Config, RunOptions, Settings, SettingSource
    from neatfile.models import FilePlan

    from .project_catalog import ProjectCatalog, ProjectListing


UNWRITABLE_DATE_FORMAT_MESSAGE = f"The date format must be {WRITABLE_DATE_FORMAT}."
LONG_DATE_FORMAT_MESSAGE = "This date format is too long for a filename."
TYPE_DATE_FORMAT_HELP = "Type one, such as %Y-%m-%d"
# Half of a name stays free for its words
_MAX_DATE_BYTES = MAX_FILENAME_BYTES // 2


class FilePlanner:
    """Turn the choices for a file into its name and folder, the way the same options do in a run."""

    def __init__(
        self,
        *,
        catalog: ProjectCatalog,
        settings: Settings,
        options: RunOptions,
        mode: Mode,
        plans: Sequence[FilePlan],
    ) -> None:
        """Start from what the run planned for each file.

        Args:
            catalog (ProjectCatalog): The projects a file can go to, with the settings that none of
                them changes.
            settings (Settings): The settings of the run, with its project applied if it has one.
            options (RunOptions): The CLI-only values for this run.
            mode (Mode): Which steps the run takes.
            plans (Sequence[FilePlan]): What was planned for each file of the run.
        """
        self._catalog = catalog
        self._run_settings = settings
        self._options = options
        self._mode = mode
        self._sources = tuple(plan.source for plan in plans)
        # A plan without choices says which folders match, so no other choice matches them again
        self._matches: dict[tuple[int, str | None, tuple[str, ...] | None], FilePlan] = {
            (index, self.starting_choices(plan).project_name, None): plan
            for index, plan in enumerate(plans)
        }

    @property
    def listings(self) -> tuple[ProjectListing, ...]:
        """Return every configured project by name, also those that cannot be used."""
        return self._catalog.listings

    @property
    def needs_download(self) -> bool:
        """Report whether choosing a project can download the similarity model first."""
        return self._catalog.needs_download

    @staticmethod
    def starting_choices(plan: FilePlan) -> FileChoices:
        """Return the choices that lead to what the run planned for a file.

        Args:
            plan (FilePlan): The plan.

        Returns:
            FileChoices: The choices.
        """
        return FileChoices(project_name=None if plan.project is None else plan.project.name)

    def settings_for(self, project_name: str | None) -> Settings:
        """Return the settings that apply to a file.

        Args:
            project_name (str | None): The file's project, or None for no project.

        Returns:
            Settings: The settings.

        Raises:
            UnusableSettingsError: If the settings cannot be used in this run.
        """
        if project_name is not None:
            return self._catalog.settings_for(project_name)
        # Only `clean` uses the settings of a project without filing into it
        if self._mode is Mode.CLEAN:
            return self._run_settings
        return self._catalog.settings_without_project()

    def config_for(self, choices: FileChoices) -> Config:
        """Return the settings of a file with those a person changed for it.

        A chosen date is written also when the settings have no date format.

        Args:
            choices (FileChoices): What a person chose for the file.

        Returns:
            Config: The settings.

        Raises:
            UnusableSettingsError: If the settings for the file cannot be used in this run.
        """
        config = choices.settings.apply_to(self.settings_for(choices.project_name).config)
        if config.date_format or choices.date is None or choices.date is NoDate.NO_DATE:
            return config
        return replace(config, date_format=DEFAULT_DATE_FORMAT)

    def setting_source(self, name: str, *, choices: FileChoices) -> SettingSource | None:
        """Return where the value of a setting of a file comes from.

        Args:
            name (str): The setting, as `ChangedSettings` names it.
            choices (FileChoices): What a person chose for the file.

        Returns:
            SettingSource | None: The source, or None when a person changed the setting.

        Raises:
            UnusableSettingsError: If the settings for the file cannot be used in this run.
        """
        if getattr(choices.settings, name) is not None:
            return None
        return self.settings_for(choices.project_name).origins[name][-1]

    def effective_settings(self, index: int, choices: FileChoices) -> frozenset[str]:
        """Return the settings that can change what happens to a file, so a screen offers no others.

        Args:
            index (int): The file's place in the plan.
            choices (FileChoices): What a person chose for it.

        Returns:
            frozenset[str]: The settings, as `ChangedSettings` names them.

        Raises:
            OSError: If the file cannot be read.
            UnusableProjectError: If the project cannot be used in this run.
        """
        match = self._match(index, choices)
        # An untouched file shows the clean name on offer, which follows the settings too
        is_offered = self._mode.cleans and self._is_untouched(match, choices)
        shows_clean_name = is_offered or self._cleans(match, choices)
        has_date = choices.date is not NoDate.NO_DATE and (
            shows_clean_name or choices.date is not None or self._adds_date_of_run(match, choices)
        )
        effects = {
            "transform_case": shows_clean_name,
            "separator": shows_clean_name or has_date,
            "date_format": has_date,
            "user_terms": choices.project_name is not None,
            "overwrite_existing": True,
        }
        return frozenset(name for name, has_effect in effects.items() if has_effect)

    def cleans(self, index: int, choices: FileChoices) -> bool:
        """Report whether a file gets a clean name, by choice or by default.

        Args:
            index (int): The file's place in the plan.
            choices (FileChoices): What a person chose for it.

        Returns:
            bool: True when the name is cleaned.

        Raises:
            OSError: If the file cannot be read.
            UnusableProjectError: If the project cannot be used in this run.
        """
        return self._cleans(self._match(index, choices), choices)

    def folder_choices(self, index: int, choices: FileChoices) -> tuple[Path, ...]:
        """Return the folders a file can go to, ending with the one it is in.

        Args:
            index (int): The file's place in the plan.
            choices (FileChoices): What a person chose for it.

        Returns:
            tuple[Path, ...]: The matches, the folders a person found, then the file's own folder.

        Raises:
            OSError: If the file cannot be read.
            UnusableProjectError: If the project cannot be used in this run.
        """
        match = self._match(index, choices)
        matched = tuple(folder.path for folder in match.folders)
        # New match words can match a folder that a person found before
        found = (folder for folder in choices.found_folders if folder not in matched)
        return (*matched, *found, match.source.parent)

    def date_options(self, index: int, choices: FileChoices) -> tuple[DateOption, ...]:
        """Return the dates that a person can give a file.

        Args:
            index (int): The file's place in the plan.
            choices (FileChoices): What a person chose for it.

        Returns:
            tuple[DateOption, ...]: The options, the most likely first.

        Raises:
            OSError: If the file cannot be read.
            UnusableSettingsError: If the settings for the file cannot be used in this run.
        """
        source = self._sources[index]
        return list_date_options(
            source,
            name=choices.typed_name or source.name,
            config=self.config_for(choices),
            command_date=self._command_date(choices),
        )

    def read_date(self, text: str, *, choices: FileChoices) -> FoundDate | None:
        """Return the date that a person typed for a file, read like `--date`.

        Args:
            text (str): What was typed.
            choices (FileChoices): What a person chose for the file.

        Returns:
            FoundDate | None: The date, or None when the text holds none.

        Raises:
            UnusableSettingsError: If the settings for the file cannot be used in this run.
        """
        return parse_date_option(text, config=self.config_for(choices))

    def write_date(self, found: FoundDate, *, choices: FileChoices) -> str:
        """Return a date as it goes into the name of a file.

        Args:
            found (FoundDate): The date.
            choices (FileChoices): What a person chose for the file.

        Returns:
            str: The text.

        Raises:
            UnusableSettingsError: If the settings for the file cannot be used in this run.
        """
        return written_date(found, config=self.config_for(replace(choices, date=found)))

    def plan(self, index: int, choices: FileChoices) -> PlannedChange:
        """Plan a file from what a person chose for it.

        Args:
            index (int): The file's place in the plan.
            choices (FileChoices): The choices.

        Returns:
            PlannedChange: The plan, and what will happen to the file.

        Raises:
            OSError: If the file cannot be read.
            UnusableSettingsError: If the settings for the file cannot be used in this run.
        """
        # Planning often needs only the name, which says nothing about a file that is gone
        self._sources[index].lstat()
        self._refuse_unusable_date_format(choices.settings.date_format)
        match = self._match(index, choices)
        if choices.settings.overwrite_existing is not None:
            match = replace(match, keep_backup=not choices.settings.overwrite_existing)
        if self._is_untouched(match, choices):
            plan = self._with_offered_name(match, choices)
            return PlannedChange(plan=plan, decision=starting_decision(plan, attended=True))

        plan = self._with_name(match, choices)
        decision = Decision(
            name=plan.name,
            folder=match.best_folder if choices.folder is None else choices.folder,
            left=LeftReason.SKIPPED if choices.is_skipped else None,
        )
        return PlannedChange(plan=plan, decision=decision)

    def _match(self, index: int, choices: FileChoices) -> FilePlan:
        """Return what a run would plan for a file in a project, working it out once.

        Only the project and the match words count, so the other choices keep the folders.
        """
        project_name = choices.project_name
        user_terms = None if project_name is None else choices.settings.user_terms
        key = (index, project_name, user_terms)
        if key not in self._matches:
            source = self._sources[index]
            self._matches[key] = (
                self._unassigned(source)
                if project_name is None
                else self._catalog.plan_file(
                    source, project_name=project_name, user_terms=user_terms
                )
            )
        return self._matches[key]

    def _unassigned(self, source: Path) -> FilePlan:
        """Plan a file that a person took out of the project the run gave it."""
        config = self.settings_for(None).config
        rules = unassigned_name_rules(
            config=config, options=self._options, cleans=self._mode.cleans
        )
        return plan_unassigned_file(source, source=source, config=config, rules=rules)

    def _is_untouched(self, match: FilePlan, choices: FileChoices) -> bool:
        """Report whether a file stays as it is until a person asks for a change."""
        waits = match.needs_project or match.needs_folder
        return waits and self._mode is not Mode.CLEAN and not choices.asks_for_a_change

    def _changes_by_default(self, match: FilePlan, choices: FileChoices) -> bool:
        """Report whether a file changes as the run says, rather than only when somebody asks."""
        if self._mode is Mode.CLEAN:
            return True
        # Staying in the current folder is a choice too, which keeps the new name
        has_folder = bool(match.folders) or choices.folder is not None
        return match.project is not None and has_folder

    def _cleans(self, match: FilePlan, choices: FileChoices) -> bool:
        """Report whether a file gets a clean name, by choice or by default."""
        if choices.cleans is not None:
            return choices.cleans
        return (
            self._mode.cleans
            and not self._options.date_only
            and self._changes_by_default(match, choices)
        )

    def _command_date(self, choices: FileChoices) -> FoundDate | None:
        """Return the date from `--date`, read with the settings of the file."""
        if not self._mode.cleans:
            return None
        return parse_date_option(self._options.date, config=self.config_for(choices))

    def _with_offered_name(self, match: FilePlan, choices: FileChoices) -> FilePlan:
        """Return the plan of an untouched file, offering the name its changed settings give."""
        if not self._mode.cleans or not choices.settings.changes_names:
            return match
        # A date format that a person just made unusable is refused below instead
        if choices.settings.date_format is None and self._date_option_problem(choices):
            return match
        cleaned = self._with_name(match, replace(choices, cleans=True))
        return replace(match, suggested_name=cleaned.name)

    def _with_name(self, match: FilePlan, choices: FileChoices) -> FilePlan:
        """Return a plan with the name that the choices give."""
        command_date = self._command_date(choices)
        run_rules = default_name_rules(
            mode=self._mode, options=self._options, override_date=command_date
        )
        rules = self._name_rules(match, choices, command_date=command_date)
        name = match.source.name
        if choices.typed_name is not None and choices.date is not None:
            # Only the date in a typed name follows the settings
            name = choices.typed_name
            rules = replace(rules, cleans=False, keeps_extension=True)
        # The run planned the match with its own rules, unless it left the file untouched
        plan = match
        if (
            rules != run_rules
            or match.needs_project
            or name != match.source.name
            or choices.settings.changes_names
        ):
            planned = plan_name(
                match.source,
                name=name,
                config=self.config_for(choices),
                rules=rules,
            )
            plan = replace(
                match,
                name=planned.name,
                separator=planned.separator,
                date=planned.date,
                date_text=planned.date_text,
                removed_words=planned.removed_words,
            )
        if match.needs_project:
            plan = replace(plan, needs_project=False)
        if choices.typed_name is not None and choices.date is None:
            return replace(plan, name=choices.typed_name, removed_words=())
        return plan

    def _adds_date_of_run(self, match: FilePlan, choices: FileChoices) -> bool:
        """Report whether an option of the run dates a file, also when its name is not cleaned."""
        return (
            self._mode.cleans
            and self._options.option_needing_date_format is not None
            and self._changes_by_default(match, choices)
        )

    def _name_rules(
        self, match: FilePlan, choices: FileChoices, *, command_date: FoundDate | None
    ) -> NameRules:
        """Return how to change a file's name.

        Raises:
            UnusableSettingsError: If a date option needs a date format and the settings have none.
        """
        cleans = self._cleans(match, choices)
        if choices.date is NoDate.NO_DATE:
            return NameRules(cleans=cleans, adds_date=False)
        if choices.date is not None:
            return NameRules(
                cleans=cleans, override_date=choices.date, override_source=DateSource.PERSON
            )
        changes_date = cleans or self._adds_date_of_run(match, choices)
        if changes_date and choices.typed_name is None:
            self._require_date_format(choices)
        return NameRules(
            cleans=cleans,
            changes_date=changes_date,
            override_date=command_date if changes_date else None,
        )

    @staticmethod
    def _refuse_unusable_date_format(date_format: str | None) -> None:
        """Refuse a format that a person typed for one file when it cannot be part of a name."""
        if not date_format:
            return
        try:
            sample = write_sample_date(date_format)
        except ValueError as error:
            raise UnusableSettingsError(UNWRITABLE_DATE_FORMAT_MESSAGE) from error
        if byte_length(sample) > _MAX_DATE_BYTES:
            raise UnusableSettingsError(LONG_DATE_FORMAT_MESSAGE)

    def _require_date_format(self, choices: FileChoices) -> None:
        """Refuse a date option that would do nothing."""
        if self._mode.cleans and (problem := self._date_option_problem(choices)):
            raise UnusableSettingsError(*problem)

    def _date_option_problem(self, choices: FileChoices) -> tuple[str, ...]:
        """Say why a date option does nothing with the settings of a file, then what to do about it."""
        problem = date_format_problem(config=self.config_for(choices), options=self._options)
        if problem is not None:
            is_typed = choices.settings.date_format is not None
            return problem, TYPE_DATE_FORMAT_HELP if is_typed else ADD_DATE_FORMAT_HELP
        # Only some date formats make a short run of digits, such as 051224, read as a date
        if self._options.date is not None and self._command_date(choices) is None:
            return (UNREADABLE_DATE_MESSAGE.format(date=self._options.date),)
        return ()
