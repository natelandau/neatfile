"""Test downloading the word-matching model."""

import contextlib
import errno
import logging
import os
import signal
import socket
import threading
import warnings
from collections.abc import Callable, Generator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import cappa
import huggingface_hub
import pytest
from huggingface_hub.errors import LocalEntryNotFoundError, OfflineModeIsEnabled
from huggingface_hub.utils import tqdm
from pytest_mock import MockerFixture

from neatfile.utils import model_download


def _write_model_files(target: Path, empty: str | None = None) -> None:
    """Write every model file with content, leaving `empty` as a zero-byte file."""
    target.mkdir(parents=True, exist_ok=True)
    for name in model_download._MODEL_FILES:
        (target / name).write_bytes(b"" if name == empty else b"data")


def _fake_download(**kwargs: object) -> None:
    """Stand in for snapshot_download by writing complete model files."""
    _write_model_files(Path(str(kwargs["local_dir"])))


def _mark_complete(target: Path) -> None:
    """Write the sentinel that marks a verified download."""
    (target / model_download._SENTINEL_NAME).write_text(model_download.MODEL_REVISION)


@pytest.fixture(autouse=True)
def model_server(monkeypatch: pytest.MonkeyPatch) -> Generator[str]:
    """Answer the connection check on this machine, so no test reaches the real server.

    The status is an error, because any answer proves that there is a connection.
    """

    class Unavailable(BaseHTTPRequestHandler):
        def do_HEAD(self) -> None:
            self.send_response_only(503)
            self.end_headers()

    with ThreadingHTTPServer(("127.0.0.1", 0), Unavailable) as server:
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        address = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setattr(huggingface_hub.constants, "ENDPOINT", address)
        yield address
        server.shutdown()


@pytest.fixture
def model_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return the empty folder that models are downloaded to."""
    folder = tmp_path / "models"
    folder.mkdir()
    monkeypatch.setenv("NEATFILE_MODEL_DIR", str(folder))
    return folder


def test_model_dir_honors_env_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Verify the model directory follows NEATFILE_MODEL_DIR when set."""
    # Given: An override directory
    monkeypatch.setenv("NEATFILE_MODEL_DIR", str(tmp_path))

    # Then: The model lives in a named subdirectory of the override
    assert model_download.model_dir() == tmp_path / model_download.MODEL_DIR_NAME


