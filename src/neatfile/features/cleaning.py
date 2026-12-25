"""Filename cleaning feature module."""

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from typing import assert_never

from datefind import FoundDate, find_dates
from nclutils import pp

from neatfile.config import Config, write_sample_date
from neatfile.constants import (
    FILENAME_STOPWORDS,
    PROTECTED_CAPITALIZED_WORDS,
    SEPARATOR_CHARACTERS,
    DateFirst,
    InsertLocation,
    Separator,
)
from neatfile.models.match import NameWords
from neatfile.models.plan import DateSource, FileDate, PlannedDate
from neatfile.utils.strings import (
    byte_length,
    guess_separator,
    join_tokens,
    match_case,
    remove_inner_apostrophes,
    split_camel_case,
    split_extension,
    split_into_words,
    split_stopwords,
    transform_case,
    truncate_to_bytes,
)
from neatfile.utils.text import display_text

_SEPARATOR_RUN = f"[{re.escape(''.join(SEPARATOR_CHARACTERS))}]*"
_SHORT_DIGIT_RUN = re.compile(r"\d{4,7}")
# The order of the numbers in each format that writes a full date as one run of digits
_DIGIT_FORMAT_ORDERS: dict[str, DateFirst] = {
    "%y%m%d": DateFirst.YEAR,
    "%Y%m%d": DateFirst.YEAR,
    "%d%m%y": DateFirst.DAY,
    "%d%m%Y": DateFirst.DAY,
    "%m%d%y": DateFirst.MONTH,
    "%m%d%Y": DateFirst.MONTH,
}
# A weekday that agrees with the date after it is part of the date text
_WEEKDAY_PREFIX = r"(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*[\W_]+)?"
_MONTHS_PER_YEAR = 12
# Writes a date that a person chose when the settings add none
DEFAULT_DATE_FORMAT = "%Y-%m-%d"

# ext4 and most other Linux filesystems cap a name at 255 bytes, the tightest common limit. A
# backup of a replaced file appends `.<23-character id>.bak` (28 bytes) to its name, and that name
# must fit too.
MAX_FILENAME_BYTES = 255 - 28
NAME_TOO_LONG_MESSAGE = (
    "Keeping `{name}`: its date and extension alone are longer than {max_bytes} bytes."
)
# Windows refuses these characters anywhere in a name. Normal cleaning already drops them, but
# `--date-only` keeps the original words.
_WINDOWS_INVALID_CHARACTERS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
# Windows refuses these names in any letter case, even with an extension such as `con.txt`
_WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"{device}{number}" for device in ("COM", "LPT") for number in "0123456789¹²³"}
)


@dataclass(frozen=True)
class _DateReading:
    """Pair a date with the order its numbers were read in, so the other order can be offered."""

    found: FoundDate
    order: DateFirst


def _reads_short_digit_dates(config: Config) -> bool:
    """Decide whether runs of 4 to 7 digits count as dates.

    A `date_format` such as `%m%d%y` writes such a run, and a renamed file must still read as
    dated, or the next run adds a second date in front of it.

    Args:
        config (Config): The settings that hold `short_digit_dates` and `date_format`.

    Returns:
        bool: True when `short_digit_dates` is on or `date_format` writes a run of 4 to 7 digits.
    """
    if config.short_digit_dates:
        return True
    return _SHORT_DIGIT_RUN.fullmatch(write_sample_date(config.date_format)) is not None


def _find_dates(text: str, *, config: Config, first: DateFirst) -> Iterator[FoundDate]:
    """Return every date in `text`, with ambiguous numeric dates read in the order `first`."""
    return find_dates(
        text=text,
        first=first.value,
        tz=config.tz,
        short_digit_dates=_reads_short_digit_dates(config),
    )


def _digits_like_format(date_text: str, *, config: Config) -> str | None:
    """Return the run of digits in a date when `date_format` writes one of the same length."""
    if config.date_format not in _DIGIT_FORMAT_ORDERS:
        return None
    digit_count = len(write_sample_date(config.date_format))
    match = re.fullmatch(
        pattern=rf"{_WEEKDAY_PREFIX}(?P<digits>\d{{{digit_count}}})",
        string=date_text,
        flags=re.IGNORECASE,
    )
    return None if match is None else match.group("digits")


