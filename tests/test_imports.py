"""Tests for import-time cost of the CLI."""

import os
import subprocess
import sys
from collections.abc import Callable

import pytest

from neatfile.utils.model_download import ensure_model


def test_cli_import_does_not_load_numpy() -> None:
    """Verify importing the CLI leaves numpy unloaded so startup stays fast."""
    result = subprocess.run(
        [sys.executable, "-c", "import sys, neatfile.cli; print('numpy' in sys.modules)"],
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout == "False\n"


@pytest.mark.parametrize("module", ["neatfile.cli", "neatfile.review"])
def test_import_leaves_prompt_toolkit_unloaded(module: str) -> None:
    """Verify only opening the screen loads prompt_toolkit, so every other command starts fast."""
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", f"import sys, {module}; print('prompt_toolkit' in sys.modules)"],
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout == "False\n"


SLOW_MODULES = ("prompt_toolkit", "numpy", "huggingface_hub")


@pytest.fixture
def slow_modules_after(tmp_path) -> Callable[..., set[str]]:
    """Return a function that runs neatfile in a new process and names the slow modules it loaded.

    The process knows a project named "animals", with one folder named "Dogs".
    """
    project = tmp_path / "animals"
    (project / "Dogs").mkdir(parents=True)
    config = tmp_path / "config" / "neatfile" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text(f'[projects.animals]\npath = "{project}"\ntype = "folder"\n')

    def _slow_modules_after(
        *argv: str, setup: str = "", modules: tuple[str, ...] = SLOW_MODULES
    ) -> set[str]:
        code = (
            f"import contextlib, sys, neatfile.cli\n{setup}\n"
            f"with contextlib.suppress(SystemExit): neatfile.cli.run({list(argv)})\n"
            f"print('LOADED', *(name for name in {modules} if name in sys.modules))"
        )
        environment = {
            **os.environ,
            "XDG_STATE_HOME": str(tmp_path / "state"),
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
        }
        result = subprocess.run(  # noqa: S603
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            check=True,
            env=environment,
        )
        label, *loaded = result.stdout.splitlines()[-1].split()
        assert label == "LOADED"
        return set(loaded)

    return _slow_modules_after


@pytest.mark.parametrize(
    "argv",
    [
        ["history"],
        ["config"],
        ["tree", "-p", "animals"],
        ["--help"],
        ["sort", "--help"],
        ["sort"],
        ["no-such-command"],
        ["clean", "no such file.txt"],
    ],
)
def test_command_without_files_loads_no_slow_module(slow_modules_after, argv) -> None:
    """Verify listing, help, and errors load neither the review screen nor the model."""
    assert not slow_modules_after(*argv)


@pytest.mark.parametrize("argv", [["config"], ["tree", "-p", "animals"], ["--help"]])
def test_command_that_changes_no_files_loads_no_file_code(slow_modules_after, argv) -> None:
    """Verify settings, the tree, and help load neither date reading nor the undo journal."""
    file_modules = ("datefind", "neatfile.features.journal", "neatfile.features.undoing")

    assert not slow_modules_after(*argv, modules=file_modules)


# Renaming a user's file fails the way it does between two disks, so the file is copied instead
COPY_INSTEAD_OF_RENAME = """
import errno, pathlib
rename = pathlib.Path.replace
def replace(self, target):
    if self.suffix in {".txt", ".bak"}: raise OSError(errno.EXDEV, "Cross-device link")
    return rename(self, target)
pathlib.Path.replace = replace
"""


@pytest.mark.parametrize("setup", ["", COPY_INSTEAD_OF_RENAME], ids=["rename", "copy"])
def test_run_without_a_screen_loads_no_slow_module(create_file, slow_modules_after, setup) -> None:
    """Verify changing files, with a backup of a replaced one, and undoing it stay fast."""
    file = create_file("foo bar.txt", content="new")
    replaced = create_file("foo-bar.txt", content="old")
    clean = ["clean", str(file), "--sep", "dash", "--date-format", ""]

    assert not slow_modules_after(*clean, "--dry-run")
    assert not slow_modules_after(*clean, "--yes", setup=setup)
    assert replaced.read_text() == "new"
    assert len(list(file.parent.glob("foo-bar.txt.*.bak"))) == 1

    assert not slow_modules_after("undo", "--yes", setup=setup)
    assert (file.read_text(), replaced.read_text()) == ("new", "old")


def test_sort_loads_the_model_without_the_screen(create_file, slow_modules_after, tmp_path) -> None:
    """Verify a run that compares words loads neither the screen nor the download library."""
    # A missing model is downloaded first, which does load the library
    ensure_model()
    file = create_file("lazy dog.txt")

    assert slow_modules_after("sort", str(file), "-p", "animals", "--yes") == {"numpy"}
    assert (tmp_path / "animals" / "Dogs" / file.name).exists()
