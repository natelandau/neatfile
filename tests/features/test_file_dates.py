"""Tests for the dates neatfile reads from files themselves."""

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from pypdf.errors import DependencyError
from pytest_mock import MockerFixture

from neatfile.constants import DateFallback
from neatfile.features.file_dates import fallback_file_date, read_file_dates
from neatfile.models import DateSource
from tests.metadata_files import (
    heic_with_open_ended_box,
    jpeg_with_exif,
    office_with_created,
    pdf_with_creation_date,
    pdf_with_xmp,
    zip_bytes,
)

TZ = ZoneInfo("America/New_York")


@pytest.mark.parametrize(
    ("stat_values", "fallback", "expected_timestamp"),
    [
        pytest.param(
            {"st_birthtime": 100.0, "st_mtime": 200.0, "st_ctime": 300.0},
            DateFallback.CREATED,
            100.0,
            id="created uses birth time",
        ),
        pytest.param(
            {"st_mtime": 200.0, "st_ctime": 300.0},
            DateFallback.CREATED,
            200.0,
            id="created without birth time uses mtime, never ctime",
        ),
        pytest.param(
            {"st_birthtime": 100.0, "st_mtime": 200.0, "st_ctime": 300.0},
            DateFallback.MODIFIED,
            200.0,
            id="modified uses mtime",
        ),
    ],
)
def test_fallback_file_date_reads_timestamp(
    tmp_path: Path,
    mocker: MockerFixture,
    stat_values: dict[str, float],
    fallback: DateFallback,
    expected_timestamp: float,
) -> None:
    """Verify each fallback reads the matching file timestamp."""
    mocker.patch.object(Path, "stat", return_value=SimpleNamespace(**stat_values))

    assert fallback_file_date(
        tmp_path / "file.txt", fallback=fallback, tz=UTC
    ).value == datetime.fromtimestamp(expected_timestamp, tz=UTC)


@pytest.mark.parametrize(
    ("filename", "contents", "expected"),
    [
        pytest.param(
            "photo.jpg",
            jpeg_with_exif("2023:09:04 12:34:56"),
            datetime(2023, 9, 4, 12, 34, 56, tzinfo=TZ),
            id="photo without offset read in tz",
        ),
        pytest.param(
            "photo.JPG",
            jpeg_with_exif("2023:09:04 12:34:56", offset_text="+02:00"),
            datetime(2023, 9, 4, 6, 34, 56, tzinfo=TZ),
            id="photo offset converted to tz, uppercase suffix",
        ),
        pytest.param(
            "scan.PDF",
            pdf_with_creation_date("D:20230904123456+02'00'"),
            datetime(2023, 9, 4, 6, 34, 56, tzinfo=TZ),
            id="pdf",
        ),
        pytest.param(
            "scan.pdf",
            pdf_with_xmp("2023-09-04T12:34:56Z", info_creation_date="garbage"),
            datetime(2023, 9, 4, 8, 34, 56, tzinfo=TZ),
            id="pdf malformed info date falls through to xmp",
        ),
        pytest.param(
            "report.docx",
            office_with_created("2023-09-04T12:34:56Z"),
            datetime(2023, 9, 4, 8, 34, 56, tzinfo=TZ),
            id="docx",
        ),
        pytest.param(
            "budget.xlsx",
            office_with_created("2023-09-04T12:34:56Z"),
            datetime(2023, 9, 4, 8, 34, 56, tzinfo=TZ),
            id="xlsx",
        ),
        pytest.param(
            "photo.jpg",
            jpeg_with_exif("0000:00:00 00:00:00", digitized_text="2023:09:04 12:34:56"),
            datetime(2023, 9, 4, 12, 34, 56, tzinfo=TZ),
            id="unset original falls through to digitized",
        ),
        pytest.param(
            "photo.jpg",
            jpeg_with_exif("2023:09:04 12:34:56", offset_text="      "),
            datetime(2023, 9, 4, 12, 34, 56, tzinfo=TZ),
            id="blank offset keeps the date in tz",
        ),
    ],
)
def test_fallback_file_date_reads_metadata_date(
    tmp_path: Path, filename: str, contents: bytes, expected: datetime
) -> None:
    """Verify the creation date stored in each supported file type is read in the configured zone."""
    path = tmp_path / filename
    path.write_bytes(contents)

    assert fallback_file_date(path, fallback=DateFallback.MODIFIED, tz=TZ).value == expected


