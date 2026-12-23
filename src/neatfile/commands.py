"""Execute CLI commands."""

from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack, nullcontext
from datetime import datetime
from pathlib import Path

import cappa
from nclutils import pp

from neatfile import constants
from neatfile.approval import (
    CLOSED_WITHOUT_CHANGES_MESSAGE,
    CONFIRMATION_NO_INPUT_MESSAGE,
    approve_on_screen,
    ask_whether_to_apply,
    messages_on_stderr,
)
from neatfile.config import Config, RunOptions, Settings, SourceKind
from neatfile.constants import Mode
from neatfile.features import (
    FilePlanner,
    JournalReadError,
    JournalWriteError,
    ProjectCatalog,
    RunRecorder,
    apply_changes,
    build_run_plan,
    build_unassigned_plan,
    journal_path,
    new_run_id,
    planned_result,
    resolve_files,
    starting_decisions,
    trim_journal,
)
from neatfile.models import FileChoices, FilePlan, Project, ResolvedFile, RunPlan, RunResult
from neatfile.utils.interrupts import InterruptFlag, stop_between_files
from neatfile.utils.paths import display_path, shorten_home
from neatfile.utils.text import display_text
from neatfile.views.messages import print_error
from neatfile.views.result_trees import ReportKind
from neatfile.views.results import PERSON_SOURCE, ChangeExplainer, print_result
from neatfile.views.script import write_script_lines
from neatfile.views.terminal import (
    ReviewMethod,
    Terminal,
    choose_review,
    detect_terminal,
)

NO_FILES_MESSAGE = "No files to {command} in {searched}"
IGNORED_FILES_MESSAGE = "{count} ignored"
VERBOSE_HINT = "-v shows why"
SEARCH_DEPTH_HELP = "To look inside subfolders, pass --depth with the number of levels"
STOPPED_WITHOUT_CHANGES_MESSAGE = "Stopped. No files were changed."
RENAMING_LABEL = "Renaming"
FILING_LABEL = "Filing"
_MAX_SEARCHED_PATHS_SHOWN = 3
JOURNAL_DAMAGED_LINES_DROPPED_MESSAGE = (
    "Removed unreadable lines {line_numbers} from the undo journal at {path}"
)


def _open_run_recorder(*, config: Config, mode: Mode) -> RunRecorder | None:
    """Open the undo journal before any file moves, so an unwritable journal stops the run unchanged.

    Args:
        config (Config): The settings for this run.
        mode (Mode): The command the run was started with, recorded with each change.

    Returns:
        RunRecorder | None: The open recorder, or None when the journal is turned off.

    Raises:
        cappa.Exit: If the journal cannot be created or opened.
    """
    if config.undo_history_runs == 0:
        return None

    recorder = RunRecorder(
        path=journal_path(),
        run_id=new_run_id(datetime.now().astimezone()),
        command=mode.value,
    )
    try:
        recorder.prepare()
    except JournalWriteError as error:
        print_error(str(error))
        raise cappa.Exit(code=1) from None
    return recorder


def _close_run_recorder(recorder: RunRecorder) -> bool:
    """Close the undo journal, reporting a failure rather than raising it, so closing never hides an error already ending the run.

    Args:
        recorder (RunRecorder): The recorder opened for this run.

    Returns:
        bool: True when the journal closed cleanly.
    """
    try:
        recorder.close()
    except JournalWriteError as error:
        print_error(str(error))
        return False
    return True


def _trim_run_journal(*, max_runs: int) -> bool:
    """Cap the undo journal at the configured number of runs, deleting it when the cap is 0.

    Args:
        max_runs (int): Number of newest runs to keep.

    Returns:
        bool: True when the journal was trimmed.
    """
    path = journal_path()
    try:
        dropped_line_numbers = trim_journal(path=path, max_runs=max_runs)
    except (JournalReadError, JournalWriteError) as error:
        print_error(str(error))
        return False

    if dropped_line_numbers:
        pp.warning(
            JOURNAL_DAMAGED_LINES_DROPPED_MESSAGE.format(
                line_numbers=", ".join(str(number) for number in dropped_line_numbers),
                path=display_text(shorten_home(str(path))),
            )
        )
    return True


