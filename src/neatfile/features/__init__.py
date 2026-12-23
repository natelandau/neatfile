"""Feature module.

Each name loads its own module on first use, so a command that needs one feature does not pay to
load the others, such as date parsing or the undo journal.
"""

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .applying import apply_changes, planned_result
    from .cleaning import CleanedName, clean_name, parse_date_option
    from .date_options import DateOption, date_identity
    from .file_dates import fallback_file_date
    from .file_planner import FilePlanner
    from .identify_files import FoundFiles, find_processable_files
    from .journal import (
        JournalContents,
        JournalEntry,
        JournalReadError,
        JournalWriteError,
        RunRecorder,
        RunSummary,
        journal_lock,
        journal_path,
        list_runs,
        new_run_id,
        read_journal,
        trim_journal,
    )
    from .planning import (
        build_run_plan,
        build_unassigned_plan,
        starting_decisions,
    )
    from .project_catalog import ProjectCatalog, ProjectListing
    from .resolving import numbered_name, resolve_files
    from .sorting import match_folders
    from .undoing import (
        MissingFolder,
        UndoError,
        UndoInterruptedError,
        UndoOutcome,
        UndoPreview,
        UndoResult,
        newest_run,
        preview_newest_run,
        undo_newest_run,
    )

_MODULE_OF_NAME = {
    "CleanedName": "cleaning",
    "DateOption": "date_options",
    "date_identity": "date_options",
    "FilePlanner": "file_planner",
    "FoundFiles": "identify_files",
    "JournalContents": "journal",
    "JournalEntry": "journal",
    "JournalReadError": "journal",
    "JournalWriteError": "journal",
    "MissingFolder": "undoing",
    "ProjectCatalog": "project_catalog",
    "ProjectListing": "project_catalog",
    "RunRecorder": "journal",
    "RunSummary": "journal",
    "UndoError": "undoing",
    "UndoInterruptedError": "undoing",
    "UndoOutcome": "undoing",
    "UndoPreview": "undoing",
    "UndoResult": "undoing",
    "apply_changes": "applying",
    "build_run_plan": "planning",
    "build_unassigned_plan": "planning",
    "clean_name": "cleaning",
    "fallback_file_date": "file_dates",
    "find_processable_files": "identify_files",
    "journal_lock": "journal",
    "journal_path": "journal",
    "list_runs": "journal",
    "match_folders": "sorting",
    "new_run_id": "journal",
    "newest_run": "undoing",
    "numbered_name": "resolving",
    "parse_date_option": "cleaning",
    "planned_result": "applying",
    "preview_newest_run": "undoing",
    "read_journal": "journal",
    "resolve_files": "resolving",
    "starting_decisions": "planning",
    "trim_journal": "journal",
    "undo_newest_run": "undoing",
}


def __getattr__(name: str) -> object:
    """Load the module that defines `name` and return the name from it.

    Raises:
        AttributeError: If no feature module defines `name`.
    """
    module_name = _MODULE_OF_NAME.get(name)
    if module_name is None:
        msg = f"module {__name__!r} has no attribute {name!r}"
        raise AttributeError(msg)
    value = getattr(importlib.import_module(f".{module_name}", __name__), name)
    globals()[name] = value
    return value


__all__ = [
    "CleanedName",
    "DateOption",
    "FilePlanner",
    "FoundFiles",
    "JournalContents",
    "JournalEntry",
    "JournalReadError",
    "JournalWriteError",
    "MissingFolder",
    "ProjectCatalog",
    "ProjectListing",
    "RunRecorder",
    "RunSummary",
    "UndoError",
    "UndoInterruptedError",
    "UndoOutcome",
    "UndoPreview",
    "UndoResult",
    "apply_changes",
    "build_run_plan",
    "build_unassigned_plan",
    "clean_name",
    "date_identity",
    "fallback_file_date",
    "find_processable_files",
    "journal_lock",
    "journal_path",
    "list_runs",
    "match_folders",
    "new_run_id",
    "newest_run",
    "numbered_name",
    "parse_date_option",
    "planned_result",
    "preview_newest_run",
    "read_journal",
    "resolve_files",
    "starting_decisions",
    "trim_journal",
    "undo_newest_run",
]