@pytest.mark.parametrize(
    ("filename", "contents"),
    [
        pytest.param("photo.jpg", jpeg_with_exif("0000:00:00 00:00:00"), id="unset camera clock"),
        pytest.param("photo.jpg", b"not an image", id="corrupt photo"),
        pytest.param("scan.pdf", b"junk", id="corrupt pdf"),
        pytest.param(
            "scan.pdf",
            pdf_with_creation_date("D:20230904123456", password="secret"),  # noqa: S106  # betterleaks:allow
            id="encrypted pdf",
        ),
        pytest.param(
            "report.docx",
            zip_bytes({"word/document.xml": "<w/>"}),
            id="office zip without core.xml",
        ),
        pytest.param("report.pptx", b"junk", id="not a zip"),
        pytest.param("notes.txt", b"2023-09-04", id="unsupported type"),
        pytest.param("photo.jpg", b"\xff\xd8\xff", id="truncated photo"),
        pytest.param(
            "scan.pdf",
            pdf_with_creation_date("D:00010101000000+05'00'"),
            id="pdf date out of range after conversion",
        ),
        pytest.param("photo.heic", heic_with_open_ended_box(), id="heic open-ended box"),
        pytest.param(
            "scan.pdf",
            pdf_with_xmp("2023-09-04T12:34:56Z", stream_filter="/UnknownDecode"),
            id="pdf xmp with unsupported filter",
        ),
        pytest.param(
            "report.docx",
            zip_bytes({"docProps/core.xml": '<?xml version="1.0" encoding="x-unknown"?><a/>'}),
            id="office core.xml with unknown encoding",
        ),
        pytest.param(
            "report.docx",
            zip_bytes({"docProps/core.xml": " " * (1024 * 1024 + 1)}),
            id="office core.xml over the size cap",
        ),
    ],
)
def test_fallback_file_date_without_date(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], filename: str, contents: bytes
) -> None:
    """Verify a missing or unreadable metadata date gives None without printing library warnings."""
    path = tmp_path / filename
    path.write_bytes(contents)

    found = fallback_file_date(path, fallback=DateFallback.MODIFIED, tz=TZ)
    assert found.source in {DateSource.CREATED, DateSource.MODIFIED}
    assert capsys.readouterr().err == ""


def test_fallback_file_date_pdf_needing_missing_decryption_library(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    """Verify an AES-encrypted PDF, which pypdf cannot open without `cryptography`, gives None."""
    path = tmp_path / "statement.pdf"
    path.write_bytes(pdf_with_creation_date("D:20230904123456"))
    mocker.patch(
        "pypdf.PdfReader",
        side_effect=DependencyError("cryptography>=3.1 is required for AES algorithm"),
    )

    found = fallback_file_date(path, fallback=DateFallback.MODIFIED, tz=TZ)
    assert found.source in {DateSource.CREATED, DateSource.MODIFIED}


@pytest.mark.parametrize(
    ("filename", "contents", "fallback", "stat_values", "expected_source"),
    [
        pytest.param(
            "a.jpg",
            jpeg_with_exif("2023:09:04 12:34:56"),
            DateFallback.CREATED,
            {},
            DateSource.PHOTO,
            id="photo",
        ),
        pytest.param(
            "a.pdf",
            pdf_with_creation_date("D:20230904123456+02'00'"),
            DateFallback.CREATED,
            {},
            DateSource.PDF,
            id="pdf",
        ),
        pytest.param(
            "a.docx",
            office_with_created("2023-09-04T12:34:56Z"),
            DateFallback.CREATED,
            {},
            DateSource.DOCUMENT,
            id="office",
        ),
        pytest.param(
            "a.txt",
            b"x",
            DateFallback.CREATED,
            {"st_birthtime": 100.0, "st_mtime": 200.0},
            DateSource.CREATED,
            id="created",
        ),
        pytest.param(
            "a.txt",
            b"x",
            DateFallback.CREATED,
            {"st_mtime": 200.0},
            DateSource.MODIFIED,
            id="created-without-birth-time",
        ),
        pytest.param(
            "a.txt",
            b"x",
            DateFallback.MODIFIED,
            {"st_birthtime": 100.0, "st_mtime": 200.0},
            DateSource.MODIFIED,
            id="modified",
        ),
        pytest.param(
            "a.jpg",
            b"not a photo",
            DateFallback.MODIFIED,
            {"st_mtime": 200.0},
            DateSource.MODIFIED,
            id="photo-without-date",
        ),
    ],
)
def test_fallback_file_date_source(
    tmp_path: Path,
    mocker: MockerFixture,
    filename: str,
    contents: bytes,
    fallback: DateFallback,
    stat_values: dict[str, float],
    expected_source: DateSource,
) -> None:
    """Verify the date records whether a metadata reader or a file timestamp supplied it."""
    path = tmp_path / filename
    path.write_bytes(contents)
    if stat_values:
        mocker.patch.object(Path, "stat", return_value=SimpleNamespace(**stat_values))

    found = fallback_file_date(path, fallback=fallback, tz=TZ)

    assert found.source == expected_source
    if expected_source in {DateSource.CREATED, DateSource.MODIFIED}:
        assert found.value.timestamp() in {100.0, 200.0}


@pytest.mark.parametrize(
    ("name", "content", "metadata_sources"),
    [
        ("a.pdf", pdf_with_creation_date("D:20240102030405Z"), [DateSource.PDF]),
        ("a.txt", b"text", []),
    ],
)
def test_read_file_dates_lists_every_source(
    tmp_path: Path, name: str, content: bytes, metadata_sources: list[DateSource]
) -> None:
    """Verify every date a file holds can be offered, the most reliable first."""
    path = tmp_path / name
    path.write_bytes(content)

    # Linux reports no birth time
    created = DateSource.CREATED if hasattr(path.stat(), "st_birthtime") else DateSource.MODIFIED
    assert [found.source for found in read_file_dates(path, tz=TZ)] == [
        *metadata_sources,
        created,
        DateSource.MODIFIED,
    ]
