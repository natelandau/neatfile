"""Download the word-matching model, and say in plain words why a download failed."""

import contextlib
import errno
import logging
import os
import shutil
import socket
import tempfile
import threading
import warnings
from collections.abc import Generator, Iterator, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import cappa

from neatfile.constants import DATA_DIR
from neatfile.utils.interrupts import InterruptFlag, stop_other_threads
from neatfile.views.messages import NO_FILES_CHANGED_MESSAGE, print_error
from neatfile.views.progress import ProgressLine
from neatfile.views.terminal import ctrl_c_signals

if TYPE_CHECKING:
    from httpx2 import Request, Response
    from huggingface_hub.utils import tqdm

MODEL_REPO = "minishlab/potion-base-8M"
# Pinned so every install embeds identically; the calibrated thresholds depend on these weights.
MODEL_REVISION = "bf8b056651a2c21b8d2565580b8569da283cab23"
MODEL_DIR_NAME = "potion-base-8M"
_MODEL_FILES = (
    "config.json",
    "model.safetensors",
    "modules.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "vocab.txt",
)
# Written after a verified download. Holds the revision so a pin change forces a fresh download.
_SENTINEL_NAME = ".neatfile-complete"

DOWNLOADING_LABEL = "Downloading the word-matching model, needed once"
MODEL_DOWNLOAD_FAILED_MESSAGE = "Could not download the word-matching model: {cause}"
STOPPED_CAUSE = "you stopped the download"
NO_INTERNET_CAUSE = "no internet connection"
INCOMPLETE_CAUSE = "the download stopped before it was complete"
NO_SPACE_CAUSE = "no space left on the disk"
CANNOT_WRITE_CAUSE = "cannot write to {folder}"
OFFLINE_MODE_CAUSE = "HF_HUB_OFFLINE turns off downloads"
SERVER_ERROR_CAUSE = "the server answered with error {status}"
CLEAN_WORKS_HELP = "neatfile clean works without it."
_RETRY_WITH_COMMAND = "run the same command again"
_RETRY_ON_SCREEN = "choose the project again"
_BYTES_PER_MEGABYTE = 1_000_000
# Small enough that the shown megabytes keep moving on a slow connection
_CHUNK_BYTES = 256 * 1024
_CONNECTION_CHECK_SECONDS = 10
_NO_NETWORK_ERRNOS = frozenset({errno.ENETUNREACH, errno.ENETDOWN, errno.EHOSTUNREACH})


class DownloadStoppedError(Exception):
    """Raise in a thread that downloads, so it ends after the user pressed Ctrl-C."""


@dataclass(frozen=True)
class _DownloadFailure:
    """Hold what stopped a download and what the user can do, both in plain words.

    Attributes:
        cause (str): What went wrong.
        advice (str): What to do, with a place for how to start the download again.
    """

    cause: str
    advice: str = "{retry}."

    def advise(self, *, is_screen_open: bool) -> str:
        """Return what to do, in a sentence that fits where the download was started."""
        retry = _RETRY_ON_SCREEN if is_screen_open else _RETRY_WITH_COMMAND
        sentence = self.advice.format(retry=retry)
        return f"{sentence[0].upper()}{sentence[1:]}"


def model_dir() -> Path:
    """Return the directory that holds the similarity model.

    Returns:
        Path: `$NEATFILE_MODEL_DIR/potion-base-8M` when the variable is set, otherwise the model subdirectory of the user data directory.
    """
    override = os.getenv("NEATFILE_MODEL_DIR")
    base = Path(override).expanduser().absolute() if override else DATA_DIR / "models"
    return base / MODEL_DIR_NAME


class ModelDownloadError(Exception):
    """Report why the similarity model could not be downloaded.

    Attributes:
        problem: What went wrong, in one sentence.
        advice: What to do about it.
    """

    def __init__(self, problem: str, advice: str) -> None:
        self.problem = problem
        self.advice = advice
        super().__init__(f"{problem}. {advice}")


def is_model_present() -> bool:
    """Report whether matching works without a download.

    Returns:
        bool: True when the pinned model is on this computer. False when its folder cannot be read,
            because the download then says what is wrong with the folder.
    """
    try:
        return _is_complete(model_dir())
    except OSError:
        return False


