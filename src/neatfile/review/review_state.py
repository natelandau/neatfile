"""Hold a run's planned changes while a person reviews them, and change them key by key."""

from dataclasses import dataclass, field, replace
from pathlib import Path

from rich.console import Group, RenderableType

from neatfile.features import (
    ProjectCatalog,
    resolve_files,
    starting_decision,
    starting_decisions,
)
from neatfile.features.cleaning import portable_name
from neatfile.models import Decision, FilePlan, LeftReason, ResolvedFile, RunPlan
from neatfile.models.file import split_extension
from neatfile.projects import UnusableSettingsError
from neatfile.utils.paths import path_exists

from .file_details import (
    CHOOSE_PROJECT_MESSAGE,
    CHOOSE_PROJECT_OR_CLEAN_MESSAGE,
    PATH_NOT_FOUND_MESSAGE,
    STAY_HERE_LABEL,
    UNREADABLE_FILE_MESSAGE,
    UNUSABLE_NAME_MESSAGE,
    EditedField,
    FileDetails,
    FolderOption,
    LabeledLine,
    ProjectFileDetails,
    SizedDetails,
    TextDetails,
)
from .file_list import FileList, ListRow
from .folder_search import FolderSearch
from .layout import ListColumns, details_rows, two_panes
from .list_filter import NO_NAME_MATCHES_MESSAGE, ListFilter, ListKey
from .project_picker import (
    CLEAN_ONLY_LABEL,
    Assignment,
    ProjectChoice,
    ProjectPicker,
    WithoutProject,
)
from .review_labels import (
    ALL_FILES_GROUP,
    APPLY_HINT,
    CHOOSE_PROJECT_KEYS,
    FILE_HINT,
    FILTER_KEYS,
    FIND_FOLDER_KEYS,
    GROUPS,
    NO_FOLDER_GROUP,
    READY_GROUP,
    RENAME_FILES_HINT,
    RENAME_KEYS,
    ReviewLabels,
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
class _FolderChoices:
    """Hold which folders a person picked for one file, and which choice is current."""

    picked: list[Path] = field(default_factory=list)
    place: int = 0


class ReviewState:
    """Show every planned change of a run and let a person change each one before files move."""

    def __init__(self, plan: RunPlan, *, catalog: ProjectCatalog | None = None) -> None:
        """Start from the plan's own choices, with the first file selected.

        Args:
            plan (RunPlan): What was planned for every file.
            catalog (ProjectCatalog | None): The projects a person can choose from for each file, or
                None when every file keeps the project it has.
        """
        self._plan = plan
        self._plans = list(plan.files)
        self._catalog = catalog
        self._typed_names: dict[int, str] = {}
        self._last_choice: Assignment | None = None
        self._path_checks: dict[Path, bool] = {}
        self._labels = ReviewLabels(plan, names_projects=catalog is not None)
        self._decisions = list(starting_decisions(plan, attended=True))
        self._files: tuple[ResolvedFile, ...] = ()
        self._files = self._resolve()
        self._change_count = self._count_changes()
        self._apply_hint = self._choose_apply_hint()
        self._choices = [_FolderChoices() for _ in self._plans]
        # A file keeps its place in the list, so its group is settled when it first shows
        self._groups = {
            index: opening_group(file) if catalog is None else ALL_FILES_GROUP
            for index, file in enumerate(self._files)
            if file.changes or file.plan.needs_folder or catalog is not None
        }
        self._rows = {index: self._row(index) for index in self._groups}
        self._not_found_rows = self._labels.not_found_rows()
        self._list = FileList(self._ordered_rows())
        self._filter = ListFilter(self._list)
        self._mode: _Renaming | FolderSearch | ProjectPicker | ListFilter | None = None

    @property
    def plan(self) -> RunPlan:
        """Return the plan of the run, with what is planned for each file in its current project."""
        return replace(self._plan, files=tuple(self._plans))

    @property
    def files(self) -> tuple[ResolvedFile, ...]:
        """Return where every file of the plan goes, in plan order."""
        return self._files

    @property
    def decisions(self) -> tuple[Decision, ...]:
        """Return the decision for every file of the plan, in plan order."""
        return tuple(self._decisions)

    def press(self, key: str) -> ScreenOutcome | None:
        """Change the state for one key.

        Args:
            key (str): A key name from `ScreenModel.press`, or the typed character itself.

        Returns:
            ScreenOutcome | None: How the screen closes, or None to stay open.
        """
        if key == "interrupt":
            return ScreenOutcome.INTERRUPT
        match self._mode:
            case _Renaming() as renaming:
                self._press_while_renaming(key, renaming)
            case FolderSearch() as search:
                self._press_while_finding(key, search)
            case ProjectPicker() as picker:
                self._press_while_choosing_project(key, picker)
            case ListFilter() as list_filter:
                if not list_filter.press(key):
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
            columns=SORT_COLUMNS if self._plan.sorts else CLEAN_COLUMNS,
        )

    # Keys

    def _press_in_list(self, key: str) -> ScreenOutcome | None:
        """Move, close, or change the selected file."""
        if key == "enter" and self._change_count:
            return ScreenOutcome.APPLY
        match self._filter.press_in_list(key):
            case ListKey.CLOSE:
                return ScreenOutcome.CLOSE
            case ListKey.START_FILTERING:
                self._mode = self._filter
            case ListKey.UNHANDLED:
                self._press_on_file(key)
        return None

    def _press_on_file(self, key: str) -> None:
        """Change the selected file, or do nothing when no file is selected."""
        index = self._selected_file
        if index is None:
            return
        if key == "p" and self._catalog is not None:
            self._open_picker(index)
            return
        if self._plans[index].needs_project and not self._can_clean:
            return
        match key:
            case "space":
                self._toggle(index)
            case "left" | "right" if self._has_folder_choices(index):
                step = 1 if key == "right" else -1
                last_place = len(self._folder_paths(index)) - 1
                place = min(max(self._choices[index].place + step, 0), last_place)
                # At either end there is no other folder to choose, so a skipped file stays skipped
                if place != self._choices[index].place:
                    self._choose_folder(index, place=place)
            case "e":
                name = name_when_included(self._files[index])
                self._mode = _Renaming(TextInput(text=name, cursor=len(split_extension(name)[0])))
            case "f" if (project := self._plans[index].project) is not None:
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
                self._rename(index, text=renaming.typed.text, name=name)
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
                self._pick_folder(index, folder)

    def _press_while_choosing_project(self, key: str, picker: ProjectPicker) -> None:
        """Change the search, and give the file the selected project on Enter if it can be used."""
        if key == "escape":
            self._mode = None
        elif key != "enter":
            picker.press(key)
        elif (choice := picker.selected) is not None and (index := self._selected_file) is not None:
            if choice == self._assignment(index):
                self._mode = None
                self._remember_choice(choice)
                if self._decisions[index].left is LeftReason.SKIPPED:
                    self._skip_or_include(index)
                return
            picker.error = self._assign(index, choice)
            if picker.error is None:
                self._mode = None
                self._remember_choice(choice)

    def _open_picker(
        self, index: int, *, current: Assignment | None = None, error: str | None = None
    ) -> None:
        """List what can happen to a file, starting on what it has now or on the last choice.

        Args:
            index (int): The file's place in the plan.
            current (Assignment | None): The entry to start on instead.
            error (str | None): Why that entry cannot be used, if it cannot.
        """
        if self._catalog is None:
            return
        if current is None:
            assignment = self._assignment(index)
            is_untouched = assignment is WithoutProject.UNTOUCHED
            current = self._last_choice if is_untouched else assignment
        picker = ProjectPicker(
            self._catalog.listings, current=current, offers_clean_only=self._can_clean
        )
        picker.error = error
        self._mode = picker

    def _remember_choice(self, choice: Assignment) -> None:
        """Offer a choice first for the next file, unless it only took something away."""
        if choice is not WithoutProject.UNTOUCHED:
            self._last_choice = choice

    # Changes

    def _rename(self, index: int, *, text: str, name: str) -> None:
        """Give a file the name a person accepted.

        Args:
            index (int): The file's place in the plan.
            text (str): The name exactly as it was in the field.
            name (str): The same name, made safe for every system.
        """
        plan = self._plans[index]
        keeps_current = plan.needs_project and text == plan.source.name
        if keeps_current:
            self._typed_names.pop(index, None)
        # A name accepted as it was offered still follows the settings of the next project
        elif text != name_when_included(self._files[index]):
            self._typed_names[index] = name
        if plan.needs_project:
            if keeps_current:
                self._assign(index, WithoutProject.UNTOUCHED)
            else:
                self._clean_only(index)
        else:
            self._decide(index, replace(self._decisions[index], name=name, left=None))

    def _assignment(self, index: int) -> Assignment:
        """Return what a person chose for a file, or that it is untouched."""
        plan = self._plans[index]
        if plan.project is not None:
            return ProjectChoice(plan.project.name)
        return WithoutProject.CLEAN_ONLY if plan.is_clean_only else WithoutProject.UNTOUCHED

    def _plan_as(self, index: int, assignment: Assignment) -> FilePlan:
        """Plan a file again, with the name a person typed for it earlier.

        Raises:
            OSError: If the file cannot be read.
            UnusableSettingsError: If the settings for the file cannot be used in this run.
        """
        source = self._plans[index].source
        typed_name = self._typed_names.get(index)
        if typed_name == source.name and not isinstance(assignment, ProjectChoice):
            # A person kept this name for a project, which says nothing about cleaning it later
            typed_name = None
        if self._catalog is None or assignment is WithoutProject.UNTOUCHED:
            untouched = self._plan.files[index]
            if typed_name is None or not self._can_clean:
                return untouched
            return replace(untouched, suggested_name=typed_name)
        if isinstance(assignment, ProjectChoice):
            plan = self._catalog.plan_file(source, project_name=assignment.name)
        else:
            plan = self._catalog.clean_file(source)
        return plan if typed_name is None else replace(plan, name=typed_name, removed_words=())

    def _assign(self, index: int, assignment: Assignment) -> str | None:
        """Start a file over with another assignment, or say why it keeps the one it has."""
        try:
            plan = self._plan_as(index, assignment)
        except UnusableSettingsError as error:
            return str(error)
        except OSError as error:
            # The file can be deleted or become unreadable while the screen is open
            return UNREADABLE_FILE_MESSAGE.format(reason=error)
        self._plans[index] = plan
        # Folders picked for the earlier plan do not carry over
        self._choices[index] = _FolderChoices()
        self._decide(index, starting_decision(plan, attended=True))
        return None

    def _clean_only(self, index: int) -> None:
        """Clean a file in its folder, or show the problem in the list where another choice can be made."""
        problem = self._assign(index, WithoutProject.CLEAN_ONLY)
        if problem is not None:
            # The list offers a typed name also when the file cannot be cleaned now
            self._assign(index, WithoutProject.UNTOUCHED)
            self._open_picker(index, current=WithoutProject.CLEAN_ONLY, error=problem)

    def _toggle(self, index: int) -> None:
        """Take a file out of the run or put it in, cleaning it in its folder when it has no project."""
        plan = self._plans[index]
        if plan.needs_project:
            self._clean_only(index)
        elif self._catalog is not None and plan.is_clean_only:
            self._assign(index, WithoutProject.UNTOUCHED)
        else:
            self._skip_or_include(index)

    def _skip_or_include(self, index: int) -> None:
        """Leave a file alone, or give it back what it had."""
        plan, decision = self._plans[index], self._decisions[index]
        if decision.left is LeftReason.NO_FOLDER:
            decision = replace(decision, name=plan.name, left=None)
        elif decision.left is not None:
            decision = replace(decision, left=None)
        elif plan.needs_folder and not self._choices[index].picked and decision.name == plan.name:
            decision = replace(decision, name=plan.source.name, left=LeftReason.NO_FOLDER)
        else:
            decision = replace(decision, left=LeftReason.SKIPPED)
        self._decide(index, decision)

    def _choose_folder(self, index: int, *, place: int) -> None:
        """Send a file to one of its folder choices, and include it."""
        self._choices[index].place = place
        self._decide(
            index,
            Decision(
                name=name_when_included(self._files[index]), folder=self._folder_paths(index)[place]
            ),
        )

    def _pick_folder(self, index: int, folder: Path) -> None:
        """Send a file to a folder found by searching, and keep that folder as a choice."""
        paths = self._folder_paths(index)
        if folder not in paths:
            self._choices[index].picked.append(folder)
            paths = self._folder_paths(index)
        self._choose_folder(index, place=paths.index(folder))

    def _decide(self, index: int, decision: Decision) -> None:
        """Change one file, then settle every name clash again."""
        previous = self._files
        self._decisions[index] = decision
        self._files = self._resolve()
        for place, (old, new) in enumerate(zip(previous, self._files, strict=True)):
            if new.changes:
                # Another file's change can make this one change, and no file changes unseen
                self._groups.setdefault(place, READY_GROUP)
            if place == index or (new is not old and place in self._groups and new != old):
                self._rows[place] = self._row(place)
        self._change_count = self._count_changes()
        self._apply_hint = self._choose_apply_hint()
        self._list.replace_rows(self._ordered_rows())

    def _count_changes(self) -> int:
        """Return how many files Enter changes, also those hidden by the filter."""
        return sum(file.changes for file in self._files)

    def _resolve(self) -> tuple[ResolvedFile, ...]:
        """Return where every file goes under the current decisions."""
        return resolve_files(
            self._plans,
            self._decisions,
            exists=self._path_is_taken,
            previous=self._files,
        )

    def _path_is_taken(self, path: Path) -> bool:
        """Report whether a path exists, asking the disk once while the screen is open."""
        if path not in self._path_checks:
            self._path_checks[path] = path_exists(path)
        return self._path_checks[path]

    # Facts about the files

    def _choose_apply_hint(self) -> str:
        """Choose the hint for what Enter does to the files that change."""
        if not self._plan.sorts:
            return RENAME_FILES_HINT
        has_cleaned = any(file.changes and file.plan.is_clean_only for file in self._files)
        return APPLY_HINT if has_cleaned else FILE_HINT

    @property
    def _can_clean(self) -> bool:
        """Report whether a file can be cleaned without a project."""
        return self._catalog is not None and self._catalog.can_clean

    @property
    def _selected_file(self) -> int | None:
        """Return the place in the plan of the selected file, or None for a path not found."""
        selected = self._list.selected
        return selected if selected is not None and selected < len(self._files) else None

    def _folder_paths(self, index: int) -> list[Path]:
        """Return the folders a file can go to, ending with the one it is in."""
        plan = self._plans[index]
        matched = [folder.path for folder in plan.folders]
        return [*matched, *self._choices[index].picked, plan.source.parent]

    def _has_folder_choices(self, index: int) -> bool:
        """Report whether a file can go anywhere but where it is."""
        return len(self._folder_paths(index)) > 1

    def _folder_options(self, index: int) -> tuple[FolderOption, ...]:
        """Describe the folders from `_folder_paths` for the details pane."""
        project = self._plans[index].project
        if project is None:
            return ()
        return (
            *(
                FolderOption(label=self._labels.folder(match.path, project=project), match=match)
                for match in self._plans[index].folders
            ),
            *(
                FolderOption(label=self._labels.folder(folder, project=project), is_picked=True)
                for folder in self._choices[index].picked
            ),
            FolderOption(label=STAY_HERE_LABEL),
        )

    def _group(self, index: int) -> str:
        """Return the group a file shows in now."""
        group = self._groups[index]
        decision = self._files[index].decision
        # Once a person takes up an unmatched file, it is no longer a file that stays put
        if group == NO_FOLDER_GROUP and decision.left is not LeftReason.NO_FOLDER:
            return READY_GROUP
        return group

    # Drawing

    def _row(self, index: int) -> ListRow:
        """Build the list row for one file."""
        return self._labels.file_row(
            self._files[index],
            index=index,
            group=self._group(index),
            has_typed_name=index in self._typed_names,
        )

    def _ordered_rows(self) -> list[ListRow]:
        """Return the rows group by group, in plan order within each group."""
        rows_by_group: dict[str, list[ListRow]] = {group: [] for group in GROUPS}
        for _, row in sorted(self._rows.items()):
            rows_by_group[row.group].append(row)
        return [*(row for rows in rows_by_group.values() for row in rows), *self._not_found_rows]

    def _title(self) -> str:
        """Say what is reviewed, and how many files the list leaves out."""
        return self._labels.title(
            unchanged_count=len(self._files) - len(self._rows),
            unassigned_count=sum(plan.needs_project for plan in self._plans),
            filter_text=self._filter.text,
            hidden_count=self._list.hidden_count,
        )

    def _details(self, *, rows: int) -> RenderableType:
        """Explain the selected file, below the field being typed in."""
        if isinstance(self._mode, FolderSearch):
            self._mode.rows = rows
            return self._mode
        index = self._selected_file
        if isinstance(self._mode, ProjectPicker) and index is not None:
            self._mode.rows = rows - 1
            return Group(LabeledLine("Now", self._plans[index].source.name), self._mode)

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
            case _:
                return details

    def _file_details(self, index: int, *, rows: int) -> SizedDetails | TextDetails:
        """Explain one file, or say how to start when it has no project."""
        plan = self._plans[index]
        if plan.needs_project:
            message = CHOOSE_PROJECT_OR_CLEAN_MESSAGE if self._can_clean else CHOOSE_PROJECT_MESSAGE
            values = [("Now", plan.source.name)]
            if new_name := self._rows[index].new_name:
                values.append(("Clean", new_name))
            return TextDetails(message, values=tuple(values))
        details = FileDetails(
            file=self._files[index],
            options=self._folder_options(index),
            chosen=self._choices[index].place,
            rows=rows,
        )
        if self._catalog is None:
            return details
        label = CLEAN_ONLY_LABEL if plan.project is None else plan.project.name
        return ProjectFileDetails(project=label, details=details, rows=rows)

    def _key_line(self) -> str:
        """Name the keys that do something now."""
        match self._mode:
            case _Renaming():
                return RENAME_KEYS
            case FolderSearch():
                return FIND_FOLDER_KEYS
            case ProjectPicker():
                return CHOOSE_PROJECT_KEYS
            case ListFilter():
                return FILTER_KEYS

        index = self._selected_file
        return list_keys(
            change_count=self._change_count,
            apply_hint=self._apply_hint,
            is_filtered=bool(self._filter.text),
            selected=None if index is None else self._files[index],
            has_folder_choices=index is not None and self._has_folder_choices(index),
            can_choose_project=self._catalog is not None,
            can_clean_only=self._can_clean,
        )
