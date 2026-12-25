"""Tests for filename cleaning helpers."""

import os
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime

import pytest
from datefind import FoundDate

from neatfile.config import Config
from neatfile.constants import DateFirst, InsertLocation, Separator, TransformCase
from neatfile.features.cleaning import (
    MAX_FILENAME_BYTES,
    NAME_TOO_LONG_MESSAGE,
    clean_name,
    name_date_readings,
    parse_date_option,
    portable_name,
    written_date,
)
from neatfile.models import DateSource, FileDate, NameWords
from neatfile.utils.strings import split_extension, truncate_to_bytes


def _planned_name(
    name: str,
    *,
    config: Config,
    override_date: FoundDate | None = None,
    date_only: bool = False,
    fallback_date: Callable[[], FileDate] | None = None,
) -> str:
    """Return the cleaned filename for `name`, split into stem and suffix the way neatfile does."""
    stem, suffix = split_extension(name)
    cleaned = clean_name(
        stem=stem,
        suffix=suffix,
        config=config,
        override_date=override_date,
        date_only=date_only,
        fallback_date=fallback_date,
    )
    return f"{cleaned.stem}{cleaned.suffix}"


@pytest.fixture
def dated_config(default_config: Config) -> Config:
    """Return settings that add dates in ISO format and title-case the words."""
    return replace(default_config, date_format="%Y-%m-%d", transform_case=TransformCase.TITLE)


@pytest.mark.parametrize(
    ("name", "date", "date_only", "settings", "expected"),
    [
        pytest.param(
            "2024-01-01.txt", None, False, {}, "2024-01-01.txt", id="date-only-name-before"
        ),
        pytest.param(
            "2024-01-01.txt",
            None,
            False,
            {"insert_location": InsertLocation.AFTER},
            "2024-01-01.txt",
            id="date-only-name-after",
        ),
        pytest.param(
            "___.txt",
            None,
            False,
            {"date_format": ""},
            "___.txt",
            id="keep-name-when-cleaning-empties-it",
        ),
        pytest.param(
            "report 2020-05-01.txt",
            "2023-03-03",
            False,
            {},
            "2023-03-03 Report.txt",
            id="date-option-replaces-filename-date",
        ),
        pytest.param(
            "John's report 2024-01-01.txt",
            None,
            False,
            {},
            "2024-01-01 Johns Report.txt",
            id="possessive-stays-one-word",
        ),
        pytest.param(
            "report 2020-05-01.txt",
            "no date here",
            False,
            {},
            "2020-05-01 Report.txt",
            id="date-option-without-date-uses-filename-date",
        ),
        pytest.param(
            "my iphone case.txt",
            None,
            False,
            {
                "date_format": "",
                "transform_case": TransformCase.CAMELCASE,
                "match_case_list": ("iPhone",),
            },
            "iPhoneCase.txt",
            id="camelcase-keeps-matched-case",
        ),
        pytest.param(
            "big-file-report 2024-01-01.txt",
            None,
            False,
            {"transform_case": TransformCase.CAMELCASE, "separator": Separator.IGNORE},
            "2024-01-01-bigFileReport.txt",
            id="camelcase-date-uses-original-separator",
        ),
        pytest.param(
            "2024-01-01 notes.txt",
            None,
            True,
            {},
            "2024-01-01 notes.txt",
            id="date-only-mode-leading-date",
        ),
        pytest.param(
            "foo_2024-01-01_bar.txt",
            None,
            True,
            {"separator": Separator.IGNORE},
            "2024-01-01_foo_bar.txt",
            id="date-only-mode-middle-date",
        ),
        pytest.param(
            ".bashrc",
            "2024-01-01",
            False,
            {"separator": Separator.IGNORE},
            ".2024-01-01_Bashrc",
            id="dotfile-leading-dot-is-not-a-separator",
        ),
        pytest.param(
            ".notes_2024-01-01",
            None,
            True,
            {"separator": Separator.IGNORE},
            ".2024-01-01_notes",
            id="date-only-mode-dotfile",
        ),
        pytest.param(
            "040325 foo bar.txt",
            None,
            False,
            {"separator": Separator.SPACE},
            "040325 Foo Bar.txt",
            id="short-digit-run-not-a-date-by-default",
        ),
        pytest.param(
            "march 2025 statement.txt",
            None,
            False,
            {"separator": Separator.SPACE},
            "2025-03 Statement.txt",
            id="month-precision-short-form",
        ),
        pytest.param(
            "Q3 2024 report.txt",
            None,
            False,
            {"separator": Separator.SPACE},
            "2024-Q3 Report.txt",
            id="quarter-precision-short-form",
        ),
        pytest.param(
            "report.txt",
            "march 2025",
            False,
            {"separator": Separator.SPACE},
            "2025-03 Report.txt",
            id="date-option-month-precision-short-form",
        ),
    ],
)
def test_clean_name(
    dated_config: Config,
    name: str,
    date: str | None,
    date_only: bool,
    settings: dict[str, object],
    expected: str,
) -> None:
    """Verify the planned name for edge-case filenames and date sources."""
    config = replace(dated_config, **settings)

    assert (
        _planned_name(
            name,
            config=config,
            override_date=parse_date_option(date, config=config),
            date_only=date_only,
        )
        == expected
    )


