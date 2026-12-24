"""Shorten names, link them, and pick the symbols a terminal can print."""

import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from rich.cells import cell_len, split_graphemes
from rich.console import Console
from rich.style import Style
from rich.text import Text

from neatfile.utils.paths import shorten_home
from neatfile.utils.text import display_text

_REGIONAL_INDICATORS = range(0x1F1E6, 0x1F200)
_MOST_DAYS_SHOWN = 30
UNDER_A_MINUTE_AGO = "less than a minute ago"
# A log is read in an editor or a pager, so it may be wider than a terminal
MIN_LOG_WIDTH = 80

# Each color of a screen has one meaning, so a person learns where to look. The date in a name is
# also cyan, because a wrong one is easy to miss.
ACTIVE_STYLE = "cyan"
CHANGE_STYLE = "green"
ATTENTION_STYLE = "yellow"


def output_width(console: Console) -> int:
    """Say how many columns a report may use, so a log never has a name cut short.

    Args:
        console (Console): Where the report prints.

    Returns:
        int: The width of a terminal, and at least 80 columns for anything else.
    """
    return console.width if console.is_terminal else max(console.width, MIN_LOG_WIDTH)


def pad_cells(text: str, width: int, *, align_right: bool = False) -> str:
    """Pad text with spaces to `width` terminal cells, since a wide character takes two.

    Args:
        text (str): The text to pad.
        width (int): The terminal cells to fill.
        align_right (bool): Whether the spaces go before the text.

    Returns:
        str: The padded text, or `text` unchanged when it is wide enough.
    """
    padding = " " * max(width - cell_len(text), 0)
    return padding + text if align_right else text + padding


def _whole_characters(text: str) -> list[str]:
    """Split text into the characters a person sees, such as a letter with its accents or a flag."""
    characters: list[str] = []
    for start, end, _ in split_graphemes(text)[0]:
        part = text[start:end]
        # A flag is a pair of letters, and some vowel signs take a cell but belong to the letter before
        ends_flag = (
            ord(part[0]) in _REGIONAL_INDICATORS
            and bool(characters)
            and len(characters[-1]) == 1
            and ord(characters[-1]) in _REGIONAL_INDICATORS
        )
        if characters and (ends_flag or unicodedata.category(part[0]).startswith("M")):
            characters[-1] += part
        else:
            characters.append(part)
    return characters


def _take_cells(characters: Iterable[str], width: int) -> list[str]:
    """Return the longest run of first characters that takes at most `width` terminal cells."""
    taken: list[str] = []
    used = 0
    for character in characters:
        used += cell_len(character)
        if used > width:
            break
        taken.append(character)
    return taken


def _kept_ends(text: str, width: int, *, ellipsis: str) -> tuple[str, str]:
    """Return the start and end of a text that fit in `width` cells with the ellipsis between."""
    available = max(width - cell_len(ellipsis), 0)
    end_width = available // 2
    characters = _whole_characters(text)
    start = _take_cells(characters, available - end_width)
    end = _take_cells(reversed(characters), end_width)
    return "".join(start), "".join(reversed(end))


def fold_cells(text: str, width: int) -> list[str]:
    """Split text into lines of at most `width` terminal cells, so nothing is cut or wider.

    A character is never split, so a line may be one cell short when the next one is wide, and a
    line holds at least one character even when that is wider than `width`.

    Args:
        text (str): The text to split.
        width (int): The most terminal cells for a line.

    Returns:
        list[str]: The lines, one empty line for empty text.
    """
    lines: list[str] = []
    current = ""
    for character in _whole_characters(text):
        if current and cell_len(current) + cell_len(character) > width:
            lines.append(current)
            current = ""
        current += character
    return [*lines, current]


def shorten_middle(text: str, width: int, *, ellipsis: str = "…") -> str:
    """Cut the middle out of text that is too wide, so its start and its extension stay visible.

    Args:
        text (str): The text to shorten.
        width (int): The most terminal cells to use. A wide character takes two.
        ellipsis (str): What replaces the cut part.

    Returns:
        str: `text` unchanged when it fits, else its start and end around the ellipsis.
    """
    if cell_len(text) <= width:
        return text
    start, end = _kept_ends(text, width, ellipsis=ellipsis)
    return f"{start}{ellipsis[: max(width, 0)]}{end}"


def shorten_styled(text: Text, width: int, *, ellipsis: str = "…") -> Text:
    """Cut the middle out of styled text like `shorten_middle`, so a colored date keeps its color.

    Args:
        text (Text): The text to shorten.
        width (int): The most terminal cells to use. A wide character takes two.
        ellipsis (str): What replaces the cut part.

    Returns:
        Text: `text` unchanged when it fits, else its start and end around the ellipsis.
    """
    if text.cell_len <= width:
        return text
    start, end = _kept_ends(text.plain, width, ellipsis=ellipsis)
    return Text.assemble(
        text[: len(start)], ellipsis[: max(width, 0)], text[len(text) - len(end) :]
    )


