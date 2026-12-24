"""Test the strings utility functions."""

import subprocess
import sys

import pytest

from neatfile.constants import (
    Separator,
    TransformCase,
)
from neatfile.utils.strings import (
    guess_separator,
    match_case,
    remove_inner_apostrophes,
    split_camel_case,
    split_extension,
    split_stopwords,
    strip_special_chars,
    strip_stopwords,
    tokenize_string,
    transform_case,
)


@pytest.mark.parametrize(
    ("input_tokens", "match_list", "expected"),
    [
        (["FooBar", "BAZ"], (), ["FooBar", "BAZ"]),
        (["foobar", "baz"], ["FOOBAR", "BAZ"], ["FOOBAR", "BAZ"]),
        (["foobar", "baz"], ["FooBar"], ["FooBar", "baz"]),
    ],
)
def test_match_case(
    input_tokens: list[str], match_list: tuple[str, ...], expected: list[str]
) -> None:
    """Verify match_case() preserves case based on match list."""
    assert match_case(input_tokens, match_list) == expected


@pytest.mark.parametrize(
    ("input_strings", "match_list", "expected"),
    [
        (["foo", "bar", "baz"], (), ["foo", "bar", "baz"]),
        (["fooBarBaz"], (), ["foo", "Bar", "Baz"]),
        (["fooBarBaz"], ("fooBarBaz",), ["fooBarBaz"]),
        (["fooBarBaz", "CEO"], ("BarBaz",), ["foo", "Bar", "Baz", "CEO"]),
        (
            ["caféMenü", "Ñandú", "日本語", "ÉCOLE"],
            (),
            ["café", "Menü", "Ñandú", "日本語", "ÉCOLE"],
        ),
        (["ÉcoleÑandú", "HTMLÜbung"], (), ["École", "Ñandú", "HTML", "Übung"]),
        (["b9ar", "mp3Player", "fooBAR"], (), ["b9ar", "mp3", "Player", "foo", "BAR"]),
    ],
)
def test_split_camel_case(
    input_strings: list[str], match_list: tuple[str, ...], expected: list[str]
) -> None:
    """Verify splitting camelCase strings into separate words."""
    # Given: Various strings with camelCase and regular words
    # When: Calling split_camel_case
    # Then: Words are correctly split on camelCase boundaries
    assert split_camel_case(input_strings, match_case_list=match_list) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("John's report", "Johns report"),
        ("don\u2019t panic", "dont panic"),
        ("O'Brien notes", "OBrien notes"),
        ("'quoted' title", "'quoted' title"),
        ("rock 'n' roll", "rock 'n' roll"),
        ("80's mix", "80s mix"),
        ("5'10 photo", "5'10 photo"),
        ("Q3'23 report", "Q3'23 report"),
        ("snake_'quoted'", "snake_'quoted'"),
    ],
)
def test_remove_inner_apostrophes(text: str, expected: str) -> None:
    """Verify apostrophes inside words are dropped so possessives stay one word."""
    assert remove_inner_apostrophes(text) == expected


@pytest.mark.parametrize(
    ("input_string", "expected"),
    [
        ("foo bar baz", ["foo", " ", "bar", " ", "baz"]),
        (
            "---99_ _9foo-b9ar_baz9 9f9oo9",
            ["-", "-", "-", "99", "_", " ", "_", "9foo", "-", "b9ar", "_", "baz9", " ", "9f9oo9"],
        ),
        ("123 a 456 B 789 c", ["123", " ", "a", " ", "456", " ", "B", " ", "789", " ", "c"]),
        ("café_menü 日本語-Ñandú", ["café", "_", "menü", " ", "日本語", "-", "Ñandú"]),
    ],
)
def test_tokenize_string(input_string: str, expected: list[str]) -> None:
    """Verify splitting strings into tokens preserving separators."""
    assert tokenize_string(input_string) == expected


@pytest.mark.parametrize(
    ("input_tokens", "expected"),
    [
        (["foo", " ", "bar", "-", ".", "baz_123"], ["foo", "bar", "baz123"]),
        (["%foo~!@#$%^bar", "_", "b.az:123"], ["foobar", "baz123"]),
        (["café", "(menü)", "日本語", "Ñandú!"], ["café", "menü", "日本語", "Ñandú"]),
    ],
)
def test_strip_special_chars(input_tokens: list[str], expected: list[str]) -> None:
    """Verify removing special characters from strings."""
    assert strip_special_chars(input_tokens) == expected


@pytest.mark.parametrize(
    ("input_tokens", "stopwords", "expected"),
    [
        (["the", "Quick", "fox"], frozenset({"the"}), ["Quick", "fox"]),
        (["The", "THE", "fox"], frozenset({"the"}), ["fox"]),
        (["the", "of"], frozenset({"the", "of"}), []),
    ],
)
def test_strip_stopwords(
    input_tokens: list[str], stopwords: frozenset[str], expected: list[str]
) -> None:
    """Verify stopwords are removed ignoring case."""
    assert strip_stopwords(input_tokens, stopwords=stopwords) == expected


