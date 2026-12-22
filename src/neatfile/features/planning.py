"""Plan every change of a run without prompting or touching the disk."""

from functools import partial
from pathlib import Path

from datefind import FoundDate
from nclutils import pp

from neatfile.config import Config, RunOptions, date_format_problem
from neatfile.constants import Mode
from neatfile.models import (
    Decision,
    File,
    FilePlan,
    FolderChoice,
    LeftReason,
    PlannedDate,
    Project,
    RunPlan,
)
from neatfile.utils.strings import guess_separator
from neatfile.views.progress import track

from .cleaning import clean_name, find_date_text, parse_date_option
from .file_dates import fallback_file_date
from .identify_files import find_processable_files
from .sorting import match_folders, prepare_model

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
    file = File(path)
    found_date_text = "" if mode.cleans else find_date_text(file.stem, config=config)
    # The date's own hyphens are not the name's style, as in `clean_name`
    separator = guess_separator(file.stem.replace(found_date_text, "")).value
    date: PlannedDate | None = None
    removed_words: tuple[str, ...] = ()
    date_text = found_date_text

    if mode.cleans:
        cleaned = clean_name(
            stem=file.stem,
            suffix=file.suffix,
            config=config,
            override_date=override_date,
            date_only=options.date_only,
            fallback_date=partial(
                fallback_file_date, path=path, fallback=config.date_fallback, tz=config.tz
            ),
        )
        file.new_stem = cleaned.stem
        file.new_suffix = cleaned.suffix
        separator = cleaned.separator
        date = cleaned.date
        date_text = date.text if date else ""
        removed_words = cleaned.removed_words

    folders: tuple[FolderChoice, ...] = ()
    tied_count = 0
    if mode.sorts and project is not None:
        matches = match_folders(file=file, project=project, user_terms=config.user_terms)
        folders, tied_count = _find_tied_folders(matches, current_folder=source.parent)

    return FilePlan(
        source=source,
        name=file.new_name,
        separator=separator,
        date=date,
        date_text=date_text,
        removed_words=removed_words,
        folders=folders,
        tied_count=tied_count,
        needs_folder=mode.sorts and not folders,
        project=project,
        keep_backup=not config.overwrite_existing,
    )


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

    # Any `-v` prints lines while names are read, which would mix with the progress line
    is_verbose = pp.get_default().verbosity >= 1
    found_files = tuple(zip(found.files, found.sources, strict=True))
    with track(found_files, label=READING_LABEL, is_hidden=is_verbose) as paths:
        files = tuple(
            plan_file(
                path,
                source=source,
                config=config,
                options=options,
                mode=mode,
                override_date=override_date,
                project=project,
            )
            for path, source in paths
        )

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
    suggests_names = cleans and date_format_problem(config=config, options=options) is None
    if suggests_names:
        override_date = parse_date_option(options.date, config=config)
        found_files = tuple(zip(found.files, found.sources, strict=True))
        # Any `-v` prints lines while names are read, which would mix with the progress line
        is_verbose = pp.get_default().verbosity >= 1
        with track(found_files, label=READING_LABEL, is_hidden=is_verbose) as paths:
            files = tuple(
                _unassigned_plan(
                    source,
                    suggested_name=_suggest_name(
                        path,
                        source=source,
                        config=config,
                        options=options,
                        override_date=override_date,
                    ),
                )
                for path, source in paths
            )
    else:
        files = tuple(_unassigned_plan(source, suggested_name="") for source in found.sources)
    return RunPlan(
        files=files,
        not_found=found.not_found,
        ignored_count=found.ignored_count,
        sorts=True,
        cleans=cleans,
    )


def _suggest_name(
    path: Path,
    *,
    source: Path,
    config: Config,
    options: RunOptions,
    override_date: FoundDate | None,
) -> str:
    """Return the name cleaning would give a file, or an empty string when it cannot be read."""
    try:
        return plan_file(
            path,
            source=source,
            config=config,
            options=options,
            mode=Mode.CLEAN,
            override_date=override_date,
            project=None,
        ).name
    except OSError:
        # Asking to clean the file reports the reason, so one file never stops the others
        return ""


def _unassigned_plan(source: Path, *, suggested_name: str) -> FilePlan:
    """Plan nothing for a file that has no project.

    Args:
        source (Path): The file's absolute path, with its parent resolved.
        suggested_name (str): The clean name to offer, or an empty string.

    Returns:
        FilePlan: A plan that keeps the file's name.
    """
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
            folder=file.folders[0].path,
            left=LeftReason.FOLDERS_TIED if tied_and_unattended else None,
        )
    return Decision(name=file.name, folder=file.source.parent)


def starting_decisions(plan: RunPlan, *, attended: bool) -> tuple[Decision, ...]:
    """Choose what happens to every file of a run before the user changes anything.

    Args:
        plan (RunPlan): The plan to start from.
        attended (bool): Whether a person reviews the decisions before files move.

    Returns:
        tuple[Decision, ...]: One decision per file in the plan, in the same order.
    """
    return tuple(starting_decision(file, attended=attended) for file in plan.files)