@pytest.mark.parametrize(
    ("name", "date_only", "expected"),
    [
        pytest.param("con.txt", False, "Con_.txt", id="reserved-device-name"),
        pytest.param("Com1.backup.txt", True, "Com1_.backup.txt", id="reserved-before-first-dot"),
        pytest.param("nul", False, "Nul_", id="reserved-without-suffix"),
        pytest.param("com¹.txt", True, "com¹_.txt", id="reserved-superscript-port"),
        pytest.param("CONOUT$.log", True, "CONOUT$_.log", id="reserved-console-buffer"),
        pytest.param("console.txt", False, "Console.txt", id="longer-word-not-reserved"),
        pytest.param("2024-01-01 con.txt", False, "2024-01-01 Con.txt", id="dated-not-reserved"),
        pytest.param("notes. ", True, "notes", id="trailing-dot-and-space-without-suffix"),
        pytest.param("Meeting: Q4?.txt", True, "Meeting Q4.txt", id="invalid-characters-removed"),
    ],
)
def test_clean_name_is_valid_on_windows(
    dated_config: Config, name: str, date_only: bool, expected: str
) -> None:
    """Verify a planned name avoids the characters, names, and endings Windows refuses."""
    config: Config = replace(dated_config, separator=Separator.SPACE)

    assert _planned_name(name, config=config, date_only=date_only) == expected


@pytest.mark.parametrize(
    ("word", "date_only", "last_word"),
    [
        pytest.param("word", False, "Word", id="ascii-words"),
        pytest.param("wörd", False, "Wörd", id="multibyte-words"),
        pytest.param("word", True, "word", id="date-only-mode"),
    ],
)
def test_clean_name_fits_filename_byte_limit(
    dated_config: Config, word: str, date_only: bool, last_word: str
) -> None:
    """Verify a long name is cut to the byte limit at a word, keeping its date and extension."""
    config: Config = replace(dated_config, separator=Separator.UNDERSCORE)
    name: str = "_".join([word] * 100) + "_2024-01-01.pdf"

    planned: str = _planned_name(name, config=config, date_only=date_only)

    assert len(planned.encode()) <= MAX_FILENAME_BYTES
    assert planned.startswith("2024-01-01_")
    assert planned.endswith(f"_{last_word}.pdf")


def test_date_only_keeps_bytes_that_are_not_text(dated_config: Config) -> None:
    """Verify a name that is not valid UTF-8 gets its date and keeps every other byte."""
    name: str = os.fsdecode(b"2024-01-01 note\xe9.txt")

    planned: str = _planned_name(name, config=dated_config, date_only=True)

    assert os.fsencode(planned) == b"2024-01-01 note\xe9.txt"


def test_clean_name_keeps_name_when_date_and_extension_do_not_fit(
    dated_config: Config, capsys: pytest.CaptureFixture[str]
) -> None:
    """Verify a name whose date and extension exceed the byte limit is left as it is."""
    name: str = "2024-01-01 abc." + "x" * 230

    assert _planned_name(name, config=dated_config) == name
    output = capsys.readouterr()
    assert NAME_TOO_LONG_MESSAGE.format(name=name, max_bytes=MAX_FILENAME_BYTES) in (
        output.out + output.err
    )