def test_model_dir_defaults_to_data_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify the model directory falls back to the XDG data directory."""
    # Given: No override
    monkeypatch.delenv("NEATFILE_MODEL_DIR", raising=False)

    # Then: The default is under DATA_DIR/models
    from neatfile.constants import DATA_DIR  # noqa: PLC0415

    assert model_download.model_dir() == DATA_DIR / "models" / model_download.MODEL_DIR_NAME


def test_ensure_model_skips_download_when_present(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mocker: MockerFixture
) -> None:
    """Verify a complete model directory is reused without any network call."""
    # Given: Every model file exists and the download was marked complete
    monkeypatch.setenv("NEATFILE_MODEL_DIR", str(tmp_path))
    target = tmp_path / model_download.MODEL_DIR_NAME
    _write_model_files(target)
    _mark_complete(target)
    download = mocker.patch("huggingface_hub.snapshot_download")

    # When: Ensuring the model
    result = model_download.ensure_model()

    # Then: No download happened
    assert result == target
    download.assert_not_called()


def test_ensure_model_redownloads_without_sentinel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mocker: MockerFixture
) -> None:
    """Verify a directory with every file but no completion sentinel is treated as unverified."""
    # Given: All files exist but nothing marks the download as complete
    monkeypatch.setenv("NEATFILE_MODEL_DIR", str(tmp_path))
    _write_model_files(tmp_path / model_download.MODEL_DIR_NAME)
    download = mocker.patch("huggingface_hub.snapshot_download", side_effect=_fake_download)

    # When: Ensuring the model
    model_download.ensure_model()

    # Then: The download runs again
    download.assert_called_once()


def test_ensure_model_redownloads_on_revision_change(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mocker: MockerFixture
) -> None:
    """Verify a sentinel from a different pinned revision does not count as complete."""
    # Given: A complete download of some other revision
    monkeypatch.setenv("NEATFILE_MODEL_DIR", str(tmp_path))
    target = tmp_path / model_download.MODEL_DIR_NAME
    _write_model_files(target)
    (target / model_download._SENTINEL_NAME).write_text("0000000000000000000000000000000000000000")
    download = mocker.patch("huggingface_hub.snapshot_download", side_effect=_fake_download)

    # When: Ensuring the model
    model_download.ensure_model()

    # Then: The pinned revision is downloaded and recorded
    download.assert_called_once()
    assert (target / model_download._SENTINEL_NAME).read_text() == model_download.MODEL_REVISION


def test_ensure_model_writes_sentinel_after_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mocker: MockerFixture
) -> None:
    """Verify a successful download is recorded so later runs skip verification of the files."""
    # Given: No model
    monkeypatch.setenv("NEATFILE_MODEL_DIR", str(tmp_path))
    mocker.patch("huggingface_hub.snapshot_download", side_effect=_fake_download)

    # When: Ensuring the model
    target = model_download.ensure_model()

    # Then: The sentinel names the pinned revision
    assert (target / model_download._SENTINEL_NAME).read_text() == model_download.MODEL_REVISION


def test_ensure_model_redownloads_partial_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mocker: MockerFixture
) -> None:
    """Verify a directory missing any model file is treated as incomplete."""
    # Given: Only some model files exist
    monkeypatch.setenv("NEATFILE_MODEL_DIR", str(tmp_path))
    target = tmp_path / model_download.MODEL_DIR_NAME
    target.mkdir()
    (target / "model.safetensors").touch()
    (target / "tokenizer.json").touch()
    download = mocker.patch("huggingface_hub.snapshot_download", side_effect=_fake_download)

    # When: Ensuring the model
    model_download.ensure_model()

    # Then: The download runs to fill in the missing files
    download.assert_called_once()


def test_ensure_model_downloads_when_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mocker: MockerFixture
) -> None:
    """Verify a missing model triggers a pinned, filtered snapshot download into the model directory."""
    # Given: An empty override directory
    monkeypatch.setenv("NEATFILE_MODEL_DIR", str(tmp_path))
    download = mocker.patch("huggingface_hub.snapshot_download", side_effect=_fake_download)

    # When: Ensuring the model
    result = model_download.ensure_model()

    # Then: The pinned files are downloaded and moved into the model directory
    assert result == tmp_path / model_download.MODEL_DIR_NAME
    download.assert_called_once()
    kwargs = download.call_args.kwargs
    assert kwargs["repo_id"] == model_download.MODEL_REPO
    assert kwargs["revision"] == model_download.MODEL_REVISION
    assert (result / "model.safetensors").read_bytes() == b"data"
    assert "model.safetensors" in kwargs["allow_patterns"]
    assert "tokenizer.json" in kwargs["allow_patterns"]


def _download_that_raises(error: BaseException) -> Callable[..., None]:
    """Return a stand-in for snapshot_download that fails after it wrote some files."""

    def _download(**kwargs: object) -> None:
        _write_model_files(Path(str(kwargs["local_dir"])), empty="model.safetensors")
        raise error

    return _download


def _lost_connection() -> LocalEntryNotFoundError:
    """Return the error huggingface_hub raises when it cannot look up the server."""
    error = LocalEntryNotFoundError("Check your connection")
    error.__cause__ = RuntimeError("wrapped by the HTTP library")
    error.__cause__.__cause__ = socket.gaierror(8, "nodename nor servname provided")
    return error


def _offline_mode() -> LocalEntryNotFoundError:
    error = LocalEntryNotFoundError("Outgoing traffic is disabled")
    error.__cause__ = OfflineModeIsEnabled("offline")
    return error


@pytest.mark.parametrize(
    ("error", "cause"),
    [
        (_lost_connection(), model_download.NO_INTERNET_CAUSE),
        (TimeoutError("timed out"), model_download.NO_INTERNET_CAUSE),
        (OSError(errno.ENETUNREACH, "Network is unreachable"), model_download.NO_INTERNET_CAUSE),
        (_offline_mode(), model_download.OFFLINE_MODE_CAUSE),
        (OSError(errno.ENOSPC, "No space left on device"), model_download.NO_SPACE_CAUSE),
        (
            PermissionError(errno.EACCES, "Permission denied", "/models"),
            model_download.CANNOT_WRITE_CAUSE.format(folder=""),
        ),
        (
            OSError(errno.EROFS, "Read-only", "/models"),
            model_download.CANNOT_WRITE_CAUSE.format(folder=""),
        ),
        (RuntimeError("the server moved"), "the server moved"),
    ],
    ids=[
        "no-connection",
        "timeout",
        "unreachable",
        "offline-mode",
        "disk-full",
        "no-permission",
        "read-only",
        "other",
    ],
)
def test_failed_download_names_the_cause(model_folder, mocker, capsys, error, cause) -> None:
    """Verify a person learns what stopped the download, and that nothing incomplete stays."""
    mocker.patch("huggingface_hub.snapshot_download", side_effect=_download_that_raises(error))

    with pytest.raises(cappa.Exit) as excinfo:
        model_download.ensure_model()

    assert excinfo.value.code == 1
    message = " ".join(capsys.readouterr().err.split())
    assert model_download.MODEL_DOWNLOAD_FAILED_MESSAGE.format(cause=cause) in message
    assert model_download.CLEAN_WORKS_HELP in message
    assert not list(model_folder.iterdir())


def test_first_run_without_a_connection_stops_at_once(
    model_folder, mocker, monkeypatch, capsys
) -> None:
    """Verify a person without internet does not wait for the download library to try again."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        closed_port = server.getsockname()[1]
    monkeypatch.setattr(huggingface_hub.constants, "ENDPOINT", f"http://127.0.0.1:{closed_port}")
    download = mocker.patch("huggingface_hub.snapshot_download")

    with pytest.raises(cappa.Exit):
        model_download.ensure_model()

    assert model_download.NO_INTERNET_CAUSE in " ".join(capsys.readouterr().err.split())
    download.assert_not_called()


