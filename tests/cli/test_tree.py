"""Tests for the `tree` subcommand."""

import re
from io import StringIO
from pathlib import Path

import cappa
import pytest
from cappa.base import invoke
from rich.cells import cell_len
from rich.console import Console

from neatfile import constants
from neatfile.cli import (
    TREE_NO_PROJECT_MESSAGE,
    NeatFile,
    configure_output,
)
from neatfile.config import PROJECT_NOT_FOUND_MESSAGE
from neatfile.constants import NEATFILE_IGNORE_NAME, NEATFILE_NAME, ProjectType
from neatfile.models import Project
from neatfile.projects import PROJECT_FOLDER_NOT_FOUND_MESSAGE
from neatfile.views.project_tree import IGNORED_LABEL, describe_folder_count, print_project_tree

ESCAPE_SEQUENCE = re.compile(r"\x1b\][^\x1b]*\x1b\\|\x1b\[[0-9;]*m")
LINK_TARGET = re.compile(r"\x1b\]8;[^;]*;([^\x1b]+)\x1b\\")
LINK = re.compile(r"\x1b\]8;id=([^;]*);([^\x1b]+)\x1b\\")
GUIDE_CHARACTERS = "│├└─ \n"


@pytest.fixture
def sample_project(tmp_path: Path) -> Project:
    """Build a project with an ignored folder, a folder with extra words, and one with a long list."""
    root = tmp_path / "sample"
    for name in ("Admin/HR", "Admin/Legal", "Finance", "Marketing/Campaigns", "Marketing/Mockups"):
        (root / name).mkdir(parents=True)
    (root / "Marketing" / NEATFILE_IGNORE_NAME).touch()
    (root / "Admin" / "HR" / NEATFILE_NAME).write_text("handbook\n")
    (root / "Admin" / "Legal" / NEATFILE_NAME).write_text("contract\nagreement\nnda\n")
    return Project(
        name="sample", path=root, depth=3, project_type=ProjectType.FOLDER, strip_stopwords=True
    )


def _draw(project: Project, *, width: int = 100, is_terminal: bool = False) -> str:
    """Return what the tree prints to a console of the given width."""
    output = StringIO()
    console = Console(
        file=output,
        width=width,
        force_terminal=is_terminal,
        color_system="standard" if is_terminal else None,
    )
    print_project_tree(project, console=console)
    return output.getvalue()


def _split_root(output: str) -> tuple[str, str]:
    """Split a drawn tree into the root's lines, joined, and the lines of the folders."""
    lines = output.splitlines()
    first_folder = next(i for i, line in enumerate(lines) if line.startswith(("├", "└")))
    return "".join(lines[:first_folder]), "\n".join(lines[first_folder:])


def _line(output: str, name: str) -> str:
    """Return the line that holds a folder's name."""
    return next(line for line in output.splitlines() if re.search(rf"[─ ]{name}(?:\s|$)", line))


def test_jd_tree(debug, capsys):
    """Verify tree command displays correct JD project structure."""
    # Given: Arguments for tree command with JD project
    args = ["tree", "--project", "mock_jd_project"]

    # When: Invoking tree command
    invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: Output matches expected JD structure
    output = capsys.readouterr().out

    assert (
        """\
├── 10-19 foo
│   ├── 11 bar
│   │   ├── 11.01 foo
│   │   ├── 11.02 bar
│   │   └── 11.03 koala
│   └── 12 baz
│       ├── 12.01 foo
│       ├── 12.02 bar
│       ├── 12.03 koala
│       ├── 12.04 baz
│       └── 12.05 waldo
├── 20-29_bar
│   ├── 20_foo
│   │   ├── 20.01_foo_bar_baz
│   │   ├── 20.02_bar
│   │   ├── 20.03_waldo
│   │   └── 20.04 fox
│   ├── 21_bar
│   └── 22 cat
├── 30-39_baz
└── 40-49 dog"""
        in output
    )
    # Verify non-JD folders are excluded
    assert "some_dir" not in output
    assert (
        """\
└── foo
    └── bar
        ├── bar
        ├── baz
        ├── foo
        └── qux"""
        not in output
    )