@pytest.mark.parametrize(
    ("text", "max_bytes", "expected"),
    [
        pytest.param("aaa_bbb_ccc", 7, "aaa_bbb", id="cut-lands-at-word-end"),
        pytest.param("aaa_bbb_ccc", 9, "aaa_bbb", id="cut-inside-word"),
        pytest.param("FirstSecondThird", 13, "FirstSecond", id="camel-case-words"),
        pytest.param("aaa-bbb ccc_ddd", 13, "aaa-bbb ccc", id="mixed-separators"),
        pytest.param("abcdefghij", 4, "abcd", id="single-long-word"),
        pytest.param("ab\udce9cdefghij", 6, "ab\udce9cde", id="byte-that-is-not-utf8"),
        pytest.param("ab\u00e9cd", 3, "ab", id="cut-inside-multibyte-character"),
    ],
)
def test_truncate_to_bytes_keeps_whole_words(text: str, max_bytes: int, expected: str) -> None:
    """Verify a shortened name ends on the last whole word that fits."""
    assert truncate_to_bytes(text=text, max_bytes=max_bytes) == expected


@pytest.mark.parametrize(
    ("name", "settings", "expected"),
    [
        pytest.param(
            "Part Two First Draft.txt",
            {},
            "Part Two First Draft.txt",
            id="keeps-numbers-and-ordinals",
        ),
        pytest.param("The Report of the Board.txt", {}, "Report Board.txt", id="drops-filler"),
        pytest.param(
            "NOTES FOR THE IT TEAM.txt", {}, "NOTES IT TEAM.txt", id="all-caps-keeps-protected"
        ),
        pytest.param("fix it for us later.txt", {}, "fix later.txt", id="lowercase-it-us-removed"),
        pytest.param("Plan A.txt", {}, "Plan.txt", id="trailing-stopword-removed"),
        pytest.param(
            "Plan A.txt", {"match_case_list": ("A",)}, "Plan A.txt", id="match-case-list-protects"
        ),
        pytest.param(
            "final draft notes.txt",
            {"stopwords": ("draft",)},
            "final notes.txt",
            id="user-stopwords-added",
        ),
        pytest.param(
            "don't open notes.txt",
            {"stopwords": ("don't",)},
            "open notes.txt",
            id="user-stopword-with-apostrophe",
        ),
        pytest.param(
            "mcdonald's menu.txt",
            {"match_case_list": ("McDonald's",), "split_words": True},
            "McDonalds menu.txt",
            id="match-case-entry-with-apostrophe",
        ),
        pytest.param("the of.txt", {}, "the of.txt", id="all-stopwords-keeps-original"),
    ],
)
def test_clean_name_stopwords(
    default_config: Config,
    name: str,
    settings: dict[str, object],
    expected: str,
) -> None:
    """Verify filename cleaning removes only filler words and keeps protected words."""
    config = replace(
        default_config,
        date_format="",
        separator=Separator.SPACE,
        strip_stopwords=True,
        **settings,
    )

    assert _planned_name(name, config=config) == expected


def test_clean_name_uses_fallback_date_only_when_name_has_none(dated_config: Config) -> None:
    """Verify the fallback date names an undated file and never replaces a date in the name."""
    created_date = FileDate(value=datetime(2020, 1, 2, tzinfo=UTC), source=DateSource.CREATED)

    assert _planned_name("notes.txt", config=dated_config, fallback_date=lambda: created_date) == (
        "2020-01-02_Notes.txt"
    )
    assert _planned_name("notes.txt", config=dated_config) == "Notes.txt"
    assert (
        _planned_name(
            "notes 2024-05-06.txt", config=dated_config, fallback_date=lambda: created_date
        )
        == "2024-05-06 Notes.txt"
    )
    # A short digit date that `date_format` itself writes still reads as the name's date
    short_format_config = replace(dated_config, date_format="%m%d%y")
    assert (
        _planned_name(
            "050624 notes.txt", config=short_format_config, fallback_date=lambda: created_date
        )
        == "050624 Notes.txt"
    )


@pytest.mark.parametrize(
    ("stem", "date_first", "expected"),
    [
        pytest.param("notes 4 3 25", DateFirst.MONTH, date(2025, 3, 4), id="month-first"),
        pytest.param("notes 4 3 25", DateFirst.DAY, date(2025, 4, 3), id="day-first"),
        pytest.param("notes 2024-02-01", DateFirst.MONTH, None, id="year-first-is-clear"),
        pytest.param("notes 20240201", DateFirst.MONTH, None, id="digits-year-first-is-clear"),
        pytest.param("notes 13-4-25", DateFirst.DAY, None, id="only-one-reading"),
        pytest.param("notes 4-4-25", DateFirst.MONTH, None, id="same-either-way"),
        pytest.param("March 3 2025", DateFirst.MONTH, None, id="month-name"),
        pytest.param("notes 01022024", DateFirst.MONTH, date(2024, 2, 1), id="digits-year-last"),
    ],
)
def test_clean_name_reports_other_date_reading(
    default_config: Config, stem: str, date_first: DateFirst, expected: date | None
) -> None:
    """Verify an ambiguous numeric date in the name reports the reading it did not use."""
    config = replace(default_config, date_format="%Y-%m-%d", date_first=date_first)

    cleaned = clean_name(
        stem=stem, suffix=".txt", config=config, override_date=None, date_only=False
    )

    assert cleaned.date is not None
    assert cleaned.date.source == DateSource.NAME
    assert cleaned.date.other_reading == expected