def test_two_runs_that_finish_the_same_download_both_work(model_folder, mocker) -> None:
    """Verify a run uses the model that another run put in place a moment earlier."""
    rename = Path.rename

    def _rename_after_the_other_run(path: Path, target: Path) -> Path:
        if not target.exists():
            _write_model_files(target)
            _mark_complete(target)
        return rename(path, target)

    mocker.patch("huggingface_hub.snapshot_download", side_effect=_fake_download)
    mocker.patch.object(Path, "rename", _rename_after_the_other_run)

    assert model_download.ensure_model() == model_download.model_dir()


@pytest.mark.parametrize("raises", [True, False], ids=["error", "missing-file"])
def test_download_that_stops_halfway_is_incomplete(model_folder, mocker, capsys, raises) -> None:
    """Verify a connection lost after some data is not reported as having no connection."""

    def _stop_halfway(*, local_dir: str, tqdm_class: type[tqdm], **_options: object) -> None:
        _write_model_files(Path(local_dir), empty="model.safetensors")
        tqdm_class(unit="B", total=100).update(40)
        if raises:
            raise ConnectionResetError(errno.ECONNRESET, "Connection reset by peer")

    mocker.patch("huggingface_hub.snapshot_download", side_effect=_stop_halfway)

    with pytest.raises(cappa.Exit):
        model_download.ensure_model()

    assert model_download.INCOMPLETE_CAUSE in " ".join(capsys.readouterr().err.split())
    assert not list(model_folder.iterdir())


def test_model_folder_that_cannot_be_made_is_an_error(model_folder, mocker, capsys) -> None:
    """Verify a file in the way of the model folder gives a message and no download."""
    model_folder.rmdir()
    model_folder.write_text("not a folder")
    download = mocker.patch("huggingface_hub.snapshot_download")

    with pytest.raises(cappa.Exit):
        model_download.ensure_model()

    cause = model_download.CANNOT_WRITE_CAUSE.format(folder="")
    assert cause.strip() in " ".join(capsys.readouterr().err.split())
    download.assert_not_called()


def test_ctrl_c_during_the_download_stops_every_thread(model_folder, mocker) -> None:
    """Verify Ctrl-C reaches the threads that download, and leaves no model for a later run."""
    stopped_threads: list[str] = []

    def _interrupted_download(
        *, local_dir: str, tqdm_class: type[tqdm], **_options: object
    ) -> None:
        _write_model_files(Path(local_dir))
        bar = tqdm_class(unit="B", total=100)

        def _receive() -> None:
            try:
                while True:
                    bar.update(0)
            except model_download.DownloadStoppedError:
                stopped_threads.append("worker")

        worker = threading.Thread(target=_receive, daemon=True)
        worker.start()
        try:
            signal.raise_signal(signal.SIGINT)
        finally:
            worker.join(timeout=10)

    mocker.patch("huggingface_hub.snapshot_download", side_effect=_interrupted_download)
    handler_before = signal.getsignal(signal.SIGINT)

    with pytest.raises(KeyboardInterrupt):
        model_download.ensure_model()

    assert stopped_threads == ["worker"]
    assert not list(model_folder.iterdir())
    assert signal.getsignal(signal.SIGINT) == handler_before


