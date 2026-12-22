"""Tests for turning plans and decisions into destinations."""

import random
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from neatfile.features.cleaning import MAX_FILENAME_BYTES
from neatfile.features.resolving import numbered_name, resolve_files
from neatfile.models import DateSource, Decision, FilePlan, LeftReason, PlannedDate


def _plan(source: Path, *, name: str | None = None, date_text: str | None = None) -> FilePlan:
    """Build the plan of one file that wants `name`, or keeps its own name.

    Returns:
        FilePlan: The plan.
    """
    planned_date = (
        PlannedDate(text=date_text, value=date(2024, 2, 1), source=DateSource.NAME)
        if date_text
        else None
    )
    return FilePlan(
        source=source,
        name=name or source.name,
        separator="_",
        date=planned_date,
        date_text=date_text or "",
        removed_words=(),
        folders=(),
        tied_count=0,
        needs_folder=False,
    )


def _existing(*paths: Path) -> Callable[[Path], bool]:
    """Return a check that reports only `paths` as existing.

    Returns:
        Callable[[Path], bool]: The check.
    """
    present = set(paths)
    return lambda path: path in present


@pytest.mark.parametrize(
    ("name", "separator", "date_text", "expected"),
    [
        ("2026-12-20_report.txt", "_", "2026-12-20", "2026-12-20_report_2.txt"),
        ("tax_2024-02-01.pdf", "_", "2024-02-01", "tax_2_2024-02-01.pdf"),
        ("2024-02-01.txt", "_", "2024-02-01", "2024-02-01_copy_2.txt"),
        ("report.tar.gz", "-", "", "report-2.tar.gz"),
        (".env notes", " ", "", ".env notes 2"),
        ("report.txt", "", "", "report2.txt"),
        ("tax2024-02-01.txt", "", "2024-02-01", "tax_2_2024-02-01.txt"),
        ("edited name.txt", "_", "2024-02-01", "edited name_2.txt"),
        ("2024-02-01_r_2024-02-01.txt", "_", "2024-02-01", "2024-02-01_r_2_2024-02-01.txt"),
    ],
)
def test_numbered_name(name, separator, date_text, expected):
    """Verify the number goes before the extension and before a date at the end."""
    assert numbered_name(name, 2, separator=separator, date_text=date_text) == expected


def test_numbered_name_fits_the_length_limit():
    """Verify a name at the limit is shortened by its words, not its number, date, or extension."""
    ending = "_2024-02-01.txt"
    name = f"{'word' * 100}"[: MAX_FILENAME_BYTES - len(ending)] + ending
    assert len(name.encode()) == MAX_FILENAME_BYTES

    result = numbered_name(name, 12, separator="_", date_text="2024-02-01")

    assert len(result.encode()) <= MAX_FILENAME_BYTES
    assert result.endswith("_12_2024-02-01.txt")


def test_numbered_name_keeps_bytes_that_are_not_text():
    """Verify a name that is not valid UTF-8 can be numbered."""
    assert numbered_name("note\udce9.txt", 2, separator="_", date_text="") == "note\udce9_2.txt"


def test_later_files_get_numbers(tmp_path):
    """Verify three files that want one name get the plain name and then 2 and 3, in list order."""
    sources = [tmp_path / "x" / f"{n}.txt" for n in "123"]
    plans = [_plan(source, name="a.txt") for source in sources]
    decisions = [Decision(name="a.txt", folder=tmp_path / "out") for _ in sources]

    resolved = resolve_files(plans, decisions, exists=_existing())

    assert [file.destination.name for file in resolved] == ["a.txt", "a_2.txt", "a_3.txt"]
    assert [file.numbered_from for file in resolved] == [None, "a.txt", "a.txt"]


def test_clash_ignores_case(tmp_path):
    """Verify names that differ only in letter case clash."""
    plans = [_plan(tmp_path / "x" / "1.txt"), _plan(tmp_path / "x" / "2.txt")]
    decisions = [
        Decision(name="Report.txt", folder=tmp_path / "out"),
        Decision(name="report.txt", folder=tmp_path / "out"),
    ]

    resolved = resolve_files(plans, decisions, exists=_existing())

    assert resolved[1].destination.name == "report_2.txt"


def test_name_held_by_another_file_in_the_run_is_taken(tmp_path):
    """Verify a file's source is taken for every other file, even if that file moves away."""
    folder = tmp_path / "x"
    plans = [_plan(folder / "one.txt"), _plan(folder / "two.txt")]
    decisions = [
        Decision(name="two.txt", folder=folder),
        Decision(name="three.txt", folder=folder),
    ]

    resolved = resolve_files(plans, decisions, exists=_existing(folder / "two.txt"))

    assert resolved[0].destination == folder / "two_2.txt"
    assert resolved[1].destination == folder / "three.txt"