@pytest.mark.parametrize(
    ("stem", "date_format", "date_first", "expected"),
    [
        pytest.param(
            "240506 notes", "%y%m%d", DateFirst.DAY, date(2024, 5, 6), id="not-misread-as-day-first"
        ),
        pytest.param(
            "05062024 notes", "%d%m%Y", DateFirst.MONTH, date(2024, 6, 5), id="four-digit-year"
        ),
        pytest.param(
            "04-03-25 notes", "%y%m%d", DateFirst.MONTH, date(2025, 4, 3), id="separated-date"
        ),
        pytest.param(
            "123124 notes", "%y%m%d", DateFirst.MONTH, date(2024, 12, 31), id="format-cannot-read"
        ),
        pytest.param(
            "201231 notes", "%y%m%d", DateFirst.MONTH, date(2020, 12, 31), id="starts-like-a-year"
        ),
        pytest.param(
            "200506 notes", "%y%m%d", DateFirst.YEAR, date(2020, 5, 6), id="not-year-and-month"
        ),
        pytest.param(
            "202405 notes", "%y%m%d", DateFirst.MONTH, date(2024, 5, 1), id="only-year-and-month"
        ),
        pytest.param(
            "Fri 050624 notes", "%y%m%d", DateFirst.MONTH, date(2005, 6, 24), id="after-a-weekday"
        ),
        pytest.param(
            "240506 notes 2023-01-02",
            "%y%m%d",
            DateFirst.MONTH,
            date(2024, 5, 6),
            id="before-another-date",
        ),
        pytest.param(
            "2023-01-02 notes 240506",
            "%y%m%d",
            DateFirst.MONTH,
            date(2023, 1, 2),
            id="after-another-date",
        ),
    ],
)
def test_digit_dates_follow_the_order_of_the_date_format(
    default_config: Config, stem: str, date_format: str, date_first: DateFirst, expected: date
) -> None:
    """Verify a run of digits shaped like `date_format` is read in the order the format writes."""
    config = replace(default_config, date_format=date_format, date_first=date_first)

    readings = name_date_readings(stem, config=config)

    assert readings[0].date == expected


def test_clean_name_reports_date_from_each_source(dated_config: Config) -> None:
    """Verify the planned date records its day, source, and the text written into the name."""
    fallback = FileDate(value=datetime(2020, 1, 2, 9, tzinfo=UTC), source=DateSource.PHOTO)
    option = parse_date_option("2021-06-07", config=dated_config)

    from_name = clean_name(
        stem="notes 2024-05-06",
        suffix=".txt",
        config=dated_config,
        override_date=None,
        date_only=False,
        fallback_date=lambda: fallback,
    )
    from_option = clean_name(
        stem="notes",
        suffix=".txt",
        config=dated_config,
        override_date=option,
        date_only=False,
        fallback_date=lambda: fallback,
    )
    from_file = clean_name(
        stem="notes",
        suffix=".txt",
        config=dated_config,
        override_date=None,
        date_only=False,
        fallback_date=lambda: fallback,
    )
    undated = clean_name(
        stem="notes", suffix=".txt", config=dated_config, override_date=None, date_only=False
    )

    assert from_name.date is not None
    assert (from_name.date.text, from_name.date.value, from_name.date.source) == (
        "2024-05-06",
        date(2024, 5, 6),
        DateSource.NAME,
    )
    assert from_name.date.matched_text == "2024-05-06"
    assert from_option.date is not None
    assert (from_option.date.value, from_option.date.source) == (
        date(2021, 6, 7),
        DateSource.OPTION,
    )
    assert from_file.date is not None
    assert (from_file.date.value, from_file.date.source) == (date(2020, 1, 2), DateSource.PHOTO)
    assert undated.date is None