def _describe_searched_paths(paths: Sequence[Path]) -> str:
    """Name the paths given on the command line, cutting a long list short."""
    shown = [str(display_path(path.expanduser().absolute())) for path in paths]
    if len(shown) <= _MAX_SEARCHED_PATHS_SHOWN:
        return ", ".join(shown)
    hidden_count = len(shown) - _MAX_SEARCHED_PATHS_SHOWN
    return f"{', '.join(shown[:_MAX_SEARCHED_PATHS_SHOWN])}, and {hidden_count} more"


def _stop_when_nothing_was_found(plan: RunPlan, *, mode: Mode, options: RunOptions) -> None:
    """Stop the run when the paths given hold no file to process.

    Args:
        plan (RunPlan): The plan for this run.
        mode (Mode): The command the run was started with.
        options (RunOptions): The CLI-only values for this run.

    Raises:
        cappa.Exit: If the plan has no files and every path exists.
    """
    if plan.files or plan.not_found:
        return
    help_text = SEARCH_DEPTH_HELP
    if plan.ignored_count:
        help_text = IGNORED_FILES_MESSAGE.format(count=plan.ignored_count)
        if pp.get_default().verbosity < 1:
            help_text = f"{help_text}, {VERBOSE_HINT}"
    print_error(
        NO_FILES_MESSAGE.format(
            command=mode.value, searched=_describe_searched_paths(options.files)
        ),
        help_text,
    )
    raise cappa.Exit(code=1)


def _explain_changes(
    choices: FileChoices, *, planner: FilePlanner, options: RunOptions
) -> ChangeExplainer:
    """Describe the case setting in the words the user would use for where it came from.

    Args:
        choices (FileChoices): What a person chose for the file.
        planner (FilePlanner): Knows the settings that apply to the file.
        options (RunOptions): The CLI-only values for this run.

    Returns:
        ChangeExplainer: The case names get and where that choice was made.
    """
    if options.date_only and not choices.cleans:
        return ChangeExplainer(case="unchanged", case_source="--date-only")
    case = planner.config_for(choices).transform_case.value
    origin = planner.setting_source("transform_case", choices=choices)
    if origin is None:
        return ChangeExplainer(case=case, case_source=PERSON_SOURCE)
    file_descriptions = {
        str(constants.USER_CONFIG_PATH): "your settings",
        str(constants.DEFAULT_CONFIG_PATH): "the default settings",
    }
    if origin.project_name is not None:
        case_source = f"project {origin.project_name}"
    elif origin.kind is SourceKind.COMMAND_LINE:
        case_source = "--case"
    elif origin.kind is SourceKind.FILE:
        case_source = file_descriptions.get(origin.name, origin.name)
    else:
        case_source = origin.name
    return ChangeExplainer(case=case, case_source=case_source)


def _explain_each_file(
    plan: RunPlan,
    *,
    planner: FilePlanner,
    options: RunOptions,
    choices: Mapping[Path, FileChoices],
) -> Callable[[FilePlan], ChangeExplainer] | None:
    """Return what explains a file's name with the settings that apply to it, or None if nobody asked.

    `choices` holds what a person chose for each file by its current path, and is empty for a run
    without a review screen.
    """
    if not plan.cleans or pp.get_default().verbosity < 1:
        return None

    def explain(file: FilePlan) -> ChangeExplainer:
        file_choices = choices.get(file.source, planner.starting_choices(file))
        return _explain_changes(file_choices, planner=planner, options=options)

    return explain