def _read_in_date_format(candidate: FoundDate, *, config: Config) -> FoundDate | None:
    """Return a date as `date_format` reads it, or None when the format cannot have written it.

    Args:
        candidate (FoundDate): A date found in the order of the format.
        config (Config): The settings that hold `date_format`.

    Returns:
        FoundDate | None: The date, or None when its text is not a run of digits like those the
            format writes, or gives a day that does not exist.
    """
    digits = _digits_like_format(candidate.match, config=config)
    if digits is None:
        return None

    # datefind takes 19 or 20 in a run as the start of a four-digit year, reading 201231 as
    # 2012-3-1. Separators between the numbers leave one reading.
    number_pattern = re.sub(
        pattern="%.",
        repl=lambda directive: r"(\d{4})" if directive.group() == "%Y" else r"(\d{2})",
        string=config.date_format,
    )
    separated = re.sub(
        pattern=number_pattern, repl=lambda numbers: "-".join(numbers.groups()), string=digits
    )
    written = next(
        _find_dates(separated, config=config, first=_DIGIT_FORMAT_ORDERS[config.date_format]), None
    )
    if written is None or written.match != separated:
        return None
    return replace(candidate, datetime=written.datetime, precision=written.precision)


def _read_first_date(text: str, *, config: Config) -> _DateReading | None:
    """Return the first date in `text` with the order it was read in.

    A run of digits like those `date_format` writes is read in the order of the format, so a
    renamed file keeps its date on the next run. Every other date follows `date_first`.

    Args:
        text (str): The text to search.
        config (Config): The settings that decide how numeric dates are read and the time zone.

    Returns:
        _DateReading | None: The first date found, or None when the text holds no date.
    """
    found = next(_find_dates(text, config=config, first=config.date_first), None)
    configured = None if found is None else _DateReading(found=found, order=config.date_first)
    format_order = _DIGIT_FORMAT_ORDERS.get(config.date_format)
    if format_order is None:
        return configured

    digit_count = len(write_sample_date(config.date_format))
    # The first search in another order compiles a large pattern, so skip it when nothing can match
    if re.search(rf"\d{{{digit_count}}}", text) is None:
        return configured

    for candidate in _find_dates(text, config=config, first=format_order):
        if found is not None and candidate.span[0] > found.span[0]:
            break
        written = _read_in_date_format(candidate, config=config)
        if written is not None:
            return _DateReading(found=written, order=format_order)
    return configured


def _first_date(text: str, *, config: Config) -> FoundDate | None:
    """Return the first date in `text`, for callers that do not need the order it was read in."""
    reading = _read_first_date(text, config=config)
    return None if reading is None else reading.found


def find_date_text(stem: str, *, config: Config) -> str:
    """Return the first date in `stem` as written, so a caller can keep it in place.

    Args:
        stem (str): The filename without its extension.
        config (Config): The settings that decide how numeric dates are read and the time zone.

    Returns:
        str: The date text, or an empty string when the stem holds no date.
    """
    found = _first_date(text=stem, config=config)
    return found.match if found else ""


def parse_date_option(text: str | None, *, config: Config) -> FoundDate | None:
    """Read the date from the `--date` option once per run.

    Args:
        text (str | None): The `--date` value, or None when the option was not given.
        config (Config): The settings that decide how numeric dates are read and the time zone.

    Returns:
        FoundDate | None: The date to use for every file, or None when the text is absent or holds
            no date.
    """
    return None if text is None else _first_date(text=text, config=config)


def _remove_date_text(stem: str, date_text: str) -> str:
    """Remove every copy of `date_text` from `stem` along with the separators around it.

    A date in the middle of the stem leaves one separator behind so the words on either side stay
    apart.

    Args:
        stem (str): The stem to edit.
        date_text (str): The date as it appears in the stem.

    Returns:
        str: The stem without the date.
    """

    def _replacement(match: re.Match[str]) -> str:
        at_edge: bool = match.start() == 0 or match.end() == len(stem)
        separators: str = match.group("before") + match.group("after")
        return "" if at_edge else separators[:1]

    pattern: str = f"(?P<before>{_SEPARATOR_RUN}){re.escape(date_text)}(?P<after>{_SEPARATOR_RUN})"
    return re.sub(pattern=pattern, repl=_replacement, string=stem)


