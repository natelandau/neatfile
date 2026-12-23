"""Tests for listing the dates a person can give a file."""

import os
from datetime import UTC, date, datetime

import pytest

from neatfile.config import load_settings
from neatfile.features.cleaning import parse_date_option
from neatfile.features.date_options import DateOption, list_date_options
from neatfile.models import DateSource, FileDate, NoDate

CREATED = date(2025, 5, 1)
MODIFIED = date(2025, 5, 2)


@pytest.fixture
def list_options(tmp_path, mocker):
    """Return a function that lists the dates of a file with fixed file dates."""

    def _list(
        name: str, *, metadata: date | None = None, command: str | None = None
    ) -> tuple[DateOption, ...]:
        def at(day: date, source: DateSource) -> FileDate:
            return FileDate(value=datetime(day.year, day.month, day.day, tzinfo=UTC), source=source)

        file_dates = (at(CREATED, DateSource.CREATED), at(MODIFIED, DateSource.MODIFIED))
        if metadata is not None:
            file_dates = (at(metadata, DateSource.DOCUMENT), *file_dates)
        mocker.patch(
            "neatfile.features.date_options.read_file_dates", autospec=True, return_value=file_dates
        )
        config = load_settings().config
        return list_date_options(
            tmp_path / name,
            name=name,
            config=config,
            command_date=parse_date_option(command, config=config),
        )

    return _list


@pytest.mark.parametrize(
    ("name", "metadata", "command", "expected"),
    [
        pytest.param(
            "scan 4 3 25.pdf",
            date(2025, 3, 7),
            "2025-06-01",
            [
                (DateSource.OPTION, date(2025, 6, 1)),
                (DateSource.NAME, date(2025, 4, 3)),
                (DateSource.NAME, date(2025, 3, 4)),
                (DateSource.DOCUMENT, date(2025, 3, 7)),
            ],
            id="every-source",
        ),
        pytest.param(
            "scan 2025-03-07.pdf",
            date(2025, 3, 7),
            None,
            [(DateSource.NAME, date(2025, 3, 7))],
            id="same-day-twice",
        ),
        pytest.param("scan.pdf", None, None, [], id="only-file-dates"),
    ],
)
def test_dates_are_listed_once_in_order(list_options, name, metadata, command, expected):
    """Verify each day shows once with its best source, before the choices without a day."""
    options = list_options(name, metadata=metadata, command=command)

    dated = [
        (option.source, option.choice.date)
        for option in options
        if option.source is not None and not isinstance(option.choice, NoDate)
    ]
    assert dated == [*expected, (DateSource.CREATED, CREATED), (DateSource.MODIFIED, MODIFIED)]
    assert [option.choice for option in options[-2:]] == [NoDate.NO_DATE, None]


def test_unreadable_document_still_offers_the_other_dates(tmp_path):
    """Verify a damaged file only lacks the date from its content."""
    file = tmp_path / "scan 2025-03-07.pdf"
    file.write_bytes(b"%PDF-1.7 damaged")
    os.utime(file, (0, 1_000_000_000))

    options = list_date_options(
        file, name=file.name, config=load_settings().config, command_date=None
    )

    sources = {option.source for option in options}
    # A system that keeps no creation date gives the modified one, and equal days are listed once
    assert DateSource.NAME in sources
    assert sources & {DateSource.CREATED, DateSource.MODIFIED}
    assert DateSource.PDF not in sources
