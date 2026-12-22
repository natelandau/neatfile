"""Run a command that cannot write to the developer's real files.

Usage: python scripts/run_protected.py COMMAND [ARGUMENT ...]
"""

import os
import pwd
import signal
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import FrameType

CHECKOUT = Path(__file__).resolve().parents[1]
REAL_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
PERSONAL_FOLDERS = ("Desktop", "Documents", "Downloads")
# Where neatfile keeps its files, by the variable that moves them
NEATFILE_FOLDERS = {
    "XDG_CONFIG_HOME": ".config",
    "XDG_DATA_HOME": ".local/share",
    "XDG_STATE_HOME": ".local/state",
}
REMOVED_VARIABLES = {*NEATFILE_FOLDERS, "XDG_CACHE_HOME"}
WRITABLE_REAL_FOLDER_MESSAGE = (
    "Not running {command}: sandbox-exec cannot start, and {folder} is writable. "
    "Use a normal terminal, or a sandbox that blocks writes to that folder."
)
UNCHECKED_REAL_FOLDER_MESSAGE = (
    "Not running {command}: sandbox-exec cannot start, and {folder} could not be checked. "
    "Use a normal terminal, or a sandbox that lets this script check that folder and blocks "
    "writes to it."
)
UNPROTECTED_TESTS_MESSAGE = (
    "The tests could change files in {folder}. "
    "Run them with `uv run duty test`, or `uv run duty test -k NAME` for some of them."
)


def _real_folders(real_home: Path, *, environ: Mapping[str, str]) -> list[Path]:
    """List the files and folders that hold a person's own files, with every link followed.

    Folders inside the checkout hold only what development makes, so they are left out.
    """
    parents: dict[str, list[Path]] = {}
    for variable, default in NEATFILE_FOLDERS.items():
        chosen = environ.get(variable, "")
        parents[variable] = [real_home / default]
        # An empty or relative value has no effect on neatfile
        if chosen[:1] in {"/", "~"}:
            parents[variable].append(real_home / chosen.removeprefix("~/"))
    paths = [
        real_home,
        *(real_home / name for name in PERSONAL_FOLDERS),
        *(parent / "neatfile" for folders in parents.values() for parent in folders),
        *(parent / "neatfile" / "config.toml" for parent in parents["XDG_CONFIG_HOME"]),
    ]
    resolved = (path.resolve() for path in paths)
    return [path for path in resolved if not path.is_relative_to(CHECKOUT)]


@dataclass(frozen=True)
class OpenRealFolder:
    """Name a file or folder with a person's own files that may take writes.

    Attributes:
        path (Path): The file or folder.
        is_checked (bool): Whether it is known to be writable, rather than impossible to check.
    """

    path: Path
    is_checked: bool


def find_writable_real_folder(
    real_home: Path, *, environ: Mapping[str, str]
) -> OpenRealFolder | None:
    """Look for a file or folder with a person's own files that this process can write to.

    Creates nothing, because `os.access` also reports what a sandbox refuses.

    Args:
        real_home (Path): The home folder of the person.
        environ (Mapping[str, str]): The variables that can move neatfile's folders.

    Returns:
        OpenRealFolder | None: The first writable one, the parent that a missing one would go in,
            or one that cannot be checked.
    """
    for path in _real_folders(real_home, environ=environ):
        for existing in (path, *path.parents):
            try:
                existing.stat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            except PermissionError:
                return OpenRealFolder(path=existing, is_checked=False)
            if os.access(existing, os.W_OK):
                return OpenRealFolder(path=existing, is_checked=True)
            break
    return None


def sandbox_command(command: Sequence[str], *, writable_folders: Sequence[Path]) -> list[str]:
    """Wrap a command so that macOS refuses its writes outside the given folders.

    Args:
        command (Sequence[str]): The command to run.
        writable_folders (Sequence[Path]): The folders the command can write to, besides `/dev`.

    Returns:
        list[str]: The `sandbox-exec` command line.
    """
    # The sandbox compares real paths, and the macOS temporary folders are links
    parameters = {
        f"WRITABLE_{index}": folder.resolve() for index, folder in enumerate(writable_folders)
    }
    rules = "".join(f'(subpath (param "{name}"))' for name in parameters)
    profile = (
        f'(version 1)(allow default)(deny file-write*)(allow file-write* (subpath "/dev"){rules})'
    )
    definitions = [arg for name, path in parameters.items() for arg in ("-D", f"{name}={path}")]
    return ["/usr/bin/sandbox-exec", "-p", profile, *definitions, *command]


