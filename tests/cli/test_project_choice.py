"""Tests for choosing a project for each file as part of a run."""

import cappa
import pytest

from neatfile.cli import NO_PROJECT_MESSAGE
from neatfile.features import journal_path, read_journal
from neatfile.views.results import PERSON_SOURCE
from tests.cli.conftest import run_cli, without_whitespace

CHOOSE_HOME = ("p", *"home", "enter")
CHOOSE_WORK = ("p", *"work", "enter")


@pytest.fixture(autouse=True)
def projects(write_projects):
    """Configure the projects `home` and `work`."""
    write_projects()


@pytest.fixture
def files(create_file):
    """Return three files that match the Budget folder of each project, in the order of the list."""
    return [
        create_file(f"budget {name} 2024-02-01.txt", content=name)
        for name in ("apple", "banana", "cherry")
    ]


def run(command: str, *args: object) -> int | str | None:
    """Run neatfile and return its exit code."""
    return run_cli([command, *map(str, args)])


@pytest.mark.parametrize(
    ("command", "home_name", "work_name"),
    [
        ("process", "budget-apple.txt", "2024-02-01_budget_banana.txt"),
        ("sort", "budget apple 2024-02-01.txt", "budget banana 2024-02-01.txt"),
    ],
)
def test_one_run_files_into_two_projects(
    files, project_roots, press_on_screen, command, home_name, work_name
):
    """Verify each file goes to the project chosen for it, and one without a project stays."""
    press_on_screen(*CHOOSE_HOME, "down", *CHOOSE_WORK, "enter")

    code = run(command, *files)

    assert code == 0
    assert (project_roots["home"] / "Budget" / home_name).read_text() == "apple"
    assert (project_roots["work"] / "Budget" / work_name).read_text() == "banana"
    assert [file.exists() for file in files] == [False, False, True]
    assert len({entry.run_id for entry in read_journal(journal_path()).entries}) == 1


def test_undo_reverses_both_projects(files, press_on_screen):
    """Verify one undo puts back every file of the run, whatever project it went to."""
    press_on_screen(*CHOOSE_HOME, "down", *CHOOSE_WORK, "enter")
    run("process", *files)
    assert [file.exists() for file in files] == [False, False, True]

    assert run("undo", "--yes") == 0

    assert [file.read_text() for file in files] == ["apple", "banana", "cherry"]


def test_one_run_treats_each_file_its_own_way_and_undo_restores_them(
    files, create_file, project_roots, press_on_screen
):
    """Verify one run can file, clean, date, and set the options of files, and leave one alone."""
    untouched = create_file("damson 2024-02-01.txt", content="damson")
    unmatched = create_file("elder qqq.txt", content="elder")
    date_keys = ("d", *"2025-03-31", "enter")
    option_keys = ("o", "down", "right", "down", "down", "enter", *"budget", "enter", "escape")
    press_on_screen(
        *CHOOSE_HOME,
        *("down", "c", "down", *date_keys),
        *("down", "down", *CHOOSE_HOME, *option_keys),
        "enter",
    )

    assert run("process", *files, untouched, unmatched) == 0

    folder = files[0].parent
    assert (project_roots["home"] / "Budget/budget-apple.txt").read_text() == "apple"
    # The project separates words with a dash, and the name matches no folder
    assert (project_roots["home"] / "Budget/elder qqq.txt").read_text() == "elder"
    assert {path.name: path.read_text() for path in folder.glob("*.txt")} == {
        "budget banana.txt": "banana",
        "2025-03-31 budget cherry.txt": "cherry",
        untouched.name: "damson",
    }

    assert run("undo", "--yes") == 0
    assert [file.read_text() for file in files] == ["apple", "banana", "cherry"]
    assert unmatched.read_text() == "elder"


def test_overwrite_rule_follows_the_files_project(files, project_roots, press_on_screen):
    """Verify a replaced file is backed up only when the project of the new file says so."""
    (project_roots["home"] / "Budget/budget-apple.txt").write_text("old")
    (project_roots["work"] / "Budget/2024-02-01_budget_banana.txt").write_text("old")
    press_on_screen(*CHOOSE_HOME, "down", *CHOOSE_WORK, "enter")

    run("process", *files)

    contents = {
        name: sorted(path.read_text() for path in (root / "Budget").iterdir())
        for name, root in project_roots.items()
    }
    assert contents == {"home": ["apple"], "work": ["banana", "old"]}


@pytest.mark.parametrize("command", ["process", "sort"])
@pytest.mark.parametrize("args", [["--yes"], ["--dry-run"]])
def test_run_without_a_review_still_needs_a_project(files, press_on_screen, capsys, command, args):
    """Verify a run that asks nobody never leaves files behind without an error."""
    opened = press_on_screen()

    code = run(command, *files, *args)

    assert code == 1
    assert not opened
    assert NO_PROJECT_MESSAGE.format(command=command) in capsys.readouterr().err