def _other_date_reading(
    reading: _DateReading, *, name_body: str, config: Config
) -> FoundDate | None:
    """Return what an ambiguous numeric date means under the other day/month order.

    Args:
        reading (_DateReading): The date and the order it was read in.
        name_body (str): The name the date was found in.
        config (Config): The settings that decide which runs of digits are dates and the time zone.

    Returns:
        FoundDate | None: The other reading, or None when the date reads one way only: the order is
            neither day nor month first, the name gives the year first, or both orders agree.
    """
    found = reading.found
    swapped_order: DateFirst
    match reading.order:
        case DateFirst.MONTH:
            swapped_order = DateFirst.DAY
        case DateFirst.DAY:
            swapped_order = DateFirst.MONTH
        case _:
            return None

    if found.precision != "day":
        return None

    # The other search can split such a run in other places, which is not a swap of day and month
    if (
        found.date.day > _MONTHS_PER_YEAR
        and _digits_like_format(found.match, config=config) is not None
    ):
        return None

    other: FoundDate | None = next(_find_dates(name_body, config=config, first=swapped_order), None)
    if (
        other is None
        or other.match != found.match
        or other.precision != "day"
        or other.date == found.date
        or found.match.startswith(str(found.date.year))
    ):
        return None
    return other


def name_date_readings(stem: str, *, config: Config) -> tuple[FoundDate, ...]:
    """Return what the date in a name can mean, so a person can choose the right reading.

    Args:
        stem (str): The filename without its extension.
        config (Config): The settings that decide how numeric dates are read and the time zone.

    Returns:
        tuple[FoundDate, ...]: The date in the order from the settings, then with day and month
            swapped when that gives another day. Empty when the stem holds no date.
    """
    reading = _read_first_date(stem, config=config)
    if reading is None:
        return ()
    other = _other_date_reading(reading, name_body=stem, config=config)
    return (reading.found,) if other is None else (reading.found, other)


def written_date(found: FoundDate, *, config: Config) -> str:
    """Return a date as it goes into a name.

    A date that names a period longer than a day, such as `March 2025`, keeps a short form
    (`2025-03`), so the name never gains a day the source did not state.

    Args:
        found (FoundDate): The date.
        config (Config): The settings that hold the date format.

    Returns:
        str: The text.
    """
    if found.precision != "day":
        return found.value
    return found.datetime.strftime(config.date_format)


def _plan_date(
    *,
    config: Config,
    name_body: str,
    filename_reading: _DateReading | None,
    override_date: FoundDate | None,
    override_source: DateSource,
    fallback_date: Callable[[], FileDate] | None,
) -> PlannedDate | None:
    """Return the date to add to the name, in the configured format.

    Prefer `override_date`, then the date in the filename, then `fallback_date`. A found date
    that names a period longer than a day, such as `March 2025` or `Q3 2024`, keeps that period
    in a short form (`2025-03`, `2024-Q3`) so the name never gains a day the source did not state.

    Args:
        config (Config): The settings that hold the date format.
        name_body (str): The name the filename date was found in.
        filename_reading (_DateReading | None): The first date in the filename, or None.
        override_date (FoundDate | None): The date to use instead of the one in the name, or None.
        override_source (DateSource): Where `override_date` came from.
        fallback_date (Callable[[], FileDate] | None): Returns the date to use when no other date
            is known, called only then. None adds no date in that case.

    Returns:
        PlannedDate | None: The date to add, or None when `date_format` is empty or no date is known.
    """
    if not config.date_format:
        return None

    filename_date: FoundDate | None = filename_reading.found if filename_reading else None
    chosen_date: FoundDate | None = override_date or filename_date
    if chosen_date is not None:
        from_name: bool = override_date is None
        other: FoundDate | None = (
            _other_date_reading(filename_reading, name_body=name_body, config=config)
            if from_name and filename_reading is not None
            else None
        )
        return PlannedDate(
            text=written_date(chosen_date, config=config),
            value=chosen_date.date,
            source=DateSource.NAME if from_name else override_source,
            matched_text=chosen_date.match if from_name else None,
            other_reading=None if other is None else other.date,
        )

    if fallback_date is None:
        return None

    file_date: FileDate = fallback_date()
    return PlannedDate(
        text=file_date.value.strftime(config.date_format),
        value=file_date.value.date(),
        source=file_date.source,
    )


