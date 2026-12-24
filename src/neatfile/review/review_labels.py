"""Word the list rows, the title, and the key hints of the review screen."""

from pathlib import Path

from neatfile.models import Decision, LeftReason, Project, ResolvedFile, RunPlan
from neatfile.utils.paths import display_path
from neatfile.views.result_trees import count_files, folder_label
from neatfile.views.results import NAME_UNCHANGED_MESSAGE, reason_lines

from .file_list import ListRow
from .project_picker import NO_PROJECT_LABEL

WORTH_A_LOOK_GROUP = "Worth a look"
READY_GROUP = "Ready"
NO_FOLDER_GROUP = "No folder found, will stay put"
NO_CHANGE_GROUP = "No change needed"
NOT_FOUND_GROUP = "Not found"
# The only group of files when a person chooses their projects, so a choice never moves a file
ALL_FILES_GROUP = ""
# The groups in the order the list shows them
GROUPS = (
    ALL_FILES_GROUP,
    WORTH_A_LOOK_GROUP,
    READY_GROUP,
    NO_FOLDER_GROUP,
    NO_CHANGE_GROUP,
    NOT_FOUND_GROUP,
)

SKIPPED_LABEL = "skipped"
NO_CHANGE_LABEL = "no change"
ALREADY_CLEAN_LABEL = "already clean"
NO_FOLDER_LABEL = "no folder found"
UNASSIGNED_COUNT_LABEL = "{count} with no project"
FILTER_LABEL = "filter hides {count}: {text}"

RENAME_KEYS = "⏎ accept  esc cancel"
FIND_FOLDER_KEYS = "⏎ choose  ↑↓ select  pgup pgdn page  esc cancel"
CHOOSE_DATE_KEYS = "⏎ choose  ↑↓ select  type a date  esc cancel"
CHOOSE_PROJECT_KEYS = "⏎ choose  ↑↓ select  type to narrow  esc cancel"
CHANGE_OPTION_KEYS = "↑↓ select  ←→ change  r default  esc close"
EDIT_OPTION_KEYS = "↑↓ select  ⏎ edit  r default  esc close"
FILTER_KEYS = "⏎ keep filter  ↑↓ select  esc clear"
FILE_HINT = "⏎ File {count}"
RENAME_FILES_HINT = "⏎ Rename {count}"
APPLY_HINT = "⏎ Apply {count}"
NOTHING_INCLUDED_HINT = "⏎ Nothing included"
CHOOSE_FOLDER_HINT = "←→ folder"
FIND_FOLDER_HINT = "f find folder"
CHOOSE_PROJECT_HINT = "p project"
CHOOSE_OPTIONS_HINT = "o options"
CLEAN_HINT = "c clean"
CHOOSE_DATE_HINT = "d date"
KEEP_NAME_HINT = "c keep name"
RENAME_HINT = "e rename"


def has_name_clash(file: ResolvedFile) -> bool:
    """Report whether another file already has the name this one wants.

    Args:
        file (ResolvedFile): The file as it is resolved now.

    Returns:
        bool: True when the file got a number or replaces an existing file.
    """
    return file.numbered_from is not None or file.replaces_existing


def opening_group(file: ResolvedFile) -> str:
    """Choose the group a file belongs to before anyone changes it.

    Args:
        file (ResolvedFile): The file as it is resolved when the screen opens.

    Returns:
        str: The group's heading.
    """
    plan = file.plan
    if plan.needs_folder:
        return NO_FOLDER_GROUP
    if not file.changes:
        return NO_CHANGE_GROUP
    has_two_dates = plan.date is not None and plan.date.other_reading is not None
    is_uncertain = plan.tied_count > 0 or has_two_dates or has_name_clash(file)
    return WORTH_A_LOOK_GROUP if is_uncertain else READY_GROUP


def is_untouched(decision: Decision) -> bool:
    """Report whether a file stays as it is until a person asks for a change.

    Args:
        decision (Decision): What happens to the file now.

    Returns:
        bool: True for a file without a project or a matching folder that nobody changed.
    """
    return decision.left in {LeftReason.NO_PROJECT, LeftReason.NO_FOLDER}


