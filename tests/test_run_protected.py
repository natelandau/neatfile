"""Tests for the script that keeps test and trial runs away from the developer's real files."""

import json
import os
import re
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from scripts import run_protected

# Read during collection, before a fixture replaces the home folder of each test
SUITE_HOME = Path(os.environ["HOME"])


@pytest.mark.parametrize(
    "test_path", ["tests/utilities/test_paths.py", "src/neatfile/constants.py"]
)
@pytest.mark.parametrize(
    ("home", "xdg_state_home"),
    [
        pytest.param(run_protected.REAL_HOME, None, id="real-home"),
        pytest.param(
            None,
            "state",
            id="writable-real-folder",
            marks=pytest.mark.skipif(sys.platform != "darwin", reason="only macOS blocks writes"),
        ),
    ],
)
def test_pytest_stops_without_protection(tmp_path, home, xdg_state_home, test_path) -> None:
    """Verify pytest on one file runs no test when that test could reach real files."""
    # Given: An environment that leads to real files
    environment = {**os.environ, "HOME": str(home or tmp_path)}
    if xdg_state_home:
        (tmp_path / xdg_state_home).mkdir()
        environment["XDG_STATE_HOME"] = str(tmp_path / xdg_state_home)

    # When: Running one file that holds no check of its own
    result = subprocess.run(  # noqa: S603
        [
            sys.executable,
            *("-m", "pytest", test_path, "--no-cov"),
            *("-o", f"cache_dir={tmp_path / 'cache'}"),
        ],
        capture_output=True,
        check=False,
        cwd=run_protected.CHECKOUT,
        env=environment,
        text=True,
    )

    # Then: It stops before any test, and names the folder
    assert result.returncode != 0
    assert "passed" not in result.stdout
    folder = home or (tmp_path / xdg_state_home).resolve()
    stop_message = run_protected.UNPROTECTED_TESTS_MESSAGE.format(folder=folder)
    assert stop_message in result.stdout + result.stderr


def test_command_gets_empty_home(tmp_path) -> None:
    """Verify a protected command sees an empty home, no XDG folders, and its own arguments."""
    # Given: A command that reports what it sees, and XDG folders in the checkout, which stay allowed
    xdg_home = run_protected.CHECKOUT / ".cache" / "xdg"
    report = (
        "import json, os, sys;"
        "print(json.dumps([os.environ['HOME'], os.listdir(os.environ['HOME']),"
        " [name for name in os.environ if name in sys.argv[2:]], sys.argv[1]]));"
        "sys.exit(7)"
    )
    xdg_variables = ["XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"]

    # When: Running it through the script
    result = subprocess.run(  # noqa: S603
        [
            sys.executable,
            run_protected.__file__,
            sys.executable,
            "-c",
            report,
            "--dash",
            *xdg_variables,
        ],
        capture_output=True,
        check=False,
        env={**os.environ, **dict.fromkeys(xdg_variables, str(xdg_home))},
        text=True,
    )

    # Then: The home is empty and temporary, and the exit code is the command's own
    assert result.returncode == 7, result.stderr
    home, contents, inherited_variables, argument = json.loads(result.stdout)
    assert Path(home) not in {run_protected.REAL_HOME, SUITE_HOME}
    assert contents == []
    assert inherited_variables == []
    assert argument == "--dash"
    assert not Path(home).exists()


def test_sandbox_blocks_writes_outside_writable_folders(tmp_path) -> None:
    """Verify a sandboxed process writes to an allowed folder and nowhere else."""
    # Given: A checkout reached through a link, beside a stand-in for the real home
    home = tmp_path / "home"
    checkout = tmp_path / 'check"out (1)'
    link = tmp_path / "link"
    home.mkdir()
    checkout.mkdir()
    link.symlink_to(checkout)
    if sys.platform != "darwin" or not run_protected.can_start_sandbox([link]):
        pytest.skip("sandbox-exec cannot start here")

    # When: Writing to both
    writes = [
        subprocess.run(  # noqa: S603
            run_protected.sandbox_command(
                [sys.executable, "-c", "import sys; open(sys.argv[1], 'x')", str(folder / "new")],
                writable_folders=[link],
            ),
            capture_output=True,
            check=False,
        ).returncode
        for folder in (checkout, home)
    ]

    # Then: Only the write to the checkout works
    assert writes == [0, 1]
    assert (checkout / "new").exists()
    assert not (home / "new").exists()