def _match_case_words(config: Config) -> tuple[str, ...]:
    """Return `match_case_list` in the form that filename words have.

    Words never keep an inner apostrophe, so entries such as "McDonald's" must drop theirs to match.
    """
    return tuple(remove_inner_apostrophes(word) for word in config.match_case_list)


def _filename_stopwords(config: Config) -> frozenset[str]:
    """Return the words to remove from filenames, honoring the user's additions and protections.

    Args:
        config (Config): The settings that hold the extra stopwords and `match_case_list`.

    Returns:
        frozenset[str]: Lowercase stopwords: the built-in filler words plus `stopwords`, minus any
            word in `match_case_list`.
    """
    # Filename tokens never hold inner apostrophes, so "don't" must become "dont" to match
    added: set[str] = {remove_inner_apostrophes(word.lower()) for word in config.stopwords}
    protected: set[str] = {word.lower() for word in _match_case_words(config)}
    return frozenset((FILENAME_STOPWORDS | added) - protected)


def _separate_filler_words(tokens: list[str], *, config: Config) -> tuple[list[str], list[str]]:
    """Return the words to keep and the filler words to remove, which is none when the setting is off."""
    if not config.strip_stopwords:
        return tokens, []
    return split_stopwords(
        tokens=tokens,
        stopwords=_filename_stopwords(config),
        protected_words=PROTECTED_CAPITALIZED_WORDS,
    )


def name_words(stem: str, *, config: Config) -> NameWords:
    """List every word of a name that is not cleaned, so it can be matched to folders.

    Args:
        stem (str): The stem to read.
        config (Config): The settings that hold `match_case_list`, whose words are never split.

    Returns:
        NameWords: The words.
    """
    return _split_joined_words(split_into_words(stem), config=config)


def _split_joined_words(tokens: list[str], *, config: Config) -> NameWords:
    """Return words as written and split at the capitals that join them."""
    split = split_camel_case(string_list=tokens, match_case_list=_match_case_words(config))
    return NameWords(whole=tuple(tokens), split=tuple(split))


def _kept_words(tokens: list[str], *, config: Config) -> NameWords:
    """Describe the words that cleaning keeps, before their case changes and they are joined.

    A part of a joined word that is a stopword is left out, because it would be removed as a word
    of its own.
    """
    words = _split_joined_words(tokens, config=config)
    kept, _ = _separate_filler_words([*words.split], config=config)
    return replace(words, split=tuple(kept))


def _with_date_words(words: NameWords, *, new_date: str) -> NameWords:
    """Return `words` with the parts of the date in the new name, so folders named for a year match."""
    date_words = tuple(split_into_words(new_date))
    return NameWords(whole=(*words.whole, *date_words), split=(*words.split, *date_words))


def _clean_tokens(stem: str, *, config: Config) -> tuple[list[str], tuple[str, ...], NameWords]:
    """Split a stem into words and normalize them according to the settings.

    Args:
        stem (str): The stem to clean.
        config (Config): The settings that control each transformation.

    Returns:
        tuple[list[str], tuple[str, ...], NameWords]: The cleaned words, ready to join, and empty
            when nothing survives cleaning; the lowercase filler words that stopword removal
            dropped, in name order; and the kept words as they were written.
    """
    match_case_list: tuple[str, ...] = _match_case_words(config)
    tokens: list[str] = split_into_words(stem)
    pp.trace(f"CLEAN (split into words): {tokens}")

    if config.split_words:
        tokens = split_camel_case(string_list=tokens, match_case_list=match_case_list)
        pp.trace(f"CLEAN (split words): {tokens}")

    removed_words: tuple[str, ...] = ()
    kept, removed = _separate_filler_words(tokens, config=config)
    # Keep original tokens if stripping stopwords would remove everything
    if kept:
        removed_words = tuple(word.lower() for word in removed)
        tokens = kept
    pp.trace(f"CLEAN (strip stopwords): {tokens}")

    words = _kept_words(tokens, config=config)

    tokens = transform_case(tokens=tokens, case_style=config.transform_case)
    pp.trace(f"CLEAN (transform case): {tokens}")

    tokens = match_case(tokens=tokens, match_case_list=match_case_list)
    pp.trace(f"CLEAN (match case): {tokens}")

    return tokens, removed_words, words


