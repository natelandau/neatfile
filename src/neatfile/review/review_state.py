"""Hold a run's planned changes while a person reviews them, and change them key by key."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path

from datefind import FoundDate
from rich.console import Group, RenderableType

from neatfile.features import DateOption, FilePlanner, resolve_files, starting_decisions
from neatfile.features.cleaning import portable_name
from neatfile.models import (
    ChangedSettings,
    DateSource,
    Decision,
    FileChoices,
    FilePlan,
    LeftReason,
    ResolvedFile,
    RunPlan,
)
from neatfile.projects import UnusableSettingsError
from neatfile.utils.paths import path_exists
from neatfile.utils.strings import split_extension

from .closing_keys import ANSWER_KEYS, ClosingKeys
from .date_picker import DatePicker
from .file_details import (
    CHOOSE_PROJECT_MESSAGE,
    PATH_NOT_FOUND_MESSAGE,
    STAY_HERE_LABEL,
    UNREADABLE_FILE_MESSAGE,
    UNUSABLE_NAME_MESSAGE,
    EditedField,
    FileDetails,
    FolderOption,
    LabeledLine,
    ProblemDetails,
    ProjectFileDetails,
    SizedDetails,
    TextDetails,
)
from .file_list import FileList, ListRow
from .folder_search import FolderSearch
from .layout import DETAILS_TITLE, ListColumns, details_rows, two_panes
from .list_filter import NO_NAME_MATCHES_MESSAGE, ListFilter, ListKey
from .options_panel import (
    NO_OPTIONS_MESSAGE,
    OPTIONS_TITLE,
    FileOption,
    FileSettings,
    OptionsPanel,
)
from .project_picker import NO_PROJECT_LABEL, ProjectPicker
from .review_labels import (
    ALL_FILES_GROUP,
    CHANGE_OPTION_KEYS,
    CHOOSE_DATE_KEYS,
    CHOOSE_PROJECT_KEYS,
    EDIT_OPTION_KEYS,
    FILTER_KEYS,
    FIND_FOLDER_KEYS,
    GROUPS,
    NO_CHANGE_GROUP,
    NO_FOLDER_GROUP,
    READY_GROUP,
    RENAME_KEYS,
    WORTH_A_LOOK_GROUP,
    ReviewLabels,
    is_untouched,
    list_keys,
    name_when_included,
    opening_group,
)
from .screen_model import ScreenOutcome
from .text_input import TextInput

SORT_COLUMNS = ListColumns(place_title="Where")
CLEAN_COLUMNS = ListColumns(place_title="Status", is_place_narrow=True)


@dataclass
class _Renaming:
    """Hold a new name while a person types it."""

    typed: TextInput
    error: str | None = None


@dataclass
class _FileState:
    """Hold what a person chose for one file and what follows from it.

    Attributes:
        choices (FileChoices): What a person chose.
        plan (FilePlan): What is planned for the file.
        decision (Decision): What happens to the file.
        folder_place (int): Which folder choice is current, because a file's own folder can also be
            a match.
        replaced_name (str | None): A name a person typed and then replaced by a clean one, offered
            again for editing.
    """

    choices: FileChoices
    plan: FilePlan
    decision: Decision
    folder_place: int = 0
    replaced_name: str | None = None


_KEYS_WHILE_OPEN: Mapping[type, str] = {
    _Renaming: RENAME_KEYS,
    FolderSearch: FIND_FOLDER_KEYS,
    ProjectPicker: CHOOSE_PROJECT_KEYS,
    DatePicker: CHOOSE_DATE_KEYS,
    ListFilter: FILTER_KEYS,
}


class ReviewState:
    """Show every planned change of a run and let a person change each one before files move."""

    def __init__(self, plan: RunPlan, *, planner: FilePlanner) -> None:
        """Start from the plan's own choices, with the first file selected.

        Args:
            plan (RunPlan): What was planned for every file.
            planner (FilePlanner): Plans a file again when a person changes it.
        """
        self._plan = plan
        self._planner = planner
        self._starting_choices = [planner.starting_choices(file) for file in plan.files]
        self._states = [
            _FileState(choices=choices, plan=file, decision=decision)
            for choices, file, decision in zip(
                self._starting_choices,
                plan.files,
                starting_decisions(plan, attended=True),
                strict=True,
            )
        ]
        self._last_project: str | None = None
        self._problem: str | None = None
        self._path_checks: dict[Path, bool] = {}
        self._starts_without_projects = any(file.needs_project for file in plan.files)
        self._labels = ReviewLabels(plan, names_projects=self._starts_without_projects)
        self._files: tuple[ResolvedFile, ...] = ()
        self._files = self._resolve()
        self._change_count = self._count_changes()
        # A file keeps its place in the list, so its group is settled when the screen opens
        self._groups = {
            index: ALL_FILES_GROUP if self._starts_without_projects else opening_group(file)
            for index, file in enumerate(self._files)
        }
        self._rows = {index: self._row(index) for index in self._groups}
        self._not_found_rows = self._labels.not_found_rows()
        self._list = FileList(self._ordered_rows(), attention_group=WORTH_A_LOOK_GROUP)
        self._filter = ListFilter(self._list)
        self._mode: (
            _Renaming | FolderSearch | ProjectPicker | DatePicker | OptionsPanel | ListFilter | None
        ) = None
        self._closing = ClosingKeys()

    @property
    def plan(self) -> RunPlan:
        """Return the plan of the run, with what is planned for each file as it was last changed."""
        return replace(
            self._plan,
            files=tuple(state.plan for state in self._states),
            sorts=self._sorts,
            cleans=self._plan.cleans or any(state.choices.cleans for state in self._states),
        )

    @property
    def files(self) -> tuple[ResolvedFile, ...]:
        """Return where every file of the plan goes, in plan order."""
        return self._files

    @property
    def decisions(self) -> tuple[Decision, ...]:
        """Return the decision for every file of the plan, in plan order."""
        return tuple(state.decision for state in self._states)

    @property
    def choices(self) -> Mapping[Path, FileChoices]:
        """Return what a person chose for each file, by its current path."""
        return {state.plan.source: state.choices for state in self._states}

    @property
    def takes_text(self) -> bool:
        """Report whether typed characters go to a text field, rather than act as keys."""
        if isinstance(self._mode, OptionsPanel):
            return self._mode.is_typing
        return self._mode is not None

    def press(self, key: str) -> ScreenOutcome | None:
        """Change the state for one key.

        Args:
            key (str): A key name from `ScreenModel.press`, or the typed character itself.

        Returns:
            ScreenOutcome | None: How the screen closes, or None to stay open.
        """
        if key == "interrupt":
            return ScreenOutcome.INTERRUPT
        self._problem = None
        match self._mode:
            case _Renaming() as renaming:
                self._press_while_renaming(key, renaming)
            case FolderSearch() as search:
                self._press_while_finding(key, search)
            case ProjectPicker() as picker:
                self._press_while_choosing_project(key, picker)
            case DatePicker() as picker:
                self._press_while_choosing_date(key, picker)
            case (OptionsPanel() | ListFilter()) as mode:
                if not mode.press(key):
                    self._mode = None
            case None:
                return self._press_in_list(key)
        return None

    def render(self, *, width: int, height: int) -> RenderableType:
        """Draw the current state.

        Args:
            width (int): The columns of the screen.
            height (int): The rows of the screen.

        Returns:
            RenderableType: The whole screen.
        """
        return two_panes(
            title=self._title(),
            files=self._list,
            details=self._details(
                rows=details_rows(width=width, height=height, is_always_below=True)
            ),
            keys=self._key_line(),
            width=width,
            height=height,
            columns=SORT_COLUMNS if self._sorts else CLEAN_COLUMNS,
            details_title=OPTIONS_TITLE if isinstance(self._mode, OptionsPanel) else DETAILS_TITLE,
            is_details_active=self._mode is not None,
        )

    # Keys

    def _press_in_list(self, key: str) -> ScreenOutcome | None:
        """Move, change the selected file, or end the review."""
        if self._closing.is_asking:
            return self._closing.answer(key)
        self._closing.message = None
        match self._filter.press_in_list(key):
            case ListKey.HANDLED:
                pass
            case ListKey.START_FILTERING:
                self._mode = self._filter
            case ListKey.UNHANDLED:
                self._press_on_file(key)
            case list_key:
                return self._closing.press(
                    list_key,
                    can_apply=self._change_count > 0,
                    has_changes=[state.choices for state in self._states] != self._starting_choices,
                )
        return None

    def _press_on_file(self, key: str) -> None:
        """Change the selected file, or do nothing when no file is selected."""
        index = self._selected_file
        if index is None:
            return
        match key:
            case "c":
                self._problem = self._toggle_cleaning(index)
            case "d":
                self._problem = self._open_date_picker(index)
            case "p" if self._planner.listings:
                self._open_picker(index)
            case "o":
                self._problem = self._open_options(index)
            case "space" if not is_untouched(self._states[index].decision):
                self._skip_or_include(index)
            case "left" | "right":
                self._problem = self._step_folder(index, step=1 if key == "right" else -1)
            case "e":
                name = self._offered_name(index)
                self._mode = _Renaming(TextInput(text=name, cursor=len(split_extension(name)[0])))
            case "f" if (project := self._states[index].plan.project) is not None:
                self._mode = FolderSearch(project)

    def _press_while_renaming(self, key: str, renaming: _Renaming) -> None:
        """Edit the name, and give it to the file on Enter when it is usable."""
        if key == "escape":
            self._mode = None
        elif key == "enter":
            name = portable_name(renaming.typed.text)
            if name is None:
                renaming.error = UNUSABLE_NAME_MESSAGE
                return
            self._mode = None
            if (index := self._selected_file) is not None:
                self._problem = self._rename(index, text=renaming.typed.text, name=name)
        elif renaming.typed.press(key):
            renaming.error = None

    def _press_while_finding(self, key: str, search: FolderSearch) -> None:
        """Change the search, and send the file to the selected folder on Enter."""
        if key == "escape":
            self._mode = None
        elif key != "enter":
            search.press(key)
        elif (folder := search.selected) is not None:
            self._mode = None
            if (index := self._selected_file) is not None:
                self._problem = self._pick_folder(index, folder)

    def _press_while_choosing_project(self, key: str, picker: ProjectPicker) -> None:
        """Change the search, and give the file the selected project on Enter if it can be used."""
        if key == "escape":
            self._mode = None
        elif key != "enter":
            picker.press(key)
        elif (choice := picker.selected) is not None and (index := self._selected_file) is not None:
            picker.error = self._choose_project(index, choice.name)
            if picker.error is None:
                self._mode = None
                # Taking a project away says nothing about the next file
                self._last_project = choice.name or self._last_project

    def _open_date_picker(self, index: int) -> str | None:
        """List the dates of a file, or say why they cannot be read."""
        choices = self._states[index].choices
        try:
            options = self._planner.date_options(index, choices)
            write = partial(self._planner.write_date, choices=choices)
            self._mode = DatePicker(
                options,
                start=choices.date or self._shown_date(index, options=options, write=write),
                read=partial(self._planner.read_date, choices=choices),
                write=write,
            )
        except UnusableSettingsError as error:
            return str(error)
        except OSError as error:
            return UNREADABLE_FILE_MESSAGE.format(reason=error)
        return None

    def _shown_date(
        self, index: int, *, options: Sequence[DateOption], write: Callable[[FoundDate], str]
    ) -> FoundDate | None:
        """Return the listed date that is in the name a file has now, or gets when it is included."""
        file = self._files[index]
        plan = file.plan
        dated = [
            (option.choice, option.source)
            for option in options
            if isinstance(option.choice, FoundDate)
        ]
        if not is_untouched(file.decision):
            if plan.date is not None and file.holds_planned_date:
                return next((found for found, _ in dated if write(found) == plan.date.text), None)
            if not plan.date_text and self._states[index].choices.typed_name is None:
                return None
        return next((found for found, source in dated if source is DateSource.NAME), None)

    def _press_while_choosing_date(self, key: str, picker: DatePicker) -> None:
        """Change the typed date or the selection, and give the file the selected date on Enter."""
        if key == "escape":
            self._mode = None
        elif key != "enter":
            picker.press(key)
        elif (option := picker.selected) is not None and (index := self._selected_file) is not None:
            picker.error = self._change(
                index, replace(self._states[index].choices, date=option.choice, is_skipped=False)
            )
            if picker.error is None:
                self._mode = None

    def _open_picker(self, index: int) -> None:
        """List the projects, starting on the one a file has or on the last one chosen."""
        self._mode = ProjectPicker(
            self._planner.listings,
            current=self._states[index].choices.project_name or self._last_project,
            needs_download=self._planner.needs_download,
        )

    def _open_options(self, index: int) -> str | None:
        """List the options of a file, or say why its settings cannot be used."""
        read = partial(self._file_settings, index)
        try:
            has_options = bool(read().sources)
        except UnusableSettingsError as error:
            return str(error)
        if not has_options:
            return NO_OPTIONS_MESSAGE
        self._mode = OptionsPanel(
            read=read,
            change=partial(self._change_settings, index),
            restore=partial(self._restore, index, replace(self._states[index])),
        )
        return None

    def _file_settings(self, index: int) -> FileSettings:
        """Return the settings of a file as they are now."""
        choices = self._states[index].choices
        effective = self._planner.effective_settings(index, choices)
        if self._files[index].replaces_existing:
            effective |= {FileOption.BACKUP.value}
        return FileSettings(
            config=self._planner.config_for(choices),
            changed=choices.settings,
            sources={
                option: self._planner.setting_source(option.value, choices=choices)
                for option in FileOption
                if option.value in effective
            },
            has_match=bool(self._states[index].plan.folders),
        )

    # Changes

    def _change(self, index: int, choices: FileChoices) -> str | None:
        """Plan a file again from other choices, or say why it keeps the ones it has."""
        if choices == self._states[index].choices:
            return None
        try:
            change = self._planner.plan(index, choices)
        except UnusableSettingsError as error:
            return str(error)
        except OSError as error:
            # The file can be deleted or become unreadable while the screen is open
            return UNREADABLE_FILE_MESSAGE.format(reason=error)
        self._states[index].choices = choices
        self._states[index].plan = change.plan
        self._decide(index, change.decision)
        return None

    def _restore(self, index: int, before: _FileState) -> None:
        """Give a file back what it had when its options opened."""
        self._states[index] = before
        self._decide(index, before.decision)

    def _toggle_cleaning(self, index: int) -> str | None:
        """Clean a file's name, or stop cleaning it. A typed name always gives way to a clean one."""
        choices = self._states[index].choices
        cleans = choices.typed_name is not None or not self._planner.cleans(index, choices)
        # Going back to the default follows the settings of the next project again
        is_default = cleans == self._planner.cleans(index, replace(choices, cleans=None))
        return self._replace_typed_name(
            index, replace(choices, cleans=None if is_default else cleans, is_skipped=False)
        )

    def _replace_typed_name(self, index: int, choices: FileChoices) -> str | None:
        """Plan the name of a file instead of using a typed one, which editing offers again."""
        typed_name = choices.typed_name
        problem = self._change(index, replace(choices, typed_name=None))
        if problem is None and typed_name is not None:
            self._states[index].replaced_name = typed_name
        return problem

    def _change_settings(self, index: int, settings: ChangedSettings) -> str | None:
        """Give a file other settings, or say why it keeps the ones it has."""
        previous = self._states[index].choices
        if settings == previous.settings:
            return None
        choices = replace(previous, settings=settings, is_skipped=False)
        if settings.for_names != previous.settings.for_names:
            return self._replace_typed_name(index, choices)
        problem = self._change(index, choices)
        if problem is None and settings.user_terms != previous.settings.user_terms:
            if choices.folder is not None:
                # Other words can move the chosen folder in the list, or match it no more
                return self._pick_folder(index, choices.folder)
            self._states[index].folder_place = 0
        return problem

    def _rename(self, index: int, *, text: str, name: str) -> str | None:
        """Give a file the name a person accepted, or say why that is not possible.

        Args:
            index (int): The file's place in the plan.
            text (str): The name exactly as it was in the field.
            name (str): The same name, made safe for every system.

        Returns:
            str | None: The problem, or None.
        """
        choices = replace(self._states[index].choices, is_skipped=False)
        source_name = self._states[index].plan.source.name
        untouched = is_untouched(self._states[index].decision)
        if untouched and text == source_name:
            return None
        if text != self._offered_name(index) or self._states[index].replaced_name is not None:
            # The date in the typed name is the one a person wants
            choices = replace(choices, typed_name=name, date=None)
        elif untouched:
            # A name accepted as it was offered still follows the settings of the next project
            choices = replace(choices, cleans=True)
        problem = self._change(index, choices)
        if problem is None:
            self._states[index].replaced_name = None
        return problem

    def _choose_project(self, index: int, project_name: str | None) -> str | None:
        """Match a file to another project or to none, or say why it keeps the one it has."""
        choices = replace(self._states[index].choices, is_skipped=False)
        if project_name != choices.project_name:
            typed_name = choices.typed_name
            if project_name is None and typed_name == self._states[index].plan.source.name:
                # Keeping the name in a project says nothing about cleaning it without one
                typed_name = None
            choices = replace(
                choices,
                project_name=project_name,
                typed_name=typed_name,
                folder=None,
                found_folders=(),
            )
        is_other_project = project_name != self._states[index].choices.project_name
        problem = self._change(index, choices)
        if problem is None and is_other_project:
            self._states[index].folder_place = 0
        return problem

    def _skip_or_include(self, index: int) -> None:
        """Leave a file alone, or give it back what it had."""
        is_skipped = not self._states[index].choices.is_skipped
        self._states[index].choices = replace(self._states[index].choices, is_skipped=is_skipped)
        left = LeftReason.SKIPPED if is_skipped else None
        self._decide(index, replace(self._states[index].decision, left=left))

    def _step_folder(self, index: int, *, step: int) -> str | None:
        """Send a file to the next or previous one of its folder choices."""
        last_place = len(self._folder_paths(index)) - 1
        place = min(max(self._states[index].folder_place + step, 0), last_place)
        # At either end there is no other folder to choose, so a skipped file stays skipped
        if place == self._states[index].folder_place:
            return None
        return self._choose_folder(index, place=place)

    def _choose_folder(self, index: int, *, place: int) -> str | None:
        """Send a file to one of its folder choices, and include it."""
        folder = self._folder_paths(index)[place]
        problem = self._change(
            index, replace(self._states[index].choices, folder=folder, is_skipped=False)
        )
        if problem is None:
            self._states[index].folder_place = place
        return problem

    def _pick_folder(self, index: int, folder: Path) -> str | None:
        """Send a file to a folder found by searching, and keep that folder as a choice."""
        choices = self._states[index].choices
        paths = self._folder_paths(index)
        if folder not in paths:
            choices = replace(choices, found_folders=(*choices.found_folders, folder))
            paths = self._planner.folder_choices(index, choices)
        problem = self._change(index, replace(choices, folder=folder, is_skipped=False))
        if problem is None:
            self._states[index].folder_place = paths.index(folder)
        return problem

    def _decide(self, index: int, decision: Decision) -> None:
        """Change one file, then settle every name clash again."""
        previous = self._files
        self._states[index].decision = decision
        self._files = self._resolve()
        self._name_projects_when_they_differ()
        for place, (old, new) in enumerate(zip(previous, self._files, strict=True)):
            # Another file's change can make this one change
            if place == index or (new is not old and new != old):
                self._rows[place] = self._row(place)
        self._change_count = self._count_changes()
        self._list.replace_rows(self._ordered_rows())

    def _name_projects_when_they_differ(self) -> None:
        """Show or hide the projects in the list after one file changed."""
        names_projects = self._starts_without_projects or self._has_other_projects
        if names_projects != self._labels.names_projects:
            self._labels.names_projects = names_projects
            self._rows = {place: self._row(place) for place in self._rows}

    def _count_changes(self) -> int:
        """Return how many files change, also those hidden by the filter."""
        return sum(file.changes for file in self._files)

    def _resolve(self) -> tuple[ResolvedFile, ...]:
        """Return where every file goes under the current decisions."""
        return resolve_files(
            [state.plan for state in self._states],
            [state.decision for state in self._states],
            exists=self._path_is_taken,
            previous=self._files,
        )

    def _path_is_taken(self, path: Path) -> bool:
        """Report whether a path exists, asking the disk once while the screen is open."""
        if path not in self._path_checks:
            self._path_checks[path] = path_exists(path)
        return self._path_checks[path]

    # Facts about the files

    @property
    def _sorts(self) -> bool:
        """Report whether files go to a project, which a person can also ask for in `clean`."""
        return self._plan.sorts or self._has_other_projects

    @property
    def _has_other_projects(self) -> bool:
        """Report whether a file has another project than the run gave it."""
        return any(
            state.choices.project_name != starting.project_name
            for state, starting in zip(self._states, self._starting_choices, strict=True)
        )

    @property
    def _selected_file(self) -> int | None:
        """Return the place in the plan of the selected file, or None for a path not found."""
        selected = self._list.selected
        return selected if selected is not None and selected < len(self._files) else None

    def _folder_paths(self, index: int) -> tuple[Path, ...]:
        """Return the folders a file can go to, ending with the one it is in."""
        return self._planner.folder_choices(index, self._states[index].choices)

    def _offered_name(self, index: int) -> str:
        """Return the name to start editing from."""
        return self._states[index].replaced_name or name_when_included(self._files[index])

    def _gets_clean_name(self, index: int) -> bool:
        """Report whether a file's name comes from cleaning it."""
        choices = self._states[index].choices
        return choices.typed_name is None and self._planner.cleans(index, choices)

    def _has_folder_choices(self, index: int) -> bool:
        """Report whether a file can go anywhere but where it is."""
        return len(self._folder_paths(index)) > 1

    def _folder_options(self, index: int) -> tuple[FolderOption, ...]:
        """Describe the folders from `_folder_paths` for the details pane."""
        project = self._states[index].plan.project
        if project is None:
            return ()
        return (
            *(
                FolderOption(label=self._labels.folder(match.path, project=project), match=match)
                for match in self._states[index].plan.folders
            ),
            *(
                FolderOption(label=self._labels.folder(folder, project=project), is_picked=True)
                for folder in self._folder_paths(index)[len(self._states[index].plan.folders) : -1]
            ),
            FolderOption(label=STAY_HERE_LABEL),
        )

    def _group(self, index: int) -> str:
        """Return the group a file shows in now."""
        group = self._groups[index]
        file = self._files[index]
        # These headings say that a file stays, which ends when a person or another file changes it
        starts_to_change = {
            NO_FOLDER_GROUP: file.decision.left is not LeftReason.NO_FOLDER,
            NO_CHANGE_GROUP: file.changes,
        }
        return READY_GROUP if starts_to_change.get(group, False) else group

    # Drawing

    def _row(self, index: int) -> ListRow:
        """Build the list row for one file."""
        return self._labels.file_row(
            self._files[index],
            index=index,
            group=self._group(index),
            is_cleaned=self._gets_clean_name(index),
        )

    def _ordered_rows(self) -> list[ListRow]:
        """Return the rows group by group, in plan order within each group."""
        rows_by_group: dict[str, list[ListRow]] = {group: [] for group in GROUPS}
        for _, row in sorted(self._rows.items()):
            rows_by_group[row.group].append(row)
        return [*(row for rows in rows_by_group.values() for row in rows), *self._not_found_rows]

    def _title(self) -> str:
        """Say what is reviewed, and how many files the filter hides."""
        return self._labels.title(
            unassigned_count=sum(state.plan.needs_project for state in self._states),
            filter_text=self._filter.text,
            hidden_count=self._list.hidden_count,
        )

    def _details(self, *, rows: int) -> RenderableType:
        """Explain the selected file, below the field being typed in."""
        if isinstance(self._mode, FolderSearch | OptionsPanel):
            self._mode.rows = rows
            return self._mode
        index = self._selected_file
        if isinstance(self._mode, ProjectPicker | DatePicker) and index is not None:
            self._mode.rows = rows - 1
            return Group(LabeledLine("Now", self._states[index].plan.source.name), self._mode)

        details: SizedDetails | TextDetails
        selected = self._list.selected
        if index is not None:
            details = self._file_details(index, rows=rows)
        elif selected is not None:
            path = self._plan.not_found[selected - len(self._files)]
            details = TextDetails(PATH_NOT_FOUND_MESSAGE, values=(("Path", str(path)),))
        else:
            details = TextDetails(NO_NAME_MATCHES_MESSAGE)

        match self._mode:
            case _Renaming(typed=typed, error=error):
                return EditedField("Name", typed=typed, message=error, details=details)
            case ListFilter(typed=typed):
                return EditedField("Filter", typed=typed, message=None, details=details)
            case _ if (problem := self._problem or self._closing.message) is not None:
                return ProblemDetails(problem, details=details)
            case _:
                return details

    def _file_details(self, index: int, *, rows: int) -> SizedDetails | TextDetails:
        """Explain one file, or say how to start when it has no project."""
        plan = self._states[index].plan
        if plan.needs_project:
            values = [("Now", plan.source.name)]
            if new_name := self._rows[index].new_name:
                values.append(("Clean", new_name))
            return TextDetails(CHOOSE_PROJECT_MESSAGE, values=tuple(values))
        details = FileDetails(
            file=self._files[index],
            options=self._folder_options(index),
            chosen=self._states[index].folder_place,
            rows=rows,
        )
        if not self._labels.names_projects:
            return details
        label = NO_PROJECT_LABEL if plan.project is None else plan.project.name
        return ProjectFileDetails(project=label, details=details, rows=rows)

    def _key_line(self) -> str:
        """Name the keys that do something now."""
        if isinstance(self._mode, OptionsPanel):
            if self._mode.is_typing:
                return RENAME_KEYS
            return EDIT_OPTION_KEYS if self._mode.takes_text else CHANGE_OPTION_KEYS
        if self._mode is not None:
            return _KEYS_WHILE_OPEN[type(self._mode)]
        if self._closing.is_asking:
            return ANSWER_KEYS

        index = self._selected_file
        return list_keys(
            change_count=self._change_count,
            is_filtered=bool(self._filter.text),
            selected=None if index is None else self._files[index],
            has_folder_choices=index is not None and self._has_folder_choices(index),
            can_choose_project=bool(self._planner.listings),
            is_cleaned=index is not None and self._gets_clean_name(index),
        )