def can_start_sandbox(writable_folders: Sequence[Path]) -> bool:
    """Report whether `sandbox-exec` works here, which it does not inside another sandbox.

    Args:
        writable_folders (Sequence[Path]): The folders to allow writes to.

    Returns:
        bool: True when a command starts in the sandbox.
    """
    trial = sandbox_command(["/usr/bin/true"], writable_folders=writable_folders)
    return subprocess.run(trial, capture_output=True, check=False).returncode == 0  # noqa: S603


def protect_command(
    command: Sequence[str],
    *,
    writable_folders: Sequence[Path],
    real_home: Path,
    environ: Mapping[str, str],
) -> list[str]:
    """Choose the command line that keeps a command away from a person's own files.

    Args:
        command (Sequence[str]): The command to run.
        writable_folders (Sequence[Path]): The folders the command can write to.
        real_home (Path): The home folder to protect.
        environ (Mapping[str, str]): The variables that can move neatfile's folders.

    Returns:
        list[str]: The command, in a sandbox when this computer can start one.

    Raises:
        SystemExit: If the command could write to a person's own files on macOS.
    """
    if sys.platform != "darwin":
        return list(command)
    for writable in writable_folders:
        for folder in _real_folders(real_home, environ=environ):
            if folder.is_relative_to(writable.resolve()):
                msg = f"Not running {command[0]}: {writable} is open to writes and holds {folder}. Check TMPDIR and the XDG variables."
                raise SystemExit(msg)
    if can_start_sandbox(writable_folders):
        return sandbox_command(command, writable_folders=writable_folders)
    # An outer sandbox stops the inner one from starting, and can already protect the files
    if (folder := find_writable_real_folder(real_home, environ=environ)) is not None:
        message = (
            WRITABLE_REAL_FOLDER_MESSAGE if folder.is_checked else UNCHECKED_REAL_FOLDER_MESSAGE
        )
        raise SystemExit(message.format(command=command[0], folder=folder.path))
    return list(command)


def run_protected(command: Sequence[str]) -> int:
    """Run a command with an empty home folder and no write access to real files.

    Args:
        command (Sequence[str]): The command to run.

    Returns:
        int: The exit code of the command, or 128 plus the signal that ended it.
    """
    protected_command = protect_command(
        command,
        writable_folders=[CHECKOUT, Path(tempfile.gettempdir()), Path("/tmp")],  # noqa: S108
        real_home=REAL_HOME,
        environ=os.environ,
    )
    environment = {key: value for key, value in os.environ.items() if key not in REMOVED_VARIABLES}
    # The empty home has no model, and a download for each run is slow
    environment.setdefault("NEATFILE_MODEL_DIR", str(CHECKOUT / ".cache" / "models"))

    process: subprocess.Popen[bytes] | None = None
    early_signals: list[int] = []

    def forward(number: int, _frame: FrameType | None) -> None:
        if process is None:
            early_signals.append(number)
        # Ctrl-C reaches a running command directly, and the command decides when to stop
        elif number != signal.SIGINT:
            process.send_signal(number)

    # Before the home folder exists, so that no signal ends this script and leaves the folder
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, forward)
    with tempfile.TemporaryDirectory(prefix="neatfile-home-") as home:
        environment["HOME"] = home
        process = subprocess.Popen(protected_command, env=environment)  # noqa: S603
        for number in early_signals:
            process.send_signal(number)
        exit_code = process.wait()
    return exit_code if exit_code >= 0 else 128 - exit_code


if __name__ == "__main__":
    if len(sys.argv) == 1:
        sys.exit(f"No command to run. {(__doc__ or '').splitlines()[-1]}")
    sys.exit(run_protected(sys.argv[1:]))