def test_left_and_unchanged_files_hold_their_names(tmp_path):
    """Verify a left file and an unchanged file are never numbered and keep their names taken."""
    folder = tmp_path / "x"
    plans = [_plan(folder / "a.txt"), _plan(folder / "b.txt"), _plan(folder / "c.txt")]
    decisions = [
        Decision(name="renamed.txt", folder=folder, left=LeftReason.SKIPPED),
        Decision(name="b.txt", folder=folder),
        Decision(name="a.txt", folder=folder),
    ]

    resolved = resolve_files(plans, decisions, exists=_existing())

    assert resolved[0].destination == folder / "a.txt"
    assert not resolved[0].included
    assert not resolved[0].changes
    assert resolved[1].destination == folder / "b.txt"
    assert resolved[1].numbered_from is None
    assert not resolved[1].changes
    assert resolved[2].destination == folder / "a_2.txt"
    assert resolved[2].numbered_from == "a.txt"


def test_unchanged_files_never_touch_the_disk(tmp_path):
    """Verify left and unchanged files cost no disk access."""
    folder = tmp_path / "x"
    plans = [_plan(folder / "a.txt"), _plan(folder / "b.txt")]
    decisions = [
        Decision(name="a.txt", folder=folder),
        Decision(name="z.txt", folder=folder, left=LeftReason.NO_FOLDER),
    ]

    def fail(path: Path) -> bool:
        msg = f"unexpected disk access for {path}"
        raise AssertionError(msg)

    resolved = resolve_files(plans, decisions, exists=fail)

    assert [file.changes for file in resolved] == [False, False]


def test_left_file_never_checks_its_planned_folder(tmp_path, monkeypatch):
    """Verify a left file costs no disk access when its planned folder is its own in another case."""
    plan = _plan(tmp_path / "Docs" / "a.txt")
    decision = Decision(name="a.txt", folder=tmp_path / "docs", left=LeftReason.FOLDERS_TIED)

    def fail(path: Path, other_path: Path) -> bool:
        msg = f"unexpected disk access for {path}"
        raise AssertionError(msg)

    monkeypatch.setattr(Path, "samefile", fail)

    (resolved,) = resolve_files([plan], [decision])

    assert resolved.destination == plan.source


def test_number_skips_an_existing_file(tmp_path):
    """Verify a number is skipped when a file outside the run already has that name."""
    out = tmp_path / "out"
    plans = [_plan(tmp_path / "x" / "1.txt"), _plan(tmp_path / "x" / "2.txt")]
    decisions = [Decision(name="a.txt", folder=out), Decision(name="a.txt", folder=out)]

    resolved = resolve_files(plans, decisions, exists=_existing(out / "a_2.txt"))

    assert resolved[1].destination == out / "a_3.txt"


def test_existing_file_outside_the_run_is_replaced(tmp_path):
    """Verify a plain name held by a file outside the run is flagged, not numbered."""
    out = tmp_path / "out"
    plans = [_plan(tmp_path / "x" / "1.txt")]
    decisions = [Decision(name="a.txt", folder=out)]

    (resolved,) = resolve_files(plans, decisions, exists=_existing(out / "a.txt"))

    assert resolved.destination == out / "a.txt"
    assert resolved.replaces_existing
    assert resolved.numbered_from is None


def test_unreadable_path_is_treated_as_free(tmp_path):
    """Verify a path that cannot be checked is not a clash."""
    plans = [_plan(tmp_path / "x" / "1.txt")]
    decisions = [Decision(name="a.txt", folder=tmp_path / "out")]

    def unreadable(path: Path) -> bool:
        raise PermissionError(path)

    (resolved,) = resolve_files(plans, decisions, exists=unreadable)

    assert resolved.destination.name == "a.txt"
    assert not resolved.replaces_existing


def test_case_only_rename_is_not_a_clash(tmp_path):
    """Verify renaming a file to its own name in another case is neither numbered nor a replacement."""
    source = tmp_path / "Foo.txt"
    source.touch()

    (resolved,) = resolve_files([_plan(source)], [Decision(name="foo.txt", folder=tmp_path)])

    assert resolved.destination == tmp_path / "foo.txt"
    assert resolved.numbered_from is None
    assert not resolved.replaces_existing
    assert resolved.changes
    assert resolved.renames
    assert not resolved.moves