@pytest.mark.parametrize(
    ("input_tokens", "case_format", "expected"),
    [
        (["Foo", "BAR", "baz"], TransformCase.CAMELCASE, ["foo", "Bar", "Baz"]),
        (["Foo", "BAR", "baz"], TransformCase.LOWER, ["foo", "bar", "baz"]),
        (["Foo", "BAR", "baz"], TransformCase.UPPER, ["FOO", "BAR", "BAZ"]),
        (["Foo", "BAR", "baz"], TransformCase.SENTENCE, ["Foo", "bar", "baz"]),
        (["Foo", "BAR", "baz"], TransformCase.TITLE, ["Foo", "Bar", "Baz"]),
        (["Foo", "BAR", "baz"], TransformCase.IGNORE, ["Foo", "BAR", "baz"]),
        (["1st", "3D", "MP3player"], TransformCase.TITLE, ["1st", "3D", "Mp3player"]),
        ([], TransformCase.SENTENCE, []),
    ],
)
def test_transform_case(input_tokens: list[str], case_format, expected: list[str]) -> None:
    """Verify transforming string case according to specified format."""
    assert transform_case(input_tokens, case_style=case_format) == expected


@pytest.mark.parametrize(
    ("input_string", "expected"),
    [
        # Single separator cases
        ("foo bar baz", Separator.SPACE),
        ("foo-bar-baz", Separator.DASH),
        ("foo_bar_baz", Separator.UNDERSCORE),
        ("foo.bar.baz", Separator.PERIOD),
        # Multiple separators - should return most frequent
        ("foo-bar_baz-qux-", Separator.DASH),
        ("foo bar.baz bar test", Separator.SPACE),
        # Edge cases
        ("foo.bar-baz", Separator.DASH),
        ("", Separator.UNDERSCORE),
        ("foobar", Separator.UNDERSCORE),
        ("FooBarBaz", Separator.UNDERSCORE),
        # Mixed frequency - should return most common
        ("foo.bar.baz_qux", Separator.PERIOD),
        ("test-case.test_case-final", Separator.DASH),
    ],
)
def test_guess_separator(input_string: str, expected: Separator | None) -> None:
    """Verify guessing the most common separator in a string."""
    # When: Guessing the separator for the input string
    # Then: The correct separator or None is returned
    assert guess_separator(input_string) == expected


def test_strings_module_does_not_load_nlp() -> None:
    """Verify importing string utilities never imports the similarity backend."""
    # When: Importing strings in a fresh interpreter
    code = "import sys, neatfile.utils.strings; sys.exit('neatfile.utils.nlp' in sys.modules)"
    result = subprocess.run([sys.executable, "-c", code], check=False)  # noqa: S603

    # Then: The nlp module was not imported
    assert result.returncode == 0


@pytest.mark.parametrize(
    ("input_tokens", "protected_words", "expected_kept", "expected_removed"),
    [
        (["The", "Quick", "THE", "fox"], frozenset(), ["Quick", "fox"], ["The", "THE"]),
        (["IT", "it", "budget"], frozenset({"IT"}), ["IT", "budget"], ["it"]),
        (["IT", "budget"], frozenset({"IT"}), ["IT", "budget"], []),
        (["it", "It", "budget"], frozenset({"IT"}), ["budget"], ["it", "It"]),
        (["the", "the"], frozenset(), [], ["the", "the"]),
    ],
)
def test_split_stopwords(
    input_tokens: list[str],
    protected_words: frozenset[str],
    expected_kept: list[str],
    expected_removed: list[str],
) -> None:
    """Verify tokens split into those kept and those dropped, each in original order."""
    assert split_stopwords(
        input_tokens, stopwords=frozenset({"the", "it"}), protected_words=protected_words
    ) == (expected_kept, expected_removed)


@pytest.mark.parametrize(
    ("name", "stem", "suffix"),
    [
        ("report.pdf", "report", ".pdf"),
        ("archive.tar.gz", "archive", ".tar.gz"),
        ("archive.tar.bz2", "archive", ".tar.bz2"),
        ("archive.tar.xz", "archive", ".tar.xz"),
        ("Archive.TAR.GZ", "Archive", ".TAR.GZ"),
        ("types.d.ts", "types", ".d.ts"),
        ("app.min.js", "app", ".min.js"),
        ("2024.01.report.pdf", "2024.01.report", ".pdf"),
        (".bashrc", ".bashrc", ""),
        (".hidden.tar.gz", ".hidden", ".tar.gz"),
        (".tar.gz", ".tar", ".gz"),
        ("noext", "noext", ""),
        ("Report v1.2 final", "Report v1.2 final", ""),
        ("meeting notes 3.5 2024", "meeting notes 3.5 2024", ""),
        ("notes 3.5 2024.txt", "notes 3.5 2024", ".txt"),
    ],
)
def test_split_extension_keeps_compound_extensions(name: str, stem: str, suffix: str) -> None:
    """Verify the stem and suffix keep compound extensions together."""
    assert split_extension(name) == (stem, suffix)
