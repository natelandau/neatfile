"""Write results in a stable format that scripts can read."""

import os
import sys
from collections.abc import Iterable
from pathlib import Path

from neatfile.features import RunSummary

_ESCAPES = str.maketrans({"\\": r"\\", "\t": r"\t", "\n": r"\n", "\r": r"\r"})


def write_script_lines(moves: Iterable[tuple[Path, Path]]) -> None:
    r"""Write one line per file to standard output: the old path, a tab, and the new path.

    A tab, line break, or backslash inside a path prints as `\t`, `\n`, `\r`, or `\\`, so the path can
    be read back exactly. Every other byte of a path is written as it is on disk, even when it is
    not valid text. Windows paths print unchanged.

    Args:
        moves (Iterable[tuple[Path, Path]]): The absolute old and new path of each file.
    """
    # Text still in the buffer must come before the bytes written past it
    sys.stdout.flush()
    for paths in moves:
        _write_fields(str(path) for path in paths)
    sys.stdout.buffer.flush()


def _write_fields(fields: Iterable[str]) -> None:
    """Write one line of tab-separated fields, each escaped so that it can be read back exactly."""
    # Windows names cannot hold tabs or line breaks, and every path there has backslashes
    escapes = {} if sys.platform == "win32" else _ESCAPES
    line = "\t".join(field.translate(escapes) for field in fields)
    sys.stdout.buffer.write(os.fsencode(f"{line}\n"))


def write_history_lines(runs: Iterable[RunSummary]) -> None:
    r"""Write one line per run to standard output, newest first.

    The fields are the time with its UTC offset, the command (empty when unknown), the number of
    files, and each folder the files came from as an absolute path, escaped like the paths of
    `write_script_lines`.

    Args:
        runs (Iterable[RunSummary]): The runs to list.
    """
    sys.stdout.flush()
    for run in runs:
        _write_fields(
            [
                run.started_at.isoformat(timespec="seconds"),
                run.command or "",
                str(run.file_count),
                *(str(folder) for folder in run.folders),
            ]
        )
    sys.stdout.buffer.flush()
