"""Plan every change of a run without prompting or touching the disk."""

from collections.abc import Callable, Collection
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from datefind import FoundDate
from nclutils import pp

from neatfile.config import Config, RunOptions, date_format_problem
from neatfile.constants import Mode
from neatfile.models import (
    DateSource,
    Decision,
    FilePlan,
    FolderChoice,
    LeftReason,
    NameWords,
    PlannedDate,
    Project,
    RunPlan,
)
from neatfile.models.file import split_extension
from neatfile.utils.strings import guess_separator
from neatfile.views.progress import track

from .cleaning import clean_name, find_date_text, name_words, parse_date_option
from .file_dates import fallback_file_date
from .identify_files import FoundFiles, find_processable_files
from .sorting import folders_matching_name, match_folders, prepare_model

READING_LABEL = "Reading names"

# Two best scores this close count as a tie
TIE_MARGIN = 0.01
# Absorbs floating point error when a score difference equals the margin
_TIE_TOLERANCE = 1e-9


def _find_tied_folders(
    folders: tuple[FolderChoice, ...], *, current_folder: Path
) -> tuple[tuple[FolderChoice, ...], int]:
    """Order matching folders and count those that tie for best.

    A file that already sits in a tied folder has no tie, because leaving it there is a clear choice.

    Args:
        folders (tuple[FolderChoice, ...]): Matching folders, best first.
        current_folder (Path): The resolved folder the file is in.

    Returns:
        tuple[tuple[FolderChoice, ...], int]: The folders, with the current folder first when it
            is among the tied ones, and the number of tied folders, or 0 when there is no tie.
    """
    if not folders:
        return folders, 0

    best_score = folders[0].score
    tied = [
        folder for folder in folders if best_score - folder.score <= TIE_MARGIN + _TIE_TOLERANCE
    ]
    if len(tied) < 2:  # noqa: PLR2004
        return folders, 0

    for folder in tied:
        if folder.path == current_folder:
            others = tuple(choice for choice in folders if choice is not folder)
            return (folder, *others), 0
    return folders, len(tied)


def _put_folders_of_terms_first(
    folders: tuple[FolderChoice, ...], *, tied_count: int, name_paths: Collection[Path]
) -> tuple[FolderChoice, ...]:
    """Order tied folders so those that only the extra terms match come first.

    A person names terms to point at a folder, so such a folder is the better first choice. The
    folders still tie, because the scores say nothing about it.

    Args:
        folders (tuple[FolderChoice, ...]): Matching folders, the tied ones first.
        tied_count (int): How many folders tie.
        name_paths (Collection[Path]): The folders that match the filename without the terms.

    Returns:
        tuple[FolderChoice, ...]: The folders in their new order.
    """
    tied = sorted(folders[:tied_count], key=lambda folder: folder.path in name_paths)
    return (*tied, *folders[tied_count:])


@dataclass(frozen=True)
class NameRules:
    """Say how to change one name.

    Attributes:
        cleans (bool): Whether to clean the words, rather than only the date.
        changes_date (bool): Whether to change the date. Without this and `cleans`, the name stays
            exactly as it is.
        adds_date (bool): Whether a changed date is added, rather than only removed.
        keeps_extension (bool): Whether the extension stays as written, rather than in lowercase.
        override_date (FoundDate | None): The date to add instead of the one in the name.
        override_source (DateSource): Where `override_date` came from.
    """

    cleans: bool
    changes_date: bool = True
    adds_date: bool = True
    keeps_extension: bool = False
    override_date: FoundDate | None = None
    override_source: DateSource = DateSource.OPTION


@dataclass(frozen=True)
class PlannedName:
    """Hold the name planned for a file and how it came about.

    `words` are the words to match to folders, whatever case and separator `name` has.
    """

    name: str
    separator: str
    date: PlannedDate | None
    date_text: str
    removed_words: tuple[str, ...]
    words: NameWords


def default_name_rules(
    *, mode: Mode, options: RunOptions, override_date: FoundDate | None
) -> NameRules:
    """Return how a run changes the names of files nobody made a choice for.

    Args:
        mode (Mode): Which steps the run takes.
        options (RunOptions): The CLI-only values for this run.
        override_date (FoundDate | None): The date from `--date`, or None.

    Returns:
        NameRules: The rules.
    """
    if not mode.cleans:
        return NameRules(cleans=False, changes_date=False)
    return NameRules(cleans=not options.date_only, override_date=override_date)