def shorten_around(text: Text, place: int, width: int, *, ellipsis: str = "…") -> Text:
    """Cut the ends off styled text that is too wide, so the part around one place stays visible.

    Args:
        text (Text): The text to shorten.
        place (int): The index of the character to keep, such as the one at a cursor.
        width (int): The most terminal cells to use. A wide character takes two.
        ellipsis (str): What replaces each cut part.

    Returns:
        Text: `text` unchanged when it fits, else the characters around `place`.
    """
    if text.cell_len <= width:
        return text
    before, after = text[:place], text[place:]
    after_width = min(after.cell_len, max(width // 2, width - before.cell_len))
    before_width = width - after_width
    if after.cell_len > after_width:
        kept = _take_cells(_whole_characters(after.plain), after_width - cell_len(ellipsis))
        after = Text.assemble(after[: len("".join(kept))], ellipsis)
    if before.cell_len > before_width:
        kept = _take_cells(
            reversed(_whole_characters(before.plain)), before_width - cell_len(ellipsis)
        )
        before = Text.assemble(ellipsis, before[len(before) - len("".join(kept)) :])
    return Text.assemble(before, after)


def name_with_date(name: str, *, date_text: str) -> Text:
    """Color the date in a filename, because a wrong date is easy to miss.

    Args:
        name (str): The filename.
        date_text (str): The date as written in the name, or an empty string. A name a person
            edited may not hold it, and then nothing is colored.

    Returns:
        Text: The name, safe to print.
    """
    shown = Text(display_text(name))
    place = 0 if name.startswith(date_text) else name.rfind(date_text)
    if not date_text or place < 0:
        return shown
    end = place + len(date_text)
    return Text.assemble(shown[:place], (shown.plain[place:end], "cyan"), shown[end:])


def describe_age(ran_at: datetime, *, now: datetime) -> str:
    """Say how long ago a run was, or on which day when the age is hard to picture.

    Args:
        ran_at (datetime): When the run happened.
        now (datetime): The current time.

    Returns:
        str: Such as `3 hours ago` or `2026-10-04`.
    """
    age = now - ran_at
    if age < timedelta(minutes=1):
        return UNDER_A_MINUTE_AGO
    if age.days > _MOST_DAYS_SHOWN:
        return f"{ran_at.astimezone():%Y-%m-%d}"
    unit, length = "minute", timedelta(minutes=1)
    if age >= timedelta(days=1):
        unit, length = "day", timedelta(days=1)
    elif age >= timedelta(hours=1):
        unit, length = "hour", timedelta(hours=1)
    count = age // length
    return f"{count} {unit}{'' if count == 1 else 's'} ago"


def problem_text(problem: str) -> Text:
    """Return a problem as every part of a screen shows it, safe to print.

    Args:
        problem (str): What is wrong, on one or more lines.

    Returns:
        Text: The problem, with the home folder shortened.
    """
    lines = (display_text(shorten_home(line)) for line in problem.splitlines())
    return Text("\n".join(lines), style="red", overflow="fold")


def linked(text: str, path: Path, style: str = "") -> Text:
    """Build text that opens a file or folder when clicked in a terminal that supports links.

    Args:
        text (str): The text to show. Unsafe characters are replaced.
        path (Path): The absolute path to open.
        style (str): A Rich style to apply along with the link.

    Returns:
        Text: The linked text.
    """
    return Text(display_text(text), style=Style.parse(style) + Style(link=path.as_uri()))


def linked_lines(text: str, path: Path, *, width: int, style: str = "") -> list[Text]:
    """Fold text into lines that are all one link, so a long name still opens its file or folder.

    Args:
        text (str): The text to show. Unsafe characters are replaced.
        path (Path): The absolute path to open.
        width (int): The most terminal cells for a line.
        style (str): A Rich style to apply along with the link.

    Returns:
        list[Text]: The lines. They share one link, which a terminal treats as one.
    """
    link_style = Style.parse(style) + Style(link=path.as_uri())
    lines: list[Text] = []
    for line in fold_cells(display_text(text), width):
        # A span instead of a base style, so text appended to the line is not part of the link
        shown = Text(line)
        shown.stylize(link_style)
        lines.append(shown)
    return lines


@dataclass(frozen=True)
class Symbols:
    """Hold the symbols output uses, so a terminal without Unicode can get plain ones."""

    success: str
    attention: str
    failure: str
    old_name: str
    ellipsis: str
    divider: str
    open_quote: str
    close_quote: str
    selected: str
    included: str
    excluded: str
    bar_filled: str
    bar_empty: str
    previous_value: str
    next_value: str


UNICODE_SYMBOLS = Symbols(
    success="✓",
    attention="!",
    failure="✗",
    old_name="←",
    ellipsis="…",
    divider="·",
    open_quote="“",
    close_quote="”",
    selected="›",  # noqa: RUF001
    included="●",
    excluded="○",
    bar_filled="━",
    bar_empty="─",
    previous_value="‹",  # noqa: RUF001
    next_value="›",  # noqa: RUF001
)
ASCII_SYMBOLS = Symbols(
    success="+",
    attention="!",
    failure="x",
    old_name="<-",
    ellipsis="...",
    divider="-",
    open_quote='"',
    close_quote='"',
    selected=">",
    included="*",
    excluded="o",
    bar_filled="=",
    bar_empty="-",
    previous_value="<",
    next_value=">",
)


def symbols_for(console: Console) -> Symbols:
    """Pick the symbols a console can print, by the same rule Rich uses for tree lines.

    Args:
        console (Console): The console the symbols print to.

    Returns:
        Symbols: The Unicode set for a UTF encoding, else the ASCII set.
    """
    return ASCII_SYMBOLS if console.options.ascii_only else UNICODE_SYMBOLS


def bar(filled: int, width: int, *, symbols: Symbols) -> Text:
    """Draw a bar that shows a share, such as progress or how well a folder matches.

    Args:
        filled (int): How many cells to fill, from 0 to `width`.
        width (int): How many cells the bar takes.
        symbols (Symbols): The symbols the console can print.

    Returns:
        Text: The filled cells in green, then the empty cells dimmed.
    """
    return Text.assemble(
        (symbols.bar_filled * filled, "green"),
        (symbols.bar_empty * (width - filled), "dim"),
    )
