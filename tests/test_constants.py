"""Tests for the locations neatfile keeps its files in."""

import os
import runpy
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from neatfile import constants
from neatfile.features.journal import JOURNAL_FILENAME


@pytest.fixture
def journals_after_run(tmp_path: Path) -> Callable[..., list[Path]]:
    """Return a function that renames a file with a copy of neatfile and lists the journals it left."""

    def _journals_after_run(package_parent: str, *, environment: dict[str, str]) -> list[Path]:
        parent = tmp_path / package_parent
        shutil.copytree(
            src=constants.PACKAGE_ROOT_PATH,
            dst=parent / "neatfile",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        inbox = tmp_path / "inbox"
        inbox.mkdir()
        (inbox / "Foo Bar.txt").touch()
        inherited = {key: value for key, value in os.environ.items() if not key.startswith("XDG_")}
        subprocess.run(  # noqa: S603
            [sys.executable, "-m", "neatfile.cli", "clean", "--yes", "--case", "lower", str(inbox)],
            capture_output=True,
            check=True,
            cwd=tmp_path,
            env={
                **inherited,
                "HOME": str(tmp_path / "home"),
                "PYTHONPATH": str(parent),
                **environment,
            },
        )
        return [path.relative_to(tmp_path) for path in tmp_path.rglob(JOURNAL_FILENAME)]

    return _journals_after_run


@pytest.mark.parametrize(
    ("package_parent", "has_dev_config", "state_home", "expected"),
    [
        pytest.param("src", True, None, ".development/state", id="checkout-with-sandbox"),
        pytest.param("src", True, "chosen", "chosen", id="chosen-state-folder-wins"),
        pytest.param("src", False, None, "home/.local/state", id="checkout-without-sandbox"),
        pytest.param("lib/python3/site-packages", True, None, "home/.local/state", id="installed"),
    ],
)
def test_undo_journal_location(
    tmp_path, journals_after_run, package_parent, has_dev_config, state_home, expected
) -> None:
    """Verify only a run that loads the development settings keeps its journal in the sandbox."""
    # Given: A development sandbox in the folder neatfile runs in
    sandbox = tmp_path / ".development"
    sandbox.mkdir()
    if has_dev_config:
        (sandbox / "dev-config.toml").write_text('separator = "dash"\n')
    environment = {}
    if state_home is not None:
        environment["XDG_STATE_HOME"] = str(tmp_path / state_home)

    # When: Renaming a file
    journals = journals_after_run(package_parent, environment=environment)

    # Then: The only journal is in the expected folder
    assert journals == [Path(expected) / constants.PACKAGE_NAME / JOURNAL_FILENAME]


@pytest.mark.parametrize(
    ("variable", "folder", "default"),
    [
        ("XDG_CONFIG_HOME", "CONFIG_DIR", ".config"),
        ("XDG_DATA_HOME", "DATA_DIR", ".local/share"),
        ("XDG_STATE_HOME", "STATE_DIR", ".local/state"),
    ],
)
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(None, None, id="not-set"),
        pytest.param("", None, id="empty"),
        pytest.param("chosen", None, id="relative"),
        pytest.param("~no-such-user/chosen", None, id="home-of-an-unknown-user"),
        pytest.param("~/chosen", "chosen", id="home-shorthand"),
        pytest.param("{home}/chosen", "chosen", id="absolute"),
    ],
)
def test_user_folder_location(
    tmp_path, monkeypatch, variable, folder, default, value, expected
) -> None:
    """Verify an XDG variable sets its folder only when it holds an absolute path."""
    # Given: A copy of the module outside any sandbox, and one variable
    module = tmp_path / "src" / "neatfile" / "constants.py"
    module.parent.mkdir(parents=True)
    shutil.copy(src=constants.PACKAGE_ROOT_PATH / "constants.py", dst=module)
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(tmp_path)
    if value is None:
        monkeypatch.delenv(variable, raising=False)
    else:
        monkeypatch.setenv(variable, value.format(home=home))

    # When: Loading the locations
    locations = runpy.run_path(str(module))

    # Then: Any other value leaves the default in use
    assert locations[folder] == home / (expected or default) / constants.PACKAGE_NAME