def fetch_model(*, is_screen_open: bool = False) -> Path:
    """Return the directory of the similarity model, downloading it first when it is missing.

    Use this instead of `ensure_model` while a screen is open, because it prints no error.

    Args:
        is_screen_open (bool): Whether a screen fills the terminal. Then nothing is drawn, and
            Ctrl-C ends the download with an error.

    Returns:
        Path: Directory containing the model files.

    Raises:
        ModelDownloadError: If the model is absent and the download fails.
        KeyboardInterrupt: If Ctrl-C ends the download while no screen is open.
    """
    target = model_dir()
    if is_model_present():
        return target

    received = _ReceivedBytes()
    try:
        with ctrl_c_signals() if is_screen_open else contextlib.nullcontext():
            _download_model(target, received=received, is_hidden=is_screen_open)
    except KeyboardInterrupt as error:
        if not is_screen_open:
            raise
        raise ModelDownloadError(
            MODEL_DOWNLOAD_FAILED_MESSAGE.format(cause=STOPPED_CAUSE),
            _DownloadFailure(STOPPED_CAUSE).advise(is_screen_open=True),
        ) from error
    except Exception as error:
        failure = _describe_failure(error, folder=target.parent, received=received.completed)
        raise ModelDownloadError(
            MODEL_DOWNLOAD_FAILED_MESSAGE.format(cause=failure.cause),
            failure.advise(is_screen_open=is_screen_open),
        ) from error
    return target


def ensure_model() -> Path:
    """Download the similarity model on first use and return its directory.

    The model lives outside the virtualenv so package upgrades never remove it.

    Returns:
        Path: Directory containing the model files.

    Raises:
        cappa.Exit: If the model is absent and the download fails.
    """
    try:
        return fetch_model()
    except ModelDownloadError as error:
        print_error(error.problem, f"{NO_FILES_CHANGED_MESSAGE} {error.advice}", CLEAN_WORKS_HELP)
        raise cappa.Exit(code=1) from error


def _is_complete(target: Path) -> bool:
    """Report whether a folder holds a finished download of the pinned model."""
    sentinel = target / _SENTINEL_NAME
    return (
        sentinel.is_file()
        and sentinel.read_text() == MODEL_REVISION
        and _model_files_present(target)
    )


class _ReceivedBytes:
    """Add up the bytes of all files, which several threads download at the same time."""

    def __init__(self) -> None:
        self.completed = 0
        self.total = 0
        self._lock = threading.Lock()

    def report(self, *, completed: int, total: int, line: ProgressLine) -> None:
        """Take the byte count of one bar. Each bar counts all files, so the highest one is right."""
        with self._lock:
            self.completed = max(self.completed, completed)
            self.total = max(self.total, total)
            line.update(completed=self.completed, total=self.total)


def _describe_megabytes(completed: int, total: int) -> str:
    return f"{completed / _BYTES_PER_MEGABYTE:,.0f} of {total / _BYTES_PER_MEGABYTE:,.0f} MB"


def _progress_bar_class(
    *, received: _ReceivedBytes, line: ProgressLine, interrupt: InterruptFlag
) -> "type[tqdm]":
    """Build the class huggingface_hub reports to, which draws nothing itself.

    Args:
        received (_ReceivedBytes): Where the bytes of all files add up.
        line (ProgressLine): The line that shows them.
        interrupt (InterruptFlag): Set once the user pressed Ctrl-C.

    Returns:
        type[tqdm]: The class to pass as `tqdm_class`.
    """
    from huggingface_hub.utils import tqdm  # noqa: PLC0415

    class ReportingBar(tqdm):
        def __init__(self, *args: object, **kwargs: object) -> None:
            kwargs["disable"] = True
            super().__init__(*args, **kwargs)
            # Another bar counts files
            self._counts_bytes = kwargs.get("unit") == "B"

        def update(self, n: float | None = 1) -> None:
            if interrupt.raised:
                raise DownloadStoppedError
            # Several threads share this bar
            with self.get_lock():
                self.n += n or 0
            self._report()

        def refresh(self, *_args: object, **_kwargs: object) -> None:
            # Called when another file adds to the total, before its first bytes arrive
            self._report()

        def _report(self) -> None:
            if self._counts_bytes:
                received.report(completed=int(self.n), total=int(self.total or 0), line=line)

    return ReportingBar