def can_choose_projects(*, settings: Settings, options: RunOptions) -> bool:
    """Report whether a person can choose a project for each file, so a run can start without one.

    Args:
        settings (Settings): The settings for this run.
        options (RunOptions): The CLI-only values for this run.

    Returns:
        bool: True when a project is configured and the review screen can open.
    """
    if not settings.project_files or options.dry_run:
        return False
    return choose_review(detect_terminal(), yes=options.yes) is ReviewMethod.SCREEN


def _plan_run(
    *,
    mode: Mode,
    config: Config,
    options: RunOptions,
    project: Project | None,
    catalog: ProjectCatalog,
) -> RunPlan:
    """Plan every file, or only list the files once it is sure that projects can be chosen for them.

    Raises:
        cappa.Exit: If no project can be used, or the similarity model cannot be downloaded.
    """
    if project is not None or not mode.sorts:
        return build_run_plan(mode=mode, config=config, options=options, project=project)

    plan = build_unassigned_plan(config=config, options=options, cleans=mode.cleans)
    if not plan.files:
        return plan
    if problems := catalog.find_problems():
        for error in problems:
            print_error(error.problem, *error.help_lines)
        raise cappa.Exit(code=1)

    # The progress of a download cannot show once the screen is open
    from neatfile.utils.model_download import ensure_model  # noqa: PLC0415

    ensure_model()
    return plan


def _apply_and_record(
    files: Sequence[ResolvedFile],
    *,
    plan: RunPlan,
    config: Config,
    recorder: RunRecorder | None,
    interrupt: InterruptFlag,
) -> tuple[RunResult, bool]:
    """Move the files that change and keep the undo journal.

    Args:
        files (Sequence[ResolvedFile]): Every resolved file of the run.
        plan (RunPlan): The plan for this run.
        config (Config): The settings for this run.
        recorder (RunRecorder | None): The open journal, or None to record nothing. It is closed.
        interrupt (InterruptFlag): Whether the user pressed Ctrl-C. A second one can end the work
            after the moves.

    Returns:
        tuple[RunResult, bool]: What happened to every file, and whether the journal was closed
            and trimmed without an error.
    """
    is_journal_intact = True
    try:
        result = apply_changes(
            files,
            not_found=plan.not_found,
            recorder=recorder,
            progress_label=FILING_LABEL if plan.sorts else RENAMING_LABEL,
            interrupt=interrupt,
        )
    finally:
        if recorder is not None:
            is_journal_intact = _close_run_recorder(recorder)

    interrupt.start_report()
    # Trimming rewrites the journal, which is not safe after a write to it failed
    if result.changed and result.journal_error is None:
        is_journal_intact = (
            _trim_run_journal(max_runs=config.undo_history_runs) and is_journal_intact
        )
    return result, is_journal_intact


def _stop_without_changes() -> cappa.Exit:
    """Say that Ctrl-C came before any file moved, and build the exit for it."""
    pp.warning(STOPPED_WITHOUT_CHANGES_MESSAGE)
    return cappa.Exit(code=1)