def _add_date(stem: str, *, new_date: str, separator: str, insert_location: InsertLocation) -> str:
    """Return `stem` with `new_date` added before or after it.

    Args:
        stem (str): The cleaned stem.
        new_date (str): The formatted date to add.
        separator (str): Text between the date and the stem.
        insert_location (InsertLocation): Whether the date goes before or after the stem.

    Returns:
        str: The stem with the date, or the date alone when the stem is empty.
    """
    if not stem:
        return new_date

    match insert_location:
        case InsertLocation.BEFORE:
            return f"{new_date}{separator}{stem}"
        case InsertLocation.AFTER:
            return f"{stem}{separator}{new_date}"
        case _:  # pragma: no cover
            assert_never(insert_location)


def _make_portable(stem: str, suffix: str) -> str:
    """Change `stem` so the full name is valid on Windows as well as macOS and Linux.

    Windows refuses characters such as `:` and `?`, drops a trailing dot or space from a name, and
    refuses device names such as `CON`, so a name that works on one system can break a synced or
    shared folder.

    Args:
        stem (str): The planned stem.
        suffix (str): The planned suffix.

    Returns:
        str: The stem without characters Windows refuses, without trailing dots or spaces when
            the name has no suffix, and with an underscore after a reserved device name.
    """
    stem = _WINDOWS_INVALID_CHARACTERS.sub("", stem) or stem
    if not suffix:
        stem = stem.rstrip(". ") or stem

    # Windows reads the text before the first dot, ignoring trailing spaces, as the device name
    base_name, dot, rest = stem.partition(".")
    if base_name.rstrip(" ").upper() in _WINDOWS_RESERVED_NAMES:
        return f"{base_name}_{dot}{rest}"
    return stem


def portable_name(name: str) -> str | None:
    """Make a typed filename valid on every system, so a name the user enters is safe to use.

    Args:
        name (str): The full filename, with its extension.

    Returns:
        str | None: The name without characters Windows refuses, shortened to fit
            `MAX_FILENAME_BYTES` with its extension kept. None when nothing usable is left: the
            name is empty, only dots and spaces, or only characters that are removed.
    """
    # Windows drops trailing dots and spaces from any name, so the suffix must be found without them
    cleaned: str = _WINDOWS_INVALID_CHARACTERS.sub("", name).rstrip(". ")

    stem, suffix = split_extension(cleaned)
    if not stem.strip():
        return None
    # The extra byte leaves room for the underscore that `_make_portable` adds after a device name
    stem = truncate_to_bytes(text=stem, max_bytes=MAX_FILENAME_BYTES - byte_length(suffix) - 1)
    if not stem.strip():
        return None

    return f"{_make_portable(stem=stem, suffix=suffix)}{suffix}"


@dataclass(frozen=True)
class CleanedName:
    """Hold what cleaning planned for a filename and how it got there.

    `words` are the words that cleaning kept, whatever case and separator the new stem has.
    """

    stem: str
    suffix: str
    separator: str
    date: PlannedDate | None
    removed_words: tuple[str, ...]
    words: NameWords