class _Connections:
    """Close the open connections of a download, so no thread waits for a silent server.

    The library reads in threads that Ctrl-C does not reach, and tries again after a lost connection.
    """

    def __init__(self) -> None:
        self._are_closed = False
        self._sockets: list[socket.socket] = []

    @contextlib.contextmanager
    def watch(self) -> Generator[None]:
        """Follow every request that the library sends inside the block."""
        from httpx2 import Client  # noqa: PLC0415
        from huggingface_hub import get_session, set_client_factory  # noqa: PLC0415

        # Its request hook applies the offline setting of the library
        library_hooks = get_session().event_hooks
        watched_hooks = {
            "request": [*library_hooks["request"], self._refuse_when_closed],
            "response": [*library_hooks["response"], self._remember],
        }
        # The other options are those of the clients that the library creates
        build_client = partial(Client, follow_redirects=True, timeout=None)

        # The library replaces its client after a lost connection, so hooks on one client get lost
        set_client_factory(partial(build_client, event_hooks=watched_hooks))
        try:
            yield
        finally:
            set_client_factory(partial(build_client, event_hooks=library_hooks))

    def close(self) -> None:
        """End every read that is waiting, and refuse new requests."""
        self._are_closed = True
        for connection in self._sockets:
            # The server may have closed it already
            with contextlib.suppress(OSError):
                # The method of a TLS socket would also drop the state its reading thread uses
                socket.socket.shutdown(connection, socket.SHUT_RDWR)

    def _refuse_when_closed(self, _request: "Request") -> None:
        if self._are_closed:
            raise DownloadStoppedError

    def _remember(self, response: "Response") -> None:
        connection = response.extensions["network_stream"].get_extra_info("socket")
        if isinstance(connection, socket.socket):
            self._sockets.append(connection)
        self._refuse_when_closed(response.request)


def _require_connection() -> None:
    """Ask the model server for any answer, because the library retries for long without a connection.

    Raises:
        httpx2.ConnectError: If nothing answers at the address of the server.
        httpx2.ConnectTimeout: If the server does not accept the connection in time.
        huggingface_hub.errors.OfflineModeIsEnabled: If the settings of the library forbid downloads.
    """
    from httpx2 import ConnectError, ConnectTimeout, HTTPError  # noqa: PLC0415
    from huggingface_hub import constants, get_session  # noqa: PLC0415

    try:
        get_session().head(constants.ENDPOINT, timeout=_CONNECTION_CHECK_SECONDS)
    except (ConnectError, ConnectTimeout):
        raise
    except HTTPError:
        # There is a connection, and the download reports what is wrong with the server
        return


def _put_in_place(downloaded: Path, *, target: Path) -> None:
    """Rename a complete download to the model folder, unless another run did the same meanwhile.

    Args:
        downloaded (Path): The folder with the complete model.
        target (Path): The model folder. An incomplete one is replaced.

    Raises:
        OSError: If the folder cannot be renamed.
    """
    if _is_complete(target):
        return
    # What cannot be deleted makes the rename fail, which reports it
    shutil.rmtree(target, ignore_errors=True)
    try:
        downloaded.rename(target)
    except OSError:
        if not _is_complete(target):
            raise