def test_folder_tree(debug, capsys):
    """Verify tree command displays correct folder project structure."""
    # Given: Arguments for tree command with folder project
    args = ["tree", "-vv", "--project", "mock_folder_project"]

    # When: Invoking tree command
    invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: Output matches expected folder structure
    output = capsys.readouterr().out

    assert (
        """\
├── 10-19 foo
│   ├── 11 bar
│   │   ├── 11.01 foo
│   │   ├── 11.02 bar
│   │   └── 11.03 koala
│   └── 12 baz
│       ├── 12.01 foo
│       ├── 12.02 bar
│       ├── 12.03 koala
│       ├── 12.04 baz
│       └── 12.05 waldo
├── 20-29_bar
│   ├── 20_foo
│   │   ├── 20.01_foo_bar_baz
│   │   ├── 20.02_bar
│   │   ├── 20.03_waldo
│   │   └── 20.04 fox
│   │       └── some_dir
│   ├── 21_bar
│   └── 22 cat
├── 30-39_baz
├── 40-49 dog
└── foo
    └── bar
        ├── bar
        ├── baz
        ├── foo
        └── qux"""
        in output
    )


def test_tree_no_project(debug, capsys):
    """Verify tree command fails when no project specified."""
    # Given: Tree command with no project argument
    args = ["tree"]

    # When: Invoking tree command
    with pytest.raises(cappa.Exit) as e:
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: Command fails with appropriate error message
    _, stderr = capsys.readouterr()

    assert e.value.code == 1
    assert TREE_NO_PROJECT_MESSAGE in stderr


def test_tree_name_not_found(debug, capsys):
    """Verify tree command fails when project name not found."""
    # Given: Tree command with non-existent project name
    args = ["tree", "--project", "non_existent_project"]

    # When: Invoking tree command
    with pytest.raises(cappa.Exit) as e:
        invoke(obj=NeatFile, argv=args, deps=[configure_output])

    # Then: Command fails with appropriate error message
    _, stderr = capsys.readouterr()
    # debug(output)

    assert e.value.code == 1
    assert PROJECT_NOT_FOUND_MESSAGE.format(project_name="non_existent_project") in stderr


def test_tree_missing_project_folder(tmp_path, render_project_section, capsys):
    """Verify a project whose folder does not exist stops the run with an error naming the path."""
    missing = tmp_path / "missing_project"
    with constants.DEV_CONFIG_PATH.open("a") as config_file:
        config_file.write(render_project_section("missing", path=missing, settings={}))

    with pytest.raises(cappa.Exit) as e:
        invoke(obj=NeatFile, argv=["tree", "--project", "missing"], deps=[configure_output])

    _, stderr = capsys.readouterr()
    assert e.value.code == 1
    # capsys strips the temporary directory from captured output
    assert PROJECT_FOLDER_NOT_FOUND_MESSAGE.format(name="missing", path=missing.name) in stderr


def test_tree_links_every_folder(sample_project: Project) -> None:
    """Verify each folder in the tree, an ignored one too, links to its path, and nothing else does."""
    output = _draw(sample_project, is_terminal=True)

    targets = set(LINK_TARGET.findall(output))
    expected = {folder.path.as_uri() for folder in sample_project.usable_folders}
    assert expected | {sample_project.path.as_uri()} == targets
    assert (sample_project.path / "Marketing").as_uri() in targets


def test_tree_prints_plain_text_when_output_is_not_a_terminal(sample_project: Project) -> None:
    """Verify a log has no escape sequences."""
    assert "\x1b" not in _draw(sample_project, is_terminal=False)