def name_when_included(file: ResolvedFile) -> str:
    """Return the name a file has, or would get if it were included.

    Args:
        file (ResolvedFile): The file as it is resolved now.

    Returns:
        str: The filename, before any number.
    """
    if file.plan.needs_project:
        return file.plan.suggested_name or file.plan.source.name
    # A file without a folder starts with its current name, so its new name is only in the plan
    is_unmatched = file.decision.left is LeftReason.NO_FOLDER
    return (file.plan.suggested_name or file.plan.name) if is_unmatched else file.decision.name


def list_keys(
    *,
    change_count: int,
    apply_hint: str,
    is_filtered: bool,
    selected: ResolvedFile | None,
    has_folder_choices: bool,
    can_choose_project: bool,
    is_cleaned: bool,
) -> str:
    """Name the keys that do something in the list.

    Args:
        change_count (int): How many files Enter changes.
        apply_hint (str): What Enter does, with a place for the count.
        is_filtered (bool): Whether a filter hides files.
        selected (ResolvedFile | None): The selected file, or None when no file can be changed.
        has_folder_choices (bool): Whether the selected file can go to more than one folder.
        can_choose_project (bool): Whether there is a project to choose.
        is_cleaned (bool): Whether the selected file gets a clean name.

    Returns:
        str: The hints, with two spaces between them.
    """
    hints = [apply_hint.format(count=change_count) if change_count else NOTHING_INCLUDED_HINT]
    if is_filtered:
        # First, because without it the only way out that a narrow terminal names is to quit
        hints.append("esc clear filter")
    if selected is not None:
        hints.extend([KEEP_NAME_HINT if is_cleaned else CLEAN_HINT, CHOOSE_DATE_HINT])
        if can_choose_project:
            hints.append(CHOOSE_PROJECT_HINT)
        hints.append(CHOOSE_OPTIONS_HINT)
        if has_folder_choices:
            hints.append(CHOOSE_FOLDER_HINT)
        if not is_untouched(selected.decision):
            hints.append("space skip" if selected.included else "space include")
        hints.append(RENAME_HINT)
        if selected.plan.project is not None:
            hints.append(FIND_FOLDER_HINT)
    hints.extend(["/ filter", "q quit"])
    return "  ".join(hints)


def title_with_filter(title: str, *, filter_text: str, hidden_count: int) -> str:
    """Add the filter to a screen's title, so a person sees that files are hidden.

    Args:
        title (str): What the screen is about.
        filter_text (str): The filter, or an empty string for none.
        hidden_count (int): How many files the filter hides.

    Returns:
        str: The title, not yet safe to print.
    """
    if not filter_text:
        return title
    return f"{title} · {FILTER_LABEL.format(count=hidden_count, text=filter_text)}"


