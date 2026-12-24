"""Tests for splitting filenames."""

import pytest

from neatfile.models.file import split_extension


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