def test_tree_counts_only_folders_files_can_go_to(sample_project: Project) -> None:
    """Verify the count leaves out an ignored folder and includes the folders below it."""
    # Given: 7 folders on disk, one of them ignored
    assert len(sample_project.usable_folders) == 7
    expected_count = 6

    output = _draw(sample_project)

    assert describe_folder_count(expected_count) in _split_root(output)[0]
    assert len(sample_project.matchable_folders) == expected_count


def test_tree_marks_an_ignored_folder_and_not_its_children(sample_project: Project) -> None:
    """Verify only the folder with the marker is called ignored."""
    output = _draw(sample_project)

    assert IGNORED_LABEL in _line(output, "Marketing")
    assert IGNORED_LABEL not in _line(output, "Campaigns")
    assert IGNORED_LABEL not in _line(output, "Mockups")
    assert _split_root(output)[1].count(IGNORED_LABEL) == 1


def test_tree_shows_extra_words_in_file_order(sample_project: Project) -> None:
    """Verify the words of a `.neatfile` file print beside their folder, in file order."""
    output = _draw(sample_project)

    assert "handbook" in _line(output, "HR")
    legal = _line(output, "Legal")
    assert legal.index("contract") < legal.index("agreement") < legal.index("nda")
    assert "handbook" not in legal


def test_tree_wraps_a_long_word_list_under_its_first_word(sample_project: Project) -> None:
    """Verify a long list continues on the lines below, under the first word, with every word kept."""
    words = [f"term{number:02d}" for number in range(30)]
    (sample_project.path / "Finance" / NEATFILE_NAME).write_text("\n".join(words))

    output = ESCAPE_SEQUENCE.sub("", _draw(sample_project, width=60, is_terminal=True))

    lines = [line for line in output.splitlines() if re.search(r"term\d\d", line)]
    assert len(lines) > 1
    assert all(word in output for word in words)
    assert max(len(line) for line in lines) <= 60
    first_start = lines[0].index("term00")
    assert all(line.index("term") == first_start for line in lines)


def test_tree_prints_nothing_cut_when_output_is_not_a_terminal(sample_project: Project) -> None:
    """Verify a log uses at least 80 columns and keeps a long word list whole."""
    words = [f"term{number:02d}" for number in range(30)]
    (sample_project.path / "Finance" / NEATFILE_NAME).write_text("\n".join(words))

    output = _draw(sample_project, width=40)

    assert all(word in output for word in words)
    word_lines = [line for line in output.splitlines() if re.search(r"term\d\d", line)]
    assert max(len(line) for line in word_lines) <= 80
    assert max(len(line) for line in word_lines) > 40