@pytest.fixture
def silent_server() -> Generator[str]:
    """Return the address of a server on this machine that starts an answer and never ends it."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        connections: list[socket.socket] = []

        def _answer() -> None:
            # Closing the server ends the wait for another connection
            with contextlib.suppress(OSError):
                while True:
                    connection, _ = server.accept()
                    connections.append(connection)
                    connection.recv(4096)
                    connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\nstart")

        thread = threading.Thread(target=_answer, daemon=True)
        thread.start()
        yield f"http://127.0.0.1:{server.getsockname()[1]}"
        for connection in connections:
            connection.close()


def test_ctrl_c_ends_a_download_that_receives_nothing(model_folder, mocker, silent_server) -> None:
    """Verify Ctrl-C does not wait for a server that stopped sending, nor for another try.

    The library opens a new client after a lost connection, so that one must stop too.
    """
    is_reading = threading.Event()
    errors: list[Exception] = []

    def _stalled_download(**_options: object) -> None:
        huggingface_hub.close_session()

        def _receive() -> None:
            for _attempt in range(2):
                try:
                    with huggingface_hub.get_session().stream("GET", silent_server) as response:
                        is_reading.set()
                        response.read()
                except Exception as error:  # noqa: BLE001
                    errors.append(error)

        worker = threading.Thread(target=_receive, daemon=True)
        worker.start()
        assert is_reading.wait(timeout=10)
        try:
            signal.raise_signal(signal.SIGINT)
        finally:
            worker.join(timeout=10)

    mocker.patch("huggingface_hub.snapshot_download", side_effect=_stalled_download)

    with pytest.raises(KeyboardInterrupt):
        model_download.ensure_model()

    assert len(errors) == 2
    assert isinstance(errors[1], model_download.DownloadStoppedError)
    # A later download in the same process is not refused
    with huggingface_hub.get_session().stream("GET", silent_server) as response:
        assert response.is_success


def test_download_progress_counts_the_bytes_of_every_file(model_folder, mocker) -> None:
    """Verify the line follows the bytes, not the number of files or a second byte count."""
    update = mocker.spy(model_download.ProgressLine, "update")
    totals_before_any_byte: list[dict[str, int]] = []

    def _download(*, local_dir: str, tqdm_class: type[tqdm], **_options: object) -> None:
        _write_model_files(Path(local_dir))
        received, written = (tqdm_class(unit="B", total=0) for _ in range(2))
        files = tqdm_class(desc="Fetching 7 files", total=7)
        for bar in (received, written):
            bar.total += 1000
            bar.refresh()
        totals_before_any_byte.append(update.call_args.kwargs)
        for bar in (received, written):
            bar.update(600)
        files.update(1)

    mocker.patch("huggingface_hub.snapshot_download", side_effect=_download)

    model_download.ensure_model()

    assert totals_before_any_byte == [{"completed": 0, "total": 1000}]
    assert update.call_args.kwargs == {"completed": 600, "total": 1000}


def test_download_prints_nothing_of_its_own(model_folder, mocker, capfd) -> None:
    """Verify bars, log lines, and warnings of the download library do not reach the terminal."""

    def _noisy_download(*, local_dir: str, tqdm_class: type[tqdm], **_options: object) -> None:
        _write_model_files(Path(local_dir))
        with tqdm_class(unit="B", total=100, desc="Downloading bytes") as bar:
            bar.update(100)
            bar.set_description("Reconstruction complete")
        logging.getLogger("huggingface_hub.file_download").warning("Trying to resume download...")
        warnings.warn("Not enough free disk space", stacklevel=1)

    mocker.patch("huggingface_hub.snapshot_download", side_effect=_noisy_download)

    model_download.ensure_model()

    captured = capfd.readouterr()
    assert not captured.out
    assert not captured.err


def test_fetch_model_reports_a_failure_without_printing(model_folder, mocker, capsys) -> None:
    """Verify a failed download never writes over a screen that is open."""
    mocker.patch(
        "huggingface_hub.snapshot_download", side_effect=_download_that_raises(ConnectionError())
    )

    with pytest.raises(model_download.ModelDownloadError) as error:
        model_download.fetch_model(is_screen_open=True)

    assert model_download.NO_INTERNET_CAUSE in error.value.problem
    # The command is still running, so running it again is no advice
    assert "command" not in error.value.advice
    assert capsys.readouterr() == ("", "")


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores folder permissions")
def test_model_folder_that_cannot_be_read_is_an_error(model_folder) -> None:
    """Verify a locked folder counts as no model, and the download says which folder it is."""
    model_folder.chmod(0)
    try:
        assert not model_download.is_model_present()
        with pytest.raises(model_download.ModelDownloadError) as error:
            model_download.fetch_model(is_screen_open=True)
    finally:
        model_folder.chmod(0o700)

    assert str(model_folder) in error.value.problem


def test_ctrl_c_under_an_open_screen_is_an_error(model_folder, mocker) -> None:
    """Verify Ctrl-C ends the download without ending the program behind the screen."""

    def _interrupted_download(**_options: object) -> None:
        signal.raise_signal(signal.SIGINT)

    mocker.patch("huggingface_hub.snapshot_download", side_effect=_interrupted_download)

    with pytest.raises(model_download.ModelDownloadError, match=model_download.STOPPED_CAUSE):
        model_download.fetch_model(is_screen_open=True)

    assert not list(model_folder.iterdir())