def test_clean_name_reports_separator(default_config: Config) -> None:
    """Verify the separator used to join the words is reported."""
    config = replace(default_config, separator=Separator.UNDERSCORE)

    cleaned = clean_name(
        stem="my notes", suffix=".txt", config=config, override_date=None, date_only=False
    )

    assert cleaned.separator == "_"


@pytest.mark.parametrize(
    ("stem", "strip_stopwords", "date_only", "expected"),
    [
        pytest.param("Invoice for the ACME", True, False, ("for", "the"), id="in-name-order"),
        pytest.param("Invoice for the ACME", False, False, (), id="stripping-off"),
        pytest.param("Invoice for the ACME", True, True, (), id="date-only"),
        pytest.param("the of", True, False, (), id="original-tokens-kept"),
    ],
)
def test_clean_name_reports_removed_words(
    default_config: Config,
    stem: str,
    strip_stopwords: bool,
    date_only: bool,
    expected: tuple[str, ...],
) -> None:
    """Verify the filler words that stopword removal dropped are reported."""
    config = replace(default_config, date_format="", strip_stopwords=strip_stopwords)

    cleaned = clean_name(
        stem=stem, suffix=".txt", config=config, override_date=None, date_only=date_only
    )

    assert cleaned.removed_words == expected


@pytest.mark.parametrize(
    ("stem", "date_only", "settings", "whole", "split"),
    [
        pytest.param(
            "quarterly budget",
            False,
            {"transform_case": TransformCase.CAMELCASE},
            ("quarterly", "budget"),
            ("quarterly", "budget"),
            id="camelcase-setting",
        ),
        pytest.param(
            "quarterly budget",
            False,
            {"separator": Separator.NONE},
            ("quarterly", "budget"),
            ("quarterly", "budget"),
            id="no-separator",
        ),
        pytest.param(
            "quarterlyBudget",
            False,
            {"transform_case": TransformCase.LOWER},
            ("quarterlyBudget",),
            ("quarterly", "Budget"),
            id="arrives-joined",
        ),
        pytest.param(
            "CEO YouTube",
            False,
            {"match_case_list": ("YouTube",)},
            ("CEO", "YouTube"),
            ("CEO", "YouTube"),
            id="protected-words-stay-whole",
        ),
        pytest.param(
            "acmeFinanceReport",
            False,
            {"stopwords": ("finance",)},
            ("acmeFinanceReport",),
            ("acme", "Report"),
            id="removed-part",
        ),
        pytest.param(
            "dentist bill March 2024",
            False,
            {},
            ("dentist", "bill"),
            ("dentist", "bill"),
            id="date-left-out",
        ),
        pytest.param(
            "statement 2024-03-01",
            False,
            {"date_format": "%Y-%m-%d"},
            ("statement", "2024", "03", "01"),
            ("statement", "2024", "03", "01"),
            id="date-of-the-new-name",
        ),
        pytest.param(
            "the statement 2024-03-01",
            True,
            {"date_format": "%Y-%m-%d"},
            ("the", "statement", "2024", "03", "01"),
            ("the", "statement", "2024", "03", "01"),
            id="date-only",
        ),
        pytest.param("the of", False, {}, ("the", "of"), (), id="only-filler-words"),
        pytest.param(
            "2024-03-01",
            False,
            {},
            ("2024", "03", "01"),
            ("2024", "03", "01"),
            id="original-name-kept",
        ),
        pytest.param(
            " ".join(["word"] * 100 + ["budget"]),
            False,
            {},
            ("word",) * 100 + ("budget",),
            ("word",) * 100 + ("budget",),
            id="shortened-name",
        ),
    ],
)
def test_clean_name_reports_words(
    default_config: Config,
    stem: str,
    date_only: bool,
    settings: dict[str, object],
    whole: tuple[str, ...],
    split: tuple[str, ...],
) -> None:
    """Verify the kept words do not depend on how the new name joins them."""
    config = replace(default_config, strip_stopwords=True, **settings)

    cleaned = clean_name(
        stem=stem, suffix=".txt", config=config, override_date=None, date_only=date_only
    )

    assert cleaned.words == NameWords(whole=whole, split=split)


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("a:b.txt", "ab.txt"),
        ("CON.txt", "CON_.txt"),
        ("a/b.PDF", "ab.PDF"),
        ("", None),
        ("..", None),
        ("...", None),
        ("a.txt ", "a.txt"),
        ("a.txt. .", "a.txt"),
        (" .txt", None),
        (".env", ".env"),
        (".", None),
        ("///", None),
    ],
)
def test_portable_name(typed: str, expected: str | None) -> None:
    """Verify a typed name is made valid on every system, or rejected when nothing is left."""
    assert portable_name(typed) == expected