def plan_name(path: Path, *, name: str, config: Config, rules: NameRules) -> PlannedName:
    """Plan a new name, from the file's own name or one a person typed for it.

    Args:
        path (Path): The file's absolute path, read for a date when the name holds none.
        name (str): The name to change.
        config (Config): The settings for the file.
        rules (NameRules): What to change.

    Returns:
        PlannedName: The name.

    Raises:
        OSError: If the file must be read for its date and cannot be.
    """
    stem, suffix = split_extension(name)
    if not rules.cleans and not rules.changes_date:
        date_text = find_date_text(stem, config=config)
        return PlannedName(
            name=name,
            # The date's own hyphens are not the name's style, as in `clean_name`
            separator=guess_separator(stem.replace(date_text, "")).value,
            date=None,
            date_text=date_text,
            removed_words=(),
            words=name_words(stem, config=config),
        )
    cleaned = clean_name(
        stem=stem,
        suffix=suffix,
        config=config,
        override_date=rules.override_date,
        date_only=not rules.cleans,
        fallback_date=partial(
            fallback_file_date, path=path, fallback=config.date_fallback, tz=config.tz
        ),
        override_source=rules.override_source,
        adds_date=rules.adds_date,
    )
    return PlannedName(
        name=f"{cleaned.stem}{suffix if rules.keeps_extension else cleaned.suffix}",
        separator=cleaned.separator,
        date=cleaned.date,
        date_text=cleaned.date.text if cleaned.date else "",
        removed_words=cleaned.removed_words,
        words=cleaned.words,
    )


def plan_file(
    path: Path,
    *,
    source: Path,
    config: Config,
    options: RunOptions,
    mode: Mode,
    override_date: FoundDate | None,
    project: Project | None,
) -> FilePlan:
    """Plan the new name and folder choices for one file, so each file can follow its own project.

    Args:
        path (Path): The file's absolute path.
        source (Path): The same path with its folder resolved.
        config (Config): The settings for this run.
        options (RunOptions): The CLI-only values for this run.
        mode (Mode): Which steps the run takes.
        override_date (FoundDate | None): The date from `--date`, or None.
        project (Project | None): The project to sort into, or None when the run does not sort.

    Returns:
        FilePlan: Everything planned for the file.
    """
    planned = plan_name(
        path,
        name=path.name,
        config=config,
        rules=default_name_rules(mode=mode, options=options, override_date=override_date),
    )

    folders: tuple[FolderChoice, ...] = ()
    tied_count = 0
    if mode.sorts and project is not None:
        matches = match_folders(planned.words, project=project, user_terms=config.user_terms)
        folders, tied_count = _find_tied_folders(matches, current_folder=source.parent)
        if tied_count and config.user_terms:
            folders = _put_folders_of_terms_first(
                folders,
                tied_count=tied_count,
                name_paths=folders_matching_name(planned.words, project=project),
            )
    needs_folder = mode.sorts and not folders

    suggested_name = ""
    if needs_folder and mode.cleans and options.date_only:
        # The file stays as it is until a person cleans it, which also cleans the words
        suggested_name = plan_name(
            path,
            name=path.name,
            config=config,
            rules=NameRules(cleans=True, override_date=override_date),
        ).name

    return FilePlan(
        source=source,
        name=planned.name,
        separator=planned.separator,
        date=planned.date,
        date_text=planned.date_text,
        removed_words=planned.removed_words,
        folders=folders,
        tied_count=tied_count,
        needs_folder=needs_folder,
        project=project,
        suggested_name=suggested_name,
        keep_backup=not config.overwrite_existing,
    )


def _read_names[T](found: FoundFiles, *, read: Callable[[Path, Path], T]) -> tuple[T, ...]:
    """Read the name of every file in turn, with a progress line when there are many.

    Args:
        found (FoundFiles): The files to read.
        read (Callable[[Path, Path], T]): Reads one file, from its path and its resolved source.

    Returns:
        tuple[T, ...]: What was read from each file, in the order found.
    """
    # Any `-v` prints lines while names are read, which would mix with the progress line
    is_verbose = pp.get_default().verbosity >= 1
    found_files = tuple(zip(found.files, found.sources, strict=True))
    with track(found_files, label=READING_LABEL, is_hidden=is_verbose) as paths:
        return tuple(read(path, source) for path, source in paths)


def build_run_plan(
    *, mode: Mode, config: Config, options: RunOptions, project: Project | None
) -> RunPlan:
    """Plan every file named on the command line without prompting or changing any of them.

    A run that matches words first downloads the similarity model when it is missing.

    Args:
        mode (Mode): Which steps to run on each file.
        config (Config): The settings for this run.
        options (RunOptions): The CLI-only values for this run.
        project (Project | None): The project files are sorted into. Required for modes that sort.

    Returns:
        RunPlan: One plan per distinct file, plus the paths not found and the count of skipped entries.

    Raises:
        cappa.Exit: If the similarity model is needed and cannot be downloaded.
        ValueError: If `mode` sorts files and `project` is None.
    """
    if mode.sorts and project is None:
        msg = f"Mode `{mode}` sorts files and needs a project, but project is None"
        raise ValueError(msg)

    found = find_processable_files(
        options.files, config=config, max_depth=options.file_search_depth
    )
    override_date = parse_date_option(options.date, config=config) if mode.cleans else None

    if mode.sorts and project is not None and found.files:
        prepare_model(project=project, user_terms=config.user_terms)

    def plan(path: Path, source: Path) -> FilePlan:
        return plan_file(
            path,
            source=source,
            config=config,
            options=options,
            mode=mode,
            override_date=override_date,
            project=project,
        )

    files = _read_names(found, read=plan)

    return RunPlan(
        files=files,
        not_found=found.not_found,
        ignored_count=found.ignored_count,
        sorts=mode.sorts,
        cleans=mode.cleans,
    )