def clean_name(
    stem: str,
    suffix: str,
    *,
    config: Config,
    override_date: FoundDate | None,
    date_only: bool,
    fallback_date: Callable[[], FileDate] | None = None,
    override_source: DateSource = DateSource.OPTION,
    adds_date: bool = True,
) -> CleanedName:
    """Plan a cleaned filename without touching the disk, so callers can preview or apply it.

    Remove any date from the stem and add the chosen date back in the configured format. Unless
    `date_only` is set, normalize the words in between: strip special characters, split camelCase,
    drop stopwords, and transform and match case. Keep the original stem when cleaning would leave
    the name empty. Keep the name valid on Windows, macOS, and Linux: shorten the words to fit
    `MAX_FILENAME_BYTES`, drop characters and trailing dots or spaces that Windows refuses, and
    add an underscore to a reserved Windows device name such as `CON`. Keep the original name,
    with a warning, when the date and extension alone do not fit.

    Args:
        stem (str): The current stem, with any leading dot of a dotfile.
        suffix (str): The current suffix.
        config (Config): The settings that control each transformation.
        override_date (FoundDate | None): The date from `--date`, parsed with `parse_date_option`, or None to use the name's own date.
        date_only (bool): Add the date and make no other changes to the name beyond keeping it valid on every system.
        fallback_date (Callable[[], FileDate] | None, optional): Returns the date to use when neither `override_date` nor the name holds one, such as the file's metadata date or a file timestamp. Defaults to None, which adds no date in that case.
        override_source (DateSource, optional): Where `override_date` came from. Defaults to `--date`.
        adds_date (bool, optional): Whether to add a date. Pass False to only remove the one in the name.

    Returns:
        CleanedName: The planned stem and suffix, the separator used, the date added, the filler
            words removed, and the words kept.
    """
    is_dotfile: bool = stem.startswith(".")
    # A dotfile's leading dot is neither a word separator nor part of the words, so set it aside
    # and restore it once the rest of the name is built
    name_body: str = stem.removeprefix(".") if is_dotfile else stem

    filename_reading: _DateReading | None = _read_first_date(name_body, config=config)
    date_text: str = filename_reading.found.match if filename_reading else ""
    planned_date: PlannedDate | None = None
    if adds_date:
        planned_date = _plan_date(
            config=config,
            name_body=name_body,
            filename_reading=filename_reading,
            override_date=override_date,
            override_source=override_source,
            fallback_date=fallback_date,
        )
    new_date: str = planned_date.text if planned_date else ""

    # Guess before trimming the separators around the date, which are part of the name's style
    separator: str = (
        guess_separator(name_body.replace(date_text, "")).value
        if config.separator == Separator.IGNORE
        else config.separator.value
    )
    new_stem: str = (
        _remove_date_text(stem=name_body, date_text=date_text) if date_text else name_body
    )

    removed_words: tuple[str, ...] = ()
    if date_only:
        words = name_words(new_stem, config=config)
    else:
        tokens, removed_words, words = _clean_tokens(stem=new_stem, config=config)
        new_stem = join_tokens(tokens=tokens, case_style=config.transform_case, separator=separator)

    lowered_suffix: str = suffix.lower()
    new_suffix: str = ".jpg" if lowered_suffix == ".jpeg" else lowered_suffix

    # Shorten only the words, so the date and the extension always survive. The extra byte leaves
    # room for the underscore that `_make_portable` adds after a device name.
    reserved_bytes: int = byte_length(f"{new_suffix}{new_date}{separator if new_date else ''}")
    new_stem = truncate_to_bytes(
        text=new_stem, max_bytes=MAX_FILENAME_BYTES - reserved_bytes - int(is_dotfile) - 1
    )

    if new_date:
        new_stem = _add_date(
            stem=new_stem,
            new_date=new_date,
            separator=separator,
            insert_location=config.insert_location,
        )
        words = _with_date_words(words, new_date=new_date)
        pp.trace(display_text(f"CLEAN (add date): {new_stem}"))

    # A date format can write only characters that make no name, such as a slash or two dots
    if not _WINDOWS_INVALID_CHARACTERS.sub("", new_stem).strip(". "):
        new_stem = stem
        planned_date = None
        words = name_words(stem, config=config)
        pp.trace(display_text(f"CLEAN (empty name): keeping {stem}"))
    elif is_dotfile:
        new_stem = f".{new_stem}"
        pp.trace(display_text(f"CLEAN (add dotfile): {new_stem}"))

    new_stem = _make_portable(stem=new_stem, suffix=new_suffix)

    name: str = f"{stem}{suffix}"
    new_name: str = f"{new_stem}{new_suffix}"
    if byte_length(new_name) > MAX_FILENAME_BYTES:
        pp.warning(
            NAME_TOO_LONG_MESSAGE.format(name=display_text(name), max_bytes=MAX_FILENAME_BYTES)
        )
        return CleanedName(
            stem=stem,
            suffix=suffix,
            separator=separator,
            date=None,
            removed_words=(),
            words=name_words(stem, config=config),
        )

    if name != new_name:
        pp.trace(display_text(f"CLEAN (final): {name} -> {new_name}"))
    else:
        pp.trace(display_text(f"CLEAN (final): No changes to {name}"))

    return CleanedName(
        stem=new_stem,
        suffix=new_suffix,
        separator=separator,
        date=planned_date,
        removed_words=removed_words,
        words=words,
    )