@pytest.mark.parametrize("date_format", ["/", "//", ":", ".", "..", "/../"])
@pytest.mark.parametrize("suffix", ["", ".pdf"])
@pytest.mark.parametrize("date_only", [True, False])
def test_date_format_without_usable_characters_keeps_the_name(
    default_config, date_format, suffix, date_only
) -> None:
    """Verify a date format never makes a name that is a path to another folder."""
    cleaned = clean_name(
        stem="2024-01-01",
        suffix=suffix,
        config=replace(default_config, date_format=date_format),
        override_date=None,
        date_only=date_only,
    )

    assert (cleaned.stem, cleaned.date) == ("2024-01-01", None)


def test_portable_name_fits_filename_byte_limit() -> None:
    """Verify a typed name that is too long is shortened and keeps its extension."""
    result = portable_name(f"{'word ' * 80}.txt")

    assert result is not None
    assert result.endswith(".txt")
    assert len(result.encode()) <= MAX_FILENAME_BYTES


def test_portable_name_keeps_a_compound_extension_whole() -> None:
    """Verify shortening a long name keeps an extension such as `.tar.gz` intact."""
    result = portable_name(f"{'word ' * 80}.tar.gz")

    assert result is not None
    assert result.endswith(".tar.gz")
    assert len(result.encode()) <= MAX_FILENAME_BYTES


@pytest.mark.parametrize(
    ("stem", "date_format", "date_only", "expected"),
    [
        pytest.param(
            "2024-02-01 budget_Report", "%Y-%m-%d", True, "budget_Report", id="words-kept"
        ),
        pytest.param("051224 budget_report", "%m%d%y", True, "budget_report", id="short-digits"),
        pytest.param("budget report 2024-02-01", "", False, "budget_report", id="cleaned"),
        pytest.param("budget_report", "%Y-%m-%d", True, "budget_report", id="had-no-date"),
    ],
)
def test_no_date_removes_the_date_and_adds_none(
    default_config: Config, stem: str, date_format: str, date_only: bool, expected: str
) -> None:
    """Verify the date can be left out of one name, whatever the settings add."""
    config = replace(default_config, date_format=date_format, separator=Separator.UNDERSCORE)

    cleaned = clean_name(
        stem=stem,
        suffix=".txt",
        config=config,
        override_date=None,
        date_only=date_only,
        fallback_date=lambda: FileDate(
            value=datetime(2020, 1, 1, tzinfo=UTC), source=DateSource.CREATED
        ),
        adds_date=False,
    )

    assert cleaned.stem == expected
    assert cleaned.date is None


@pytest.mark.parametrize(
    ("stem", "date_format", "expected"),
    [
        ("scan 4 3 25", "", [date(2025, 4, 3), date(2025, 3, 4)]),
        ("scan 2025-04-03", "", [date(2025, 4, 3)]),
        ("scan", "", []),
        ("scan 050624", "%m%d%y", [date(2024, 5, 6), date(2024, 6, 5)]),
        ("scan 050624", "%d%m%y", [date(2024, 6, 5), date(2024, 5, 6)]),
        ("scan 240506", "%y%m%d", [date(2024, 5, 6)]),
        ("scan 201119", "%d%m%y", [date(2019, 11, 20)]),
        # Day 40 does not exist, so the format cannot have written this run
        ("scan 050640", "%y%m%d", [date(2040, 5, 6), date(2040, 6, 5)]),
    ],
)
def test_name_date_readings_list_both_orders(
    default_config: Config, stem: str, date_format: str, expected: list[date]
) -> None:
    """Verify an ambiguous date is offered in both readings, the one the settings give first."""
    config = replace(default_config, date_format=date_format)

    readings = name_date_readings(stem, config=config)

    assert [found.date for found in readings] == expected


@pytest.mark.parametrize(
    ("text", "date_format", "expected"),
    [
        ("April 3 2025", "%d.%m.%Y", "03.04.2025"),
        ("March 2025", "%Y-%m-%d", "2025-03"),
    ],
)
def test_written_date_follows_the_format(
    default_config: Config, text: str, date_format: str, expected: str
) -> None:
    """Verify a day follows the format, and a longer period keeps its short form."""
    config = replace(default_config, date_format=date_format)
    found = parse_date_option(text, config=config)

    assert found is not None
    assert written_date(found, config=config) == expected