def _protect(home, *, writable_folder, environ=None) -> list[str]:
    """Choose the command line that runs neatfile beside a stand-in for the real home."""
    return run_protected.protect_command(
        ["neatfile"], writable_folders=[writable_folder], real_home=home, environ=environ or {}
    )


@pytest.fixture
def macos_without_sandbox(monkeypatch) -> None:
    """Act as macOS inside another sandbox, where a second one cannot start."""
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(run_protected, "can_start_sandbox", lambda writable_folders: False)


@pytest.fixture
def protected_home(tmp_path) -> Iterator[Path]:
    """Return a stand-in for the real home that holds folders and refuses writes."""
    home = tmp_path / "home"
    folders = [
        home / name for name in ("Desktop", "Documents", "Music", ".config/neatfile", "neatfile")
    ]
    for folder in folders:
        folder.mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    (home / "Downloads").symlink_to(tmp_path / "elsewhere")
    # A checkout in the home folder stays writable
    closed = [tmp_path / "elsewhere", *folders[:-1], home / ".config", home]
    for folder in closed:
        folder.chmod(0o500)
    yield home
    for folder in reversed(closed):
        folder.chmod(0o700)


@pytest.mark.usefixtures("macos_without_sandbox")
@pytest.mark.parametrize("ci", ["", "1"])
@pytest.mark.parametrize(
    ("writable", "environ"),
    [
        pytest.param(None, {}, id="nothing"),
        pytest.param(None, {"XDG_STATE_HOME": ""}, id="empty-variable"),
        pytest.param("home", {}, id="home"),
        pytest.param("home/Documents", {}, id="documents"),
        pytest.param("home/.config/neatfile", {}, id="settings"),
        pytest.param("elsewhere", {}, id="linked-downloads"),
        pytest.param("chosen", {"XDG_STATE_HOME": "{tmp_path}/chosen"}, id="chosen-state"),
        pytest.param("home/Music", {"XDG_DATA_HOME": "~/Music"}, id="home-shorthand"),
        pytest.param("chosen", {"XDG_DATA_HOME": "{tmp_path}/chosen/a/b"}, id="missing-folder"),
    ],
)
def test_macos_run_without_a_sandbox(
    tmp_path, monkeypatch, protected_home, writable, environ, ci
) -> None:
    """Verify a command runs without a sandbox only when every folder of real files is closed."""
    # Given: At most one folder that something outside does not protect
    monkeypatch.setenv("CI", ci)
    environ = {name: value.format(tmp_path=tmp_path) for name, value in environ.items()}
    if writable:
        (tmp_path / writable).mkdir(exist_ok=True)
        (tmp_path / writable).chmod(0o700)

    # When/Then: The command runs as it is, or the run stops and names the folder
    checkout = protected_home / "neatfile"
    if writable is None:
        command = _protect(protected_home, writable_folder=checkout, environ=environ)
        assert command == ["neatfile"]
    else:
        with pytest.raises(SystemExit) as stop:
            _protect(protected_home, writable_folder=checkout, environ=environ)
        assert stop.value.code == run_protected.WRITABLE_REAL_FOLDER_MESSAGE.format(
            command="neatfile", folder=tmp_path / writable
        )


@pytest.mark.parametrize("folder", ["", "home", "home/Documents", "elsewhere"])
def test_writable_folder_never_holds_real_files(
    tmp_path, monkeypatch, protected_home, folder
) -> None:
    """Verify a temporary folder that is or holds the real home stops the run."""
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(run_protected, "can_start_sandbox", lambda writable_folders: True)

    assert "neatfile" in _protect(protected_home, writable_folder=protected_home / "neatfile")
    with pytest.raises(SystemExit, match=re.escape(str(tmp_path / folder))):
        _protect(protected_home, writable_folder=tmp_path / folder)