def build_unassigned_plan(*, config: Config, options: RunOptions, cleans: bool) -> RunPlan:
    """List the files of a run that sorts before anybody has chosen a project for each one.

    Args:
        config (Config): The settings of the run without a project, which decide what is ignored.
        options (RunOptions): The CLI-only values for this run.
        cleans (bool): Whether the run also cleans filenames.

    Returns:
        RunPlan: One plan per distinct file that changes nothing, plus the paths not found and
            the count of skipped entries.
    """
    found = find_processable_files(
        options.files, config=config, max_depth=options.file_search_depth
    )
    rules = unassigned_name_rules(config=config, options=options, cleans=cleans)

    def plan(path: Path, source: Path) -> FilePlan:
        return plan_unassigned_file(path, source=source, config=config, rules=rules)

    files = _read_names(found, read=plan)
    return RunPlan(
        files=files,
        not_found=found.not_found,
        ignored_count=found.ignored_count,
        sorts=True,
        cleans=cleans,
    )


def unassigned_name_rules(*, config: Config, options: RunOptions, cleans: bool) -> NameRules | None:
    """Return how to make the clean name that a file without a project is offered.

    Args:
        config (Config): The settings of the run without a project.
        options (RunOptions): The CLI-only values for this run.
        cleans (bool): Whether the run cleans filenames.

    Returns:
        NameRules | None: The rules, or None when there is no name to offer.
    """
    if not cleans or date_format_problem(config=config, options=options) is not None:
        return None
    return NameRules(cleans=True, override_date=parse_date_option(options.date, config=config))


def plan_unassigned_file(
    path: Path, *, source: Path, config: Config, rules: NameRules | None
) -> FilePlan:
    """Plan nothing for a file that has no project, and offer the name cleaning would give it.

    Args:
        path (Path): The file's absolute path.
        source (Path): The same path with its folder resolved.
        config (Config): The settings of the run without a project.
        rules (NameRules | None): How to make the name to offer, or None to offer none.

    Returns:
        FilePlan: A plan that keeps the file's name. It offers no name when the file cannot be read.
    """
    suggested_name = ""
    if rules is not None:
        # Asking to clean the file reports the reason, so one file never stops the others
        with suppress(OSError):
            suggested_name = plan_name(path, name=path.name, config=config, rules=rules).name
    return FilePlan(
        source=source,
        name=source.name,
        separator="",
        date=None,
        date_text="",
        removed_words=(),
        folders=(),
        tied_count=0,
        needs_folder=False,
        needs_project=True,
        suggested_name=suggested_name,
        keep_backup=not config.overwrite_existing,
    )


def starting_decision(file: FilePlan, *, attended: bool) -> Decision:
    """Choose what happens to a file before the user changes anything.

    A file with no project or no matching folder is left, with its current name and folder. A file whose best
    folders tie goes to the first one when a person is there to review it, and is left otherwise.

    Args:
        file (FilePlan): What was planned for the file.
        attended (bool): Whether a person reviews the decision before the file moves.

    Returns:
        Decision: The decision to start from.
    """
    if file.needs_project or file.needs_folder:
        reason = LeftReason.NO_PROJECT if file.needs_project else LeftReason.NO_FOLDER
        return Decision(name=file.source.name, folder=file.source.parent, left=reason)
    if file.folders:
        tied_and_unattended = file.tied_count > 0 and not attended
        return Decision(
            name=file.name,
            folder=file.best_folder,
            left=LeftReason.FOLDERS_TIED if tied_and_unattended else None,
        )
    return Decision(name=file.name, folder=file.best_folder)


def starting_decisions(plan: RunPlan, *, attended: bool) -> tuple[Decision, ...]:
    """Choose what happens to every file of a run before the user changes anything.

    Args:
        plan (RunPlan): The plan to start from.
        attended (bool): Whether a person reviews the decisions before files move.

    Returns:
        tuple[Decision, ...]: One decision per file in the plan, in the same order.
    """
    return tuple(starting_decision(file, attended=attended) for file in plan.files)