def _run_files(
    *,
    mode: Mode,
    settings: Settings,
    options: RunOptions,
    project: Project | None,
    catalog: ProjectCatalog,
    terminal: Terminal,
) -> int:
    """Plan, review, apply, and report one run.

    Args:
        mode (Mode): Which steps to run on each file.
        settings (Settings): The settings for this run.
        options (RunOptions): The CLI-only values for this run.
        project (Project | None): The project files are sorted into, if any.
        catalog (ProjectCatalog): The projects a person can choose from for each file.
        terminal (Terminal): What the terminal can show and read.

    Returns:
        int: The exit code.

    Raises:
        cappa.Exit: If no file was found, no project can be used, a terminal has no keyboard to approve the changes, or
            the run stopped before or during the moves.
    """
    config = settings.config
    try:
        plan = _plan_run(
            mode=mode, config=config, options=options, project=project, catalog=catalog
        )
    except KeyboardInterrupt:
        raise _stop_without_changes() from None
    _stop_when_nothing_was_found(plan, mode=mode, options=options)

    # A dry run changes nothing, so nobody approves it
    review = ReviewMethod.SKIPPED if options.dry_run else choose_review(terminal, yes=options.yes)
    attended = terminal.output_is_terminal and not options.yes if options.dry_run else review.asks
    decisions = starting_decisions(plan, attended=attended)
    files = resolve_files(plan.files, decisions)
    planner = FilePlanner(
        catalog=catalog, settings=settings, options=options, mode=mode, plans=plan.files
    )

    choices: Mapping[Path, FileChoices] = {}
    has_changes = any(file.changes for file in files)
    needs_approval = has_changes or any(not file.included or file.plan.tied_count for file in files)
    # Only a script, whose output is not a terminal, changes files without being asked
    if review is ReviewMethod.NOBODY and terminal.output_is_terminal and needs_approval:
        print_error(CONFIRMATION_NO_INPUT_MESSAGE)
        raise cappa.Exit(code=1)
    if review is ReviewMethod.SCREEN and plan.files:
        # Only a run that opens the screen pays for loading it
        from neatfile.review import ReviewState  # noqa: PLC0415

        state = ReviewState(plan, planner=planner)
        approve_on_screen(state)
        plan, files, choices = state.plan, state.files, state.choices
    elif review is ReviewMethod.QUESTION and has_changes:
        print_result(
            planned_result(files, not_found=plan.not_found),
            plan=plan,
            console=pp.console(),
            kind=ReportKind.PREVIEW,
            explain=_explain_each_file(plan, planner=planner, options=options, choices=choices),
        )
        if not ask_whether_to_apply():
            pp.info(CLOSED_WITHOUT_CHANGES_MESSAGE)
            return 0

    # Ctrl-C after the last move must not hide what the run did
    with ExitStack() as until_reported:
        if options.dry_run:
            result, is_journal_intact = planned_result(files, not_found=plan.not_found), True
        else:
            recorder = None
            if any(file.changes for file in files):
                try:
                    recorder = _open_run_recorder(config=config, mode=mode)
                except KeyboardInterrupt:
                    raise _stop_without_changes() from None
            result, is_journal_intact = _apply_and_record(
                files,
                plan=plan,
                config=config,
                recorder=recorder,
                interrupt=until_reported.enter_context(stop_between_files()),
            )

        is_terminal = terminal.output_is_terminal
        print_result(
            result,
            plan=plan,
            console=pp.console(),
            kind=ReportKind.DRY_RUN if options.dry_run else ReportKind.DONE,
            explain=_explain_each_file(plan, planner=planner, options=options, choices=choices),
            show_changed=is_terminal,
            planning_flags=options.planning_flags,
        )
        if not is_terminal:
            write_script_lines(
                (change.file.plan.source, change.file.destination) for change in result.changed
            )
    return result.exit_code if is_journal_intact else 1


def execute_command(
    *,
    mode: Mode,
    settings: Settings,
    options: RunOptions,
    project: Project | None,
    catalog: ProjectCatalog,
) -> None:
    """Clean, sort, or clean and sort the files named on the command line, then report every file.

    When standard output is not a terminal, it gets only one line per changed file, and every
    message goes to standard error.

    Args:
        mode (Mode): Which steps to run on each file.
        settings (Settings): The settings for this run.
        options (RunOptions): The CLI-only values for this run.
        project (Project | None): The project files are sorted into. `Mode.SORT` and
            `Mode.PROCESS` need it unless `can_choose_projects` allows a run without one.
        catalog (ProjectCatalog): The projects a person can choose from for each file.

    Raises:
        cappa.Exit: Always, once processing ends. The code is non-zero when a file failed, was not
            found, or was left because no single folder matched, when no file was found, and when
            the undo journal could not be written.
    """
    terminal = detect_terminal()
    with nullcontext() if terminal.output_is_terminal else messages_on_stderr():
        exit_code = _run_files(
            mode=mode,
            settings=settings,
            options=options,
            project=project,
            catalog=catalog,
            terminal=terminal,
        )
    raise cappa.Exit(code=exit_code)