def test_tree_shows_home_folder_as_a_tilde(
    sample_project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify the project path prints under `~` when it is in the home folder."""
    monkeypatch.setattr(Path, "home", lambda: sample_project.path.parent)

    first_line = _split_root(_draw(sample_project))[0]

    assert "~/sample" in first_line
    assert str(sample_project.path.parent) not in first_line


def test_tree_makes_names_safe_to_print(tmp_path: Path) -> None:
    """Verify an escape sequence in a folder name does not reach the terminal."""
    root = tmp_path / "unsafe"
    (root / "bad\x1b[31mname").mkdir(parents=True)
    project = Project(
        name="unsafe", path=root, depth=1, project_type=ProjectType.FOLDER, strip_stopwords=True
    )

    assert "\x1b" not in _draw(project)


def test_tree_prints_bracketed_folder_names_literally(tmp_path: Path) -> None:
    """Verify folder names that look like markup appear unchanged in the tree."""
    root = tmp_path / "bracketed"
    (root / "[old] invoices").mkdir(parents=True)
    project = Project(
        name="bracketed", path=root, depth=1, project_type=ProjectType.FOLDER, strip_stopwords=True
    )

    assert "[old] invoices" in _draw(project)


def test_tree_stops_at_symlink_loops(tmp_path: Path) -> None:
    """Verify a symbolic link back up the tree does not recurse forever."""
    root = tmp_path / "looped"
    (root / "a").mkdir(parents=True)
    (root / "a" / "loop").symlink_to(root)
    project = Project(
        name="looped", path=root, depth=2, project_type=ProjectType.FOLDER, strip_stopwords=True
    )

    assert "loop" in _draw(project)


def test_tree_never_prints_a_line_wider_than_the_terminal(tmp_path: Path) -> None:
    """Verify long names, wide characters, and an unbreakable word fold under their tree guide."""
    root = tmp_path / "wide"
    long_name = "".join(f"n{number:02d}" for number in range(19))[:59]
    wide_name = "日本語" * 12
    (root / "outer" / long_name).mkdir(parents=True)
    (root / wide_name).mkdir()
    long_word = "".join(f"{number:02d}" for number in range(50))
    (root / "outer" / NEATFILE_NAME).write_text(f"{long_word}\nshort\n")
    project = Project(
        name="wide", path=root, depth=2, project_type=ProjectType.FOLDER, strip_stopwords=True
    )

    output = ESCAPE_SEQUENCE.sub("", _draw(project, width=60, is_terminal=True))

    assert max(cell_len(line) for line in output.splitlines()) <= 60
    joined = "".join(character for character in output if character not in GUIDE_CHARACTERS)
    assert long_name in joined
    assert wide_name in joined
    assert long_word in joined


def test_tree_keeps_a_folded_folder_name_as_one_link(tmp_path: Path) -> None:
    """Verify a name on two lines is still one link to its folder."""
    root = tmp_path / "linked"
    (root / ("x" * 100)).mkdir(parents=True)
    project = Project(
        name="linked", path=root, depth=1, project_type=ProjectType.FOLDER, strip_stopwords=True
    )

    links = set(LINK.findall(_draw(project, width=60, is_terminal=True)))

    assert {uri for _, uri in links} == {root.as_uri(), (root / ("x" * 100)).as_uri()}
    assert len(links) == 2


def test_tree_does_not_list_words_that_never_match_an_ignored_folder(
    sample_project: Project,
) -> None:
    """Verify the words of an ignored folder are not shown, and those of its subfolders are."""
    (sample_project.path / "Marketing" / NEATFILE_NAME).write_text("brand\n")
    (sample_project.path / "Marketing" / "Campaigns" / NEATFILE_NAME).write_text("launch\n")

    output = _draw(sample_project)

    assert "brand" not in output
    assert "launch" in _line(output, "Campaigns")


def _printed_folder_names(output: str) -> list[str]:
    """Return the folder names a tree shows, without the root line."""
    folder_lines = _split_root(output)[1].splitlines()
    names = (re.sub(r"^[│├└─ ]+", "", line) for line in folder_lines)
    return [re.split(r"  (?:ignored|also matches)", name)[0] for name in names]


@pytest.mark.parametrize(
    ("project_type", "depth"),
    [
        pytest.param(ProjectType.JD, 3, id="johnny-decimal"),
        pytest.param(ProjectType.FOLDER, 1, id="depth-1"),
        pytest.param(ProjectType.FOLDER, 2, id="depth-2"),
        pytest.param(ProjectType.FOLDER, 4, id="depth-4"),
    ],
)
def test_tree_shows_the_folders_that_sorting_uses(
    mock_project: tuple[Path, Path], project_type: ProjectType, depth: int
) -> None:
    """Verify the tree and its count agree with the folders sorting indexes, dot folders included."""
    _, root = mock_project
    project = Project(
        name="mock", path=root, depth=depth, project_type=project_type, strip_stopwords=True
    )

    output = _draw(project)

    assert sorted(_printed_folder_names(output)) == sorted(
        folder.path.name for folder in project.usable_folders
    )
    assert describe_folder_count(len(project.matchable_folders)) in _split_root(output)[0]
    assert not any(name.startswith(".") for name in _printed_folder_names(output))
