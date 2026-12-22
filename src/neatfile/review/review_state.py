"""Hold a run's planned changes while a person reviews them, and change them key by key."""

from dataclasses import dataclass, field, replace
from pathlib import Path

from rich.console import RenderableType

from neatfile.features import resolve_files, starting_decisions
from neatfile.features.cleaning import portable_name
from neatfile.models import Decision, LeftReason, ResolvedFile, RunPlan
from neatfile.models.file import split_extension
from neatfile.utils.paths import path_exists

from .file_details import (
    PATH_NOT_FOUND_MESSAGE,
    STAY_HERE_LABEL,
    UNUSABLE_NAME_MESSAGE,
    EditedField,
    FileDetails,
    FolderOption,
    TextDetails,
)
from .file_list import FileList, ListRow
from .folder_search import FolderSearch
from .layout import details_rows, two_panes
from .list_filter import NO_NAME_MATCHES_MESSAGE, ListFilter, ListKey
from .review_labels import (
    FILTER_KEYS,
    FIND_FOLDER_KEYS,
    GROUPS,
    READY_GROUP,
    RENAME_KEYS,
    ReviewLabels,
    list_keys,
    name_when_included,
    opening_group,
)
from .screen_model import ScreenOutcome
from .text_input import TextInput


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

    def __init__(self, plan: RunPlan, *, keep_backup: bool):
        """Start from the plan's own choices, with the first file selected.

        Args:
            plan (RunPlan): What was planned for every file.
            keep_backup (bool): Whether a file that a change replaces is backed up.
        """
        self._plan = plan
        self._keep_backup = keep_backup
        self._path_checks: dict[Path, bool] = {}
        self._labels = ReviewLabels(plan)
        self._decisions = list(starting_decisions(plan, attended=True))
        self._files: tuple[ResolvedFile, ...] = ()
        self._files = self._resolve()
        self._change_count = self._count_changes()
        self._choices = [_FolderChoices() for _ in plan.files]
        # A file keeps its place in the list, so its group is settled when it first shows
        self._groups = {
            index: opening_group(file)
            for index, file in enumerate(self._files)
            if file.changes or file.plan.needs_folder
        }
        self._rows = {index: self._row(index) for index in self._groups}
        self._not_found_rows = self._labels.not_found_rows()
        self._list = FileList(self._ordered_rows())
        self._filter = ListFilter(self._list)
        self._mode: _Renaming | FolderSearch | ListFilter | None = None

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
            details=self._details(rows=details_rows(width=width, height=height)),
            keys=self._key_line(),
            width=width,
            height=height,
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
        match key:
            case "space":
                self._skip_or_include(index)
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
            case "f" if self._plan.project is not None:
                self._mode = FolderSearch(self._plan.project)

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
                self._decide(index, replace(self._decisions[index], name=name, left=None))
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

    # Changes

    def _skip_or_include(self, index: int) -> None:
        """Leave a file alone, or give it back what it had."""
        plan, decision = self._plan.files[index], self._decisions[index]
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
        self._list.replace_rows(self._ordered_rows())

    def _count_changes(self) -> int:
        """Return how many files Enter changes, also those hidden by the filter."""
        return sum(file.changes for file in self._files)

    def _resolve(self) -> tuple[ResolvedFile, ...]:
        """Return where every file goes under the current decisions."""
        return resolve_files(
            self._plan.files,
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

    @property
    def _selected_file(self) -> int | None:
        """Return the place in the plan of the selected file, or None for a path not found."""
        selected = self._list.selected
        return selected if selected is not None and selected < len(self._files) else None

    def _folder_paths(self, index: int) -> list[Path]:
        """Return the folders a file can go to, ending with the one it is in."""
        plan = self._plan.files[index]
        matched = [folder.path for folder in plan.folders]
        return [*matched, *self._choices[index].picked, plan.source.parent]

    def _has_folder_choices(self, index: int) -> bool:
        """Report whether a file can go anywhere but where it is."""
        return len(self._folder_paths(index)) > 1

    def _folder_options(self, index: int) -> tuple[FolderOption, ...]:
        """Describe the folders from `_folder_paths` for the details pane."""
        if self._plan.project is None:
            return ()
        return (
            *(
                FolderOption(label=self._labels.folder(match.path), match=match)
                for match in self._plan.files[index].folders
            ),
            *(
                FolderOption(label=self._labels.folder(folder), is_picked=True)
                for folder in self._choices[index].picked
            ),
            FolderOption(label=STAY_HERE_LABEL),
        )

    def _group(self, index: int) -> str:
        """Return the group a file shows in now."""
        file = self._files[index]
        # Once a person takes up an unmatched file, it is no longer a file that stays put
        if file.plan.needs_folder and file.decision.left is not LeftReason.NO_FOLDER:
            return READY_GROUP
        return self._groups[index]

    # Drawing

    def _row(self, index: int) -> ListRow:
        """Build the list row for one file."""
        return self._labels.file_row(self._files[index], index=index, group=self._group(index))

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
            filter_text=self._filter.text,
            hidden_count=self._list.hidden_count,
        )

    def _details(self, *, rows: int) -> RenderableType:
        """Explain the selected file, below the field being typed in."""
        if isinstance(self._mode, FolderSearch):
            self._mode.rows = rows
            return self._mode

        details: FileDetails | TextDetails
        selected = self._list.selected
        if (index := self._selected_file) is not None:
            details = FileDetails(
                file=self._files[index],
                options=self._folder_options(index),
                chosen=self._choices[index].place,
                keep_backup=self._keep_backup,
                rows=rows,
            )
        elif selected is not None:
            path = self._plan.not_found[selected - len(self._files)]
            details = TextDetails(PATH_NOT_FOUND_MESSAGE, label="Path", value=str(path))
        else:
            details = TextDetails(NO_NAME_MATCHES_MESSAGE)

        match self._mode:
            case _Renaming(typed=typed, error=error):
                return EditedField("Name", typed=typed, message=error, details=details)
            case ListFilter(typed=typed):
                return EditedField("Filter", typed=typed, message=None, details=details)
            case _:
                return details

    def _key_line(self) -> str:
        """Name the keys that do something now."""
        match self._mode:
            case _Renaming():
                return RENAME_KEYS
            case FolderSearch():
                return FIND_FOLDER_KEYS
            case ListFilter():
                return FILTER_KEYS

        index = self._selected_file
        return list_keys(
            change_count=self._change_count,
            sorts=self._plan.project is not None,
            is_filtered=bool(self._filter.text),
            selected=None if index is None else self._files[index],
            has_folder_choices=index is not None and self._has_folder_choices(index),
        )