def test_skipped_file_claims_no_new_name(tmp_path):
    """Verify a skipped file does not hold the name it was planned to have."""
    out = tmp_path / "out"
    plans = [_plan(tmp_path / "x" / "1.txt"), _plan(tmp_path / "x" / "2.txt")]
    decisions = [
        Decision(name="a.txt", folder=out, left=LeftReason.SKIPPED),
        Decision(name="a.txt", folder=out),
    ]

    resolved = resolve_files(plans, decisions, exists=_existing())

    assert resolved[1].destination == out / "a.txt"
    assert resolved[1].moves
    assert resolved[1].renames


def test_number_goes_at_the_end_when_the_edited_name_lost_its_date(tmp_path):
    """Verify a name the user edited without the date still gets a number."""
    out = tmp_path / "out"
    plans = [
        _plan(tmp_path / "x" / "1.txt", date_text="2024-02-01"),
        _plan(tmp_path / "x" / "2.txt", date_text="2024-02-01"),
    ]
    decisions = [Decision(name="my notes.txt", folder=out)] * 2

    resolved = resolve_files(plans, decisions, exists=_existing())

    assert resolved[1].destination.name == "my notes_2.txt"


def test_dated_clash_puts_the_number_before_the_date(tmp_path):
    """Verify the planned date text reaches the numbering, so the date stays last."""
    out = tmp_path / "out"
    plans = [
        _plan(tmp_path / "x" / "1.pdf", date_text="2024-02-01"),
        _plan(tmp_path / "x" / "2.pdf", date_text="2024-02-01"),
    ]
    decisions = [Decision(name="tax_2024-02-01.pdf", folder=out)] * 2

    resolved = resolve_files(plans, decisions, exists=_existing())

    assert resolved[1].destination.name == "tax_2_2024-02-01.pdf"


def test_names_differing_only_by_normalization_form_clash(tmp_path):
    """Verify a composed and a decomposed spelling of one name count as the same name."""
    out = tmp_path / "out"
    plans = [_plan(tmp_path / "x" / "1.txt"), _plan(tmp_path / "x" / "2.txt")]
    decisions = [
        Decision(name="r\u00e9sum\u00e9.txt", folder=out),
        Decision(name="re\u0301sume\u0301.txt", folder=out),
    ]

    resolved = resolve_files(plans, decisions, exists=_existing())

    assert resolved[1].destination.name == "re\u0301sume\u0301_2.txt"


def test_sources_differing_only_by_case_hold_each_other_taken(tmp_path):
    """Verify two run files whose sources differ only by case each hold the other's name."""
    folder = tmp_path / "x"
    plans = [_plan(folder / "Foo.txt"), _plan(folder / "foo.txt")]
    decisions = [Decision(name="foo.txt", folder=folder), Decision(name="bar.txt", folder=folder)]

    resolved = resolve_files(plans, decisions, exists=_existing())

    assert resolved[0].destination == folder / "foo_2.txt"
    assert resolved[1].destination == folder / "bar.txt"


def test_many_files_wanting_one_name_check_the_disk_once_each(tmp_path):
    """Verify the number of disk checks grows with the file count, not its square."""
    out = tmp_path / "out"
    count = 300
    plans = [_plan(tmp_path / "x" / f"{n}.txt") for n in range(count)]
    decisions = [Decision(name="a.txt", folder=out)] * count
    calls: list[Path] = []

    def counting_exists(path: Path) -> bool:
        calls.append(path)
        return False

    resolved = resolve_files(plans, decisions, exists=counting_exists)

    assert len({file.destination for file in resolved}) == count
    assert len(calls) <= 2 * count


def test_file_already_holding_a_skipped_number_keeps_it(tmp_path):
    """Verify a file named `a_2.txt` that wants the taken `a.txt` stays put, without a number change."""
    out = tmp_path / "out"
    plans = [
        _plan(tmp_path / "x" / "1.txt"),
        _plan(tmp_path / "x" / "2.txt"),
        _plan(out / "a_2.txt"),
    ]
    decisions = [Decision(name="a.txt", folder=out)] * 3

    resolved = resolve_files(plans, decisions, exists=_existing(out / "a_2.txt"))

    assert resolved[1].destination == out / "a_3.txt"
    assert resolved[2].destination == out / "a_2.txt"
    assert resolved[2].numbered_from is None
    assert not resolved[2].changes


def test_decomposed_name_renamed_to_composed_does_not_replace_itself(tmp_path):
    """Verify a file renamed between two spellings of one name is not reported as replacing itself."""
    source = tmp_path / "re\u0301sume\u0301.txt"
    source.touch()

    (resolved,) = resolve_files(
        [_plan(source)], [Decision(name="r\u00e9sum\u00e9.txt", folder=tmp_path)]
    )

    assert resolved.numbered_from is None
    assert not resolved.replaces_existing