@pytest.mark.parametrize("is_started", [False, True], ids=["before-start", "after-start"])
def test_termination_at_the_start_leaves_nothing(tmp_path, is_started) -> None:
    """Verify a SIGTERM around the start of the command ends it and removes its home folder."""
    # Given: A script that gets SIGTERM just before or just after it starts a long command
    script = f"""
import os, signal, subprocess, sys
from scripts import run_protected

start = subprocess.Popen

def start_with_signal(*args, **options):
    if "env" not in options:
        return start(*args, **options)
    if {is_started}:
        process = start(*args, **options)
        os.kill(os.getpid(), signal.SIGTERM)
        return process
    os.kill(os.getpid(), signal.SIGTERM)
    return start(*args, **options)

subprocess.Popen = start_with_signal
sys.exit(run_protected.run_protected(["/bin/sleep", "20"]))
"""

    # When: Running it with a temporary folder of its own
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script],
        capture_output=True,
        check=False,
        env={
            **os.environ,
            "TMPDIR": str(tmp_path),
            "PYTHONPATH": str(run_protected.CHECKOUT),
        },
        # Captured output stays open while the command runs, so this also proves that it ended
        timeout=10,
    )

    # Then: The exit code names the signal, and the home folder is gone
    assert result.returncode == 128 + signal.SIGTERM, result.stderr
    assert not list(tmp_path.glob("neatfile-home-*"))


@pytest.mark.usefixtures("macos_without_sandbox")
def test_linked_settings_file_is_checked(tmp_path, protected_home) -> None:
    """Verify a settings file that links to a writable file elsewhere stops the run."""
    # Given: The settings file links to a file in a writable dotfiles folder
    dotfiles = tmp_path / "dotfiles"
    dotfiles.mkdir()
    (dotfiles / "config.toml").touch()
    settings_folder = protected_home / ".config" / "neatfile"
    settings_folder.chmod(0o700)
    (settings_folder / "config.toml").symlink_to(dotfiles / "config.toml")
    settings_folder.chmod(0o500)

    # When/Then: The run stops and names the file the link leads to
    with pytest.raises(SystemExit, match=re.escape(str(dotfiles / "config.toml"))):
        _protect(protected_home, writable_folder=protected_home / "neatfile")


@pytest.mark.usefixtures("macos_without_sandbox")
def test_folder_that_cannot_be_checked_stops_the_run(tmp_path, protected_home) -> None:
    """Verify a folder whose parent cannot be read counts as writable, with no traceback."""
    locked = tmp_path / "locked"
    (locked / "state").mkdir(parents=True)
    locked.chmod(0)
    try:
        with pytest.raises(SystemExit) as stop:
            _protect(
                protected_home,
                writable_folder=protected_home / "neatfile",
                environ={"XDG_STATE_HOME": str(locked / "state")},
            )
        assert stop.value.code == run_protected.UNCHECKED_REAL_FOLDER_MESSAGE.format(
            command="neatfile", folder=locked / "state" / "neatfile"
        )
    finally:
        locked.chmod(0o700)


@pytest.mark.parametrize("can_start", [True, False], ids=["sandbox", "outer-sandbox"])
def test_folders_inside_the_checkout_stay_writable(
    tmp_path, monkeypatch, protected_home, can_start
) -> None:
    """Verify XDG folders inside the checkout never stop a run, and others in a temporary folder do."""
    # Given: A checkout and a temporary folder, each with a state folder in it
    checkout = protected_home / "neatfile"
    temporary = tmp_path / "temporary"
    (checkout / ".development" / "state").mkdir(parents=True)
    (temporary / "state").mkdir(parents=True)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(run_protected, "CHECKOUT", checkout)
    monkeypatch.setattr(run_protected, "can_start_sandbox", lambda writable_folders: can_start)

    def protect(state_home: Path) -> list[str]:
        return run_protected.protect_command(
            ["neatfile"],
            writable_folders=[checkout, temporary],
            real_home=protected_home,
            environ={"XDG_STATE_HOME": str(state_home)},
        )

    # When/Then: Only the state folder in the temporary folder stops the run
    assert "neatfile" in protect(checkout / ".development" / "state")
    with pytest.raises(SystemExit, match=re.escape(str(temporary / "state" / "neatfile"))):
        protect(temporary / "state")