@pytest.mark.parametrize(
    "terminal",
    [{"output_is_terminal": False}, {"can_read_keys": False}, {"columns": 59}, {"is_dumb": True}],
)
def test_terminal_without_a_screen_still_needs_a_project(
    files, press_on_screen, use_terminal, capsys, terminal
):
    """Verify a person who cannot get the screen is told to name a project."""
    opened = press_on_screen()
    use_terminal(**terminal)

    code = run("process", *files)

    assert code == 1
    assert not opened
    assert NO_PROJECT_MESSAGE.format(command="process") in capsys.readouterr().err


def test_project_option_starts_every_file_in_that_project(files, project_roots, press_on_screen):
    """Verify `--project` applies to every file, and one of them can still go somewhere else."""
    press_on_screen(*CHOOSE_HOME, "enter")

    assert run("sort", "--project", "work", *files) == 0

    counts = [len(list((project_roots[name] / "Budget").iterdir())) for name in ("home", "work")]
    assert counts == [1, 2]


def test_clean_files_one_file_into_a_project(files, project_roots, press_on_screen):
    """Verify `clean` can move a file that a person gave a project, and renames the others."""
    press_on_screen(*CHOOSE_HOME, "enter")

    assert run("clean", *files) == 0

    assert (project_roots["home"] / "Budget/budget-apple.txt").read_text() == "apple"
    assert files[1].with_name("budget banana.txt").read_text() == "banana"


def test_only_missing_paths_open_no_screen(press_on_screen, tmp_path):
    """Verify there is nothing to choose a project for when no path exists."""
    opened = press_on_screen()

    assert run("process", tmp_path / "missing.txt") == 1
    assert not opened


def test_only_unusable_projects_open_no_screen(
    files, press_on_screen, write_projects, render_project_section, tmp_path, capsys
):
    """Verify a person learns what is wrong instead of seeing a screen that can do nothing."""
    write_projects(render_project_section("old", path=tmp_path / "gone", settings={}), names=())
    opened = press_on_screen()

    assert run("process", *files) == 1

    assert not opened
    assert "projectoldwasnotfound" in without_whitespace(capsys.readouterr().err)


def test_date_format_can_come_from_the_project(files, project_roots, press_on_screen):
    """Verify `--date` works when only the chosen project says how to write dates."""
    press_on_screen(*CHOOSE_WORK, "enter")

    assert run("process", "--date", "2025-03-31", *files) == 0

    names = [path.name for path in (project_roots["work"] / "Budget").iterdir()]
    assert names == ["2025-03-31_budget_apple.txt"]


def test_unreadable_date_stops_before_the_screen(files, press_on_screen):
    """Verify a wrong `--date` is reported before anybody chooses projects."""
    opened = press_on_screen()

    assert run("process", "--date", "never", *files) not in {0, None}
    assert not opened


def test_failed_model_download_opens_no_screen(files, press_on_screen, mocker):
    """Verify a missing model stops the run before anybody chooses projects."""
    mocker.patch(
        "neatfile.utils.model_download.ensure_model",
        autospec=True,
        side_effect=cappa.Exit(code=1),
    )
    opened = press_on_screen()

    assert run("process", *files) == 1
    assert not opened


def test_misspelled_setting_of_a_chosen_project_is_reported(
    files, press_on_screen, write_projects, render_project_section, project_roots, capsys
):
    """Verify a person hears about a setting that does nothing, as with `--project`."""
    write_projects(
        render_project_section("zoo", path=project_roots["home"], settings={"separatr": "dash"})
    )
    press_on_screen("p", *"zoo", "enter", "enter")

    run("process", *files)

    assert capsys.readouterr().err.count("separatr") == 1


def test_detail_names_each_files_own_project(files, press_on_screen, capsys):
    """Verify `-v` says which project a setting comes from, file by file."""
    press_on_screen(*CHOOSE_HOME, "down", *CHOOSE_WORK, "enter")

    run("process", "-v", *files)

    shown = capsys.readouterr().out
    assert shown.count("from project home") == shown.count("from project work") == 1


@pytest.mark.parametrize("args", [(), ("--date-only", "-f", "%Y")], ids=["cleaned", "date-only"])
def test_detail_names_a_case_changed_for_one_file(files, press_on_screen, capsys, args):
    """Verify `-v` explains a name with the case that a person chose for that file alone."""
    clean = ("c",) if args else ()
    press_on_screen(*CHOOSE_HOME, *clean, "o", "right", "escape", "enter")

    run("process", "-v", *args, *files)

    assert f"upper, from {PERSON_SOURCE}" in capsys.readouterr().out