def test_folder_spelled_in_another_case_does_not_replace_itself(tmp_path):
    """Verify a file moved to its own folder spelled in another case is not reported as replacing itself."""
    folder = tmp_path / "Docs"
    folder.mkdir()
    source = folder / "a.txt"
    source.touch()

    (resolved,) = resolve_files([_plan(source)], [Decision(name="a.txt", folder=tmp_path / "docs")])

    assert resolved.numbered_from is None
    assert not resolved.replaces_existing


def test_file_holding_a_skipped_number_matches_it_by_comparison_key(tmp_path):
    """Verify `A_2.txt` that wants `a.txt` uses number 2 after number 2 was skipped."""
    out = tmp_path / "out"
    plans = [
        _plan(tmp_path / "x" / "1.txt"),
        _plan(tmp_path / "x" / "2.txt"),
        _plan(out / "A_2.txt"),
    ]
    decisions = [Decision(name="a.txt", folder=out)] * 3

    resolved = resolve_files(plans, decisions, exists=_existing(out / "A_2.txt"))

    assert resolved[2].destination.name.casefold() == "a_2.txt"


def test_digit_ending_name_without_separator_keeps_its_own_path(tmp_path):
    """Verify `img12.txt` that wants the taken `img1.txt` keeps its path when the separator is empty."""
    out = tmp_path / "out"
    plans = [
        replace(_plan(tmp_path / "x" / "1.txt"), separator=""),
        replace(_plan(tmp_path / "x" / "2.txt"), separator=""),
        replace(_plan(out / "img12.txt"), separator=""),
    ]
    decisions = [Decision(name="img1.txt", folder=out)] * 3

    resolved = resolve_files(plans, decisions, exists=_existing(out / "img12.txt"))

    assert resolved[2].destination == out / "img12.txt"
    assert not resolved[2].changes


def test_folder_in_another_case_on_the_same_disk_folder_is_unchanged(tmp_path, case_blind_folder):
    """Verify a file planned into its own folder spelled in another case is unchanged."""
    source = case_blind_folder / "a.txt"
    source.touch()

    (resolved,) = resolve_files([_plan(source)], [Decision(name="a.txt", folder=tmp_path / "docs")])

    assert resolved.destination == source
    assert not resolved.changes


def test_folder_in_another_case_does_not_make_a_file_clash_with_itself(tmp_path, case_blind_folder):
    """Verify two files in one folder, both wanting the name in the folder's other spelling, keep their paths."""
    folder = case_blind_folder
    plans = [_plan(folder / "a.txt"), _plan(folder / "a_2.txt")]
    for plan in plans:
        plan.source.touch()
    decisions = [Decision(name="a.txt", folder=tmp_path / "docs")] * 2

    resolved = resolve_files(plans, decisions)

    assert [file.destination for file in resolved] == [folder / "a.txt", folder / "a_2.txt"]
    assert not any(file.changes for file in resolved)


def test_rename_into_the_same_folder_in_another_case_is_not_a_move(tmp_path, case_blind_folder):
    """Verify a rename whose folder is spelled in another case stays in the folder."""
    folder = case_blind_folder
    source = folder / "old.txt"
    source.touch()

    (resolved,) = resolve_files(
        [_plan(source, name="new.txt")], [Decision(name="new.txt", folder=tmp_path / "docs")]
    )

    assert resolved.destination == folder / "new.txt"
    assert resolved.renames
    assert not resolved.moves


@pytest.mark.parametrize("seed", range(20))
def test_previous_result_changes_only_the_speed(tmp_path, seed):
    """Verify a run changed step by step resolves the same as one resolved from the start."""
    # Given: Files that compete for few names, some already on disk or holding a numbered name
    chooser = random.Random(seed)
    names = ["a.txt", "A.txt", "a_2.txt", "a_3.txt", "b.txt"]
    folders = [tmp_path / "x", tmp_path / "y"]
    sources = [folder / name for folder in folders for name in ["a_2.txt", "b.txt", "c.txt"]]
    plans = [_plan(source, name=chooser.choice(names)) for source in sources]
    decisions = [Decision(name=plan.name, folder=plan.source.parent) for plan in plans]
    exists = _existing(*sources, folders[0] / "a.txt", folders[1] / "a_3.txt")
    resolved = resolve_files(plans, decisions, exists=exists)

    for _ in range(30):
        # When: One decision changes
        decisions[chooser.randrange(len(plans))] = Decision(
            name=chooser.choice(names),
            folder=chooser.choice(folders),
            left=chooser.choice([None, None, LeftReason.SKIPPED]),
        )
        resolved = resolve_files(plans, decisions, exists=exists, previous=resolved)

        # Then: Every file goes where it would go without the earlier result
        assert resolved == resolve_files(plans, decisions, exists=exists)