class ReviewLabels:
    """Word everything the review screen says about the files of one run.

    Attributes:
        names_projects (bool): Whether each row names its project, because files differ in it.
    """

    def __init__(self, plan: RunPlan, *, names_projects: bool) -> None:
        """Name the project, or the folder that all files are in.

        Args:
            plan (RunPlan): What was planned for every file.
            names_projects (bool): Whether each row names its project, because files differ in it.
        """
        self._plan = plan
        self.names_projects = names_projects
        self._folder_names: dict[tuple[Path, Project], str] = {}
        folders = {file.source.parent for file in plan.files}
        self._subject = ""
        project = next((file.project for file in plan.files), None)
        if project is not None:
            self._subject = project.name
        elif len(folders) == 1:
            self._subject = folder_label(folders.pop(), None)

    def folder(self, folder: Path, *, project: Project) -> str:
        """Name a folder, working it out once because a large run shows few folders on many rows.

        Args:
            folder (Path): The folder's absolute path.
            project (Project): The project of the file that goes there.

        Returns:
            str: The name, not yet safe to print.
        """
        key = (folder, project)
        if key not in self._folder_names:
            self._folder_names[key] = folder_label(folder, project)
        return self._folder_names[key]

    def file_row(self, file: ResolvedFile, *, index: int, group: str, is_cleaned: bool) -> ListRow:
        """Build the list row for one file.

        Args:
            file (ResolvedFile): The file as it is resolved now.
            index (int): The file's place in the plan.
            group (str): The heading the row belongs under.
            is_cleaned (bool): Whether the new name comes from cleaning the current one.

        Returns:
            ListRow: The row.
        """
        date = file.plan.date
        changes = file.changes
        current_name = file.plan.source.name
        new_name = file.destination.name if file.included else name_when_included(file)
        needs_attention = has_name_clash(file)
        project = ""
        if self.names_projects:
            needs_attention = file.included and bool(reason_lines(file))
            if file.plan.project is not None:
                project = file.plan.project.name
            elif file.plan.is_renamed_only:
                project = NO_PROJECT_LABEL
        # The heading already says why these files stay, unless a person skipped one
        is_explained = group == NO_CHANGE_GROUP and file.included
        return ListRow(
            index=index,
            group=group,
            included=changes,
            name=current_name,
            new_name=self._new_name_text(file, new_name=new_name, is_cleaned=is_cleaned),
            is_renamed=changes and new_name != current_name,
            note=self._destination(file) if changes else "",
            status="" if is_explained else self._status(file, changes=changes),
            project=project,
            needs_attention=needs_attention,
            date_text=file.plan.date_text if file.included else "",
            is_date_uncertain=date is not None and date.source.is_timestamp,
            filter_names=(current_name, new_name),
        )

    def not_found_rows(self) -> list[ListRow]:
        """Build the rows for the paths that do not exist, numbered after the files.

        Returns:
            list[ListRow]: One row per path.
        """
        return [
            ListRow(
                index=index,
                group=NOT_FOUND_GROUP,
                included=False,
                name=str(display_path(path)),
                note="",
            )
            for index, path in enumerate(self._plan.not_found, start=len(self._plan.files))
        ]

    def title(self, *, unassigned_count: int, filter_text: str, hidden_count: int) -> str:
        """Say what is reviewed, and how many files a filter leaves out.

        Args:
            unassigned_count (int): How many files still have no project.
            filter_text (str): The filter, or an empty string for none.
            hidden_count (int): How many files the filter hides.

        Returns:
            str: The title, not yet safe to print.
        """
        parts = [count_files(len(self._plan.files))]
        if self._subject:
            parts.insert(0, self._subject)
        if unassigned_count:
            parts.append(UNASSIGNED_COUNT_LABEL.format(count=unassigned_count))
        return title_with_filter(
            " · ".join(parts), filter_text=filter_text, hidden_count=hidden_count
        )

    def _new_name_text(self, file: ResolvedFile, *, new_name: str, is_cleaned: bool) -> str:
        """Return the new name, or say why there is none in a run that cleans."""
        plan = file.plan
        if new_name != plan.source.name:
            return new_name
        if not self._plan.cleans or (plan.needs_project and not plan.suggested_name):
            return ""
        # The name offered for an untouched file is a clean one
        is_clean = plan.name == plan.source.name and (is_cleaned or is_untouched(file.decision))
        return ALREADY_CLEAN_LABEL if is_clean else NAME_UNCHANGED_MESSAGE

    def _status(self, file: ResolvedFile, *, changes: bool) -> str:
        """Say why a file does not change, unless its group already does."""
        if changes:
            return ""
        if file.decision.left is LeftReason.NO_PROJECT:
            return NO_PROJECT_LABEL
        if file.decision.left is LeftReason.NO_FOLDER:
            return NO_FOLDER_LABEL if self.names_projects else ""
        if not file.included:
            return SKIPPED_LABEL
        # Beside the new name, the list already says why a file without a project stays the same
        return NO_CHANGE_LABEL if file.plan.project is not None else ""

    def _destination(self, file: ResolvedFile) -> str:
        """Say which folder a file goes to, in a run that sorts."""
        project = file.plan.project
        if project is None:
            return ""
        if file.decision.folder == file.plan.source.parent:
            return "stays here"
        return self.folder(file.decision.folder, project=project)
