"""Tests for the Project model."""

from pathlib import Path

import pytest

from neatfile.constants import NEATFILE_IGNORE_NAME, ProjectType
from neatfile.models.project import Project


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    """Return an empty project folder, separate from the files other fixtures write to `tmp_path`."""
    root = tmp_path / "scanned_project"
    root.mkdir()
    return root


def _make_project(
    root: Path, *, depth: int = 3, project_type: ProjectType = ProjectType.FOLDER
) -> Project:
    return Project(
        name="test", path=root, depth=depth, project_type=project_type, strip_stopwords=True
    )


def test_matchable_folders_skip_ignored_folders_but_keep_their_children(project_root: Path) -> None:
    """Verify `.neatfileignore` removes only its own folder from matching."""
    (project_root / "10-19 Finance" / "11 Taxes").mkdir(parents=True)
    (project_root / "10-19 Finance" / NEATFILE_IGNORE_NAME).touch()

    project = _make_project(project_root, project_type=ProjectType.JD)

    assert [folder.number for folder in project.matchable_folders] == ["11"]


@pytest.mark.parametrize("depth", [1, 3])
@pytest.mark.parametrize("mode", [0, 0o444], ids=["unlistable", "listable"])
def test_matchable_folders_skip_folders_that_cannot_be_entered(
    project_root: Path, capsys: pytest.CaptureFixture[str], depth: int, mode: int
) -> None:
    """Verify one locked folder never stops a run that files into the others, and is named."""
    locked = project_root / "Locked"
    (locked / "Inside").mkdir(parents=True)
    (project_root / "Budget").mkdir()
    locked.chmod(mode)

    try:
        folders = _make_project(project_root, depth=depth).matchable_folders
    finally:
        locked.chmod(0o700)

    assert [folder.name for folder in folders] == ["Budget"]
    assert "Locked" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("project_type", "directories", "expected"),
    [
        pytest.param(
            ProjectType.JD,
            [
                "10-19 Finance/11 Taxes/11.01 Returns",
                "10-19 Finance/11.02 Misplaced",
                "10-19 Finance/Receipts",
                "12 Loose category",
            ],
            ["10-19 Finance", "10-19 Finance/11 Taxes", "10-19 Finance/11 Taxes/11.01 Returns"],
            id="jd-expects-area-then-category-then-subcategory",
        ),
        pytest.param(
            ProjectType.FOLDER,
            [".git/objects", "finance/.cache", "finance/taxes"],
            ["finance", "finance/taxes"],
            id="folder-skips-hidden-folders",
        ),
    ],
)
def test_usable_folders_follow_project_type_rules(
    project_root: Path, project_type: ProjectType, directories: list[str], expected: list[str]
) -> None:
    """Verify which folders each project type indexes."""
    for directory in directories:
        (project_root / directory).mkdir(parents=True)
    (project_root / "10-19 notes.txt").touch()

    project = _make_project(project_root, project_type=project_type)

    assert [
        folder.path.relative_to(project_root).as_posix() for folder in project.usable_folders
    ] == expected


def test_usable_folders_skip_unreadable_folders(project_root: Path) -> None:
    """Verify a folder that cannot be listed hides only its own subfolders."""
    (project_root / "locked" / "secret").mkdir(parents=True)
    (project_root / "open").mkdir()
    (project_root / "locked").chmod(0o000)
    try:
        folders = _make_project(project_root).usable_folders
    finally:
        (project_root / "locked").chmod(0o755)

    assert [folder.path.name for folder in folders] == ["locked", "open"]


@pytest.mark.parametrize(
    ("depth", "expected"),
    [
        pytest.param(1, ["finance"], id="depth-1-keeps-root-subfolders"),
        pytest.param(2, ["finance", "finance/taxes"], id="depth-2-adds-their-subfolders"),
    ],
)
def test_usable_folders_stop_at_configured_depth(
    project_root: Path, depth: int, expected: list[str]
) -> None:
    """Verify `depth` counts folder levels below the project root."""
    (project_root / "finance" / "taxes" / "2024").mkdir(parents=True)

    project = _make_project(project_root, depth=depth)

    assert [
        folder.path.relative_to(project_root).as_posix() for folder in project.usable_folders
    ] == expected


def test_usable_folders_never_enter_folder_links(project_root: Path, tmp_path: Path) -> None:
    """Verify a link to a folder is indexed but not entered, so a link to a folder above lists nothing twice."""
    (project_root / "finance" / "taxes").mkdir(parents=True)
    (project_root / "finance" / "loop").symlink_to("..", target_is_directory=True)
    (tmp_path / "outside" / "inner").mkdir(parents=True)
    (project_root / "outside").symlink_to(tmp_path / "outside", target_is_directory=True)

    project = _make_project(project_root)

    assert [
        folder.path.relative_to(project_root).as_posix() for folder in project.usable_folders
    ] == ["finance", "finance/loop", "finance/taxes", "outside"]