def _download_model(target: Path, *, received: _ReceivedBytes, is_hidden: bool) -> None:
    """Download the model next to its folder, and move it there once it is complete.

    A download that fails or is stopped therefore never leaves files that a later run could take
    for a model.

    Args:
        target (Path): The model folder. An incomplete one is replaced.
        received (_ReceivedBytes): Counts the bytes that arrive.
        is_hidden (bool): Whether to draw no progress line.

    Raises:
        EOFError: If a file is missing or empty after the download.
        OSError: If the folder cannot be written.
        KeyboardInterrupt: If the user pressed Ctrl-C.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    # Plain downloads report every chunk to the bar, which is where Ctrl-C stops them
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    # Loading the library takes longer than most runs, and only a download needs it
    from huggingface_hub import constants, snapshot_download  # noqa: PLC0415

    constants.DOWNLOAD_CHUNK_SIZE = _CHUNK_BYTES  # ty: ignore[invalid-assignment]
    connections = _Connections()
    logging.getLogger("huggingface_hub").setLevel(logging.CRITICAL)

    with tempfile.TemporaryDirectory(
        dir=target.parent, prefix=".download-", ignore_cleanup_errors=True
    ) as temporary:
        downloaded = Path(temporary) / target.name
        downloaded.mkdir()
        with (
            warnings.catch_warnings(action="ignore"),
            ProgressLine(
                DOWNLOADING_LABEL, describe=_describe_megabytes, is_hidden=is_hidden
            ) as line,
            connections.watch(),
            stop_other_threads(connections.close) as interrupt,
        ):
            _require_connection()
            snapshot_download(
                repo_id=MODEL_REPO,
                revision=MODEL_REVISION,
                local_dir=str(downloaded),
                allow_patterns=list(_MODEL_FILES),
                tqdm_class=_progress_bar_class(received=received, line=line, interrupt=interrupt),
            )
        if not _model_files_present(downloaded):
            msg = f"Expected {len(_MODEL_FILES)} files with content in {downloaded}"
            raise EOFError(msg)
        (downloaded / _SENTINEL_NAME).write_text(MODEL_REVISION)
        _put_in_place(downloaded, target=target)


def _error_chain(error: BaseException) -> Iterator[BaseException]:
    """Yield an error and the errors that caused it, the outermost first."""
    current: BaseException | None = error
    while current is not None:
        yield current
        current = current.__cause__ or current.__context__


def _describe_failure(error: Exception, *, folder: Path, received: int) -> _DownloadFailure:
    """Say in plain words why a download failed.

    The HTTP library wraps the errors of the operating system, so the whole chain counts.

    Args:
        error (Exception): What stopped the download.
        folder (Path): The folder the model goes in.
        received (int): How many bytes arrived before the error.

    Returns:
        _DownloadFailure: The cause and what to do.
    """
    chain = list(_error_chain(error))
    numbers = {cause.errno for cause in chain if isinstance(cause, OSError)}
    if numbers & {errno.ENOSPC, errno.EDQUOT}:
        return _DownloadFailure(NO_SPACE_CAUSE, advice="Free some space, then {retry}.")
    # Only errors about files name one, so a blocked connection is not taken for a file
    if any(isinstance(cause, OSError) and cause.filename is not None for cause in chain):
        return _DownloadFailure(
            CANNOT_WRITE_CAUSE.format(folder=folder),
            advice="Make that folder writable, or set NEATFILE_MODEL_DIR to another folder.",
        )
    return _describe_network_failure(chain, numbers=numbers, received=received)


def _describe_network_failure(
    chain: Sequence[BaseException], *, numbers: AbstractSet[int | None], received: int
) -> _DownloadFailure:
    """Say in plain words why a download failed that could write its files.

    Args:
        chain (Sequence[BaseException]): The error and its causes.
        numbers (AbstractSet[int | None]): The error numbers of the operating system among them.
        received (int): How many bytes arrived before the error.

    Returns:
        _DownloadFailure: The cause and what to do.
    """
    from huggingface_hub.errors import HfHubHTTPError, OfflineModeIsEnabled  # noqa: PLC0415

    if any(isinstance(cause, OfflineModeIsEnabled) for cause in chain):
        return _DownloadFailure(
            OFFLINE_MODE_CAUSE, advice="Unset it, then run the same command again."
        )
    for cause in chain:
        if isinstance(cause, HfHubHTTPError):
            return _DownloadFailure(
                SERVER_ERROR_CAUSE.format(status=cause.response.status_code),
                advice="{retry} later.",
            )
    if received or isinstance(chain[0], EOFError):
        return _DownloadFailure(INCOMPLETE_CAUSE)
    if numbers & _NO_NETWORK_ERRNOS or any(
        isinstance(cause, ConnectionError | TimeoutError | socket.gaierror) for cause in chain
    ):
        return _DownloadFailure(NO_INTERNET_CAUSE, advice="Connect and {retry}.")
    lines = str(chain[0]).splitlines()
    return _DownloadFailure(lines[0].rstrip(".") if lines else type(chain[0]).__name__)


def _model_files_present(target: Path) -> bool:
    """Return True when every model file exists and is non-empty.

    Args:
        target (Path): The model directory.

    Returns:
        bool: Whether the file set looks complete.
    """
    return all(
        (target / name).is_file() and (target / name).stat().st_size > 0 for name in _MODEL_FILES
    )
