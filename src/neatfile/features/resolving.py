"""Turn plans and decisions into final destinations, numbering names that would clash."""

import functools
import re
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path

from neatfile.constants import SEPARATOR_CHARACTERS
from neatfile.models import Decision, FilePlan, ResolvedFile
from neatfile.models.file import split_extension
from neatfile.utils.paths import comparison_key, is_case_only_rename, path_exists
from neatfile.utils.strings import byte_length, truncate_to_bytes

from .cleaning import MAX_FILENAME_BYTES

# Name clashes are numbered from 2, because the first file keeps the plain name
FIRST_CLASH_NUMBER = 2
_DATE_ONLY_NAME_WORD = "copy"


@functools.lru_cache(maxsize=16384)
def numbered_name(name: str, number: int, *, separator: str, date_text: str) -> str:
    """Add a number to a filename so it differs from the name another file holds.

    The number goes before the extension, and before the date when the name ends with one, so the
    date stays at the end. A name that is only the date gets a word so the number has a stem. The
    words are shortened when needed so the number, date, and extension always stay.

    Args:
        name (str): The filename, with its extension.
        number (int): The number to add.
        separator (str): The word separator to put before the number, which may be empty.
        date_text (str): The date as written in the planned name, or an empty string. A name the
            user edited may not hold it, and then the number goes at the end of the stem.

    Returns:
        str: The numbered filename, at most `MAX_FILENAME_BYTES` long.
    """
    stem, extension = split_extension(name)
    # A date needs a separator on both sides to stay readable
    date_separator = separator or "_"
    separators = "".join(SEPARATOR_CHARACTERS)
    prefix = ""
    words = stem
    tail = f"{separator}{number}{extension}"

    if date_text and stem == date_text:
        prefix = f"{stem}{date_separator}"
        words = _DATE_ONLY_NAME_WORD
        tail = f"{date_separator}{number}{extension}"
    elif date_text and stem.endswith(date_text) and stem[: -len(date_text)].strip(separators):
        words = stem[: -len(date_text)].rstrip(separators)
        tail = f"{date_separator}{number}{date_separator}{date_text}{extension}"
    elif date_text and stem.startswith(date_text):
        prefix = date_text
        words = stem[len(date_text) :]

    budget = MAX_FILENAME_BYTES - byte_length(prefix) - byte_length(tail)
    return f"{prefix}{truncate_to_bytes(text=words, max_bytes=budget)}{tail}"


def holds_other_file(path: Path, *, source: Path, exists: Callable[[Path], bool]) -> bool:
    """Report whether `path` holds a file other than `source`.

    Args:
        path (Path): The path to check.
        source (Path): The file that would move there.
        exists (Callable[[Path], bool]): Reports whether a path exists.

    Returns:
        bool: True when the path exists and is not the file itself. A path that cannot be checked
            counts as free, because the move itself then fails and is reported.
    """
    try:
        if path == source or not exists(path):
            return False
    except OSError:
        return False
    if comparison_key(path) != comparison_key(source):
        return True

    # On a case-sensitive or normalization-sensitive disk the two spellings can be different
    # files, and an unreadable source cannot be shown to be the same file, so it counts as other
    try:
        return not is_case_only_rename(source, path)
    except OSError:
        return True


def _own_number(
    source: Path, *, folder: Path, build: Callable[[int], str], below: int
) -> int | None:
    """Find the number that makes the wanted name equal `source`, when it is below `below`.

    Args:
        source (Path): The file's current path.
        folder (Path): The folder the file is going to.
        build (Callable[[int], str]): Returns the wanted name with a number added.
        below (int): Numbers from this one up are not searched.

    Returns:
        int | None: The smallest such number, or None when `source` is not a numbered form.
    """
    if source.parent != folder:
        return None
    # With an empty separator the number can be only the end of a digit run, as in `img12` for `img1` and 2
    max_digits = len(str(below))
    candidates = sorted(
        {
            int(run[start:stop])
            for run in re.findall(r"\d+", source.name)
            for start in range(len(run))
            for stop in range(start + 1, min(len(run), start + max_digits) + 1)
        }
    )
    source_key = comparison_key(Path(source.name))
    return next(
        (
            number
            for number in candidates
            if FIRST_CLASH_NUMBER <= number < below
            and comparison_key(Path(build(number))) == source_key
        ),
        None,
    )


def _effective_folder(folder: Path, *, source: Path) -> Path:
    """Pick the spelling of a destination folder, so a file in that folder never seems to move.

    Args:
        folder (Path): The folder a file is planned to go to.
        source (Path): The file's current path.

    Returns:
        Path: The file's own folder when `folder` is the same folder on disk, spelled in another
            case or Unicode form. Otherwise `folder`. The disk is checked only when the folders
            differ and their comparison keys are equal.
    """
    if not comparison_key(source).startswith(comparison_key(folder)):
        # Cheaper than building the parent path, which adds up over a large run
        return folder
    own_folder = source.parent
    if folder == own_folder or comparison_key(folder) != comparison_key(own_folder):
        return folder
    try:
        return own_folder if folder.samefile(own_folder) else folder
    except OSError:
        return folder


@functools.lru_cache(maxsize=16384)
def _path_and_key(folder: Path, name: str) -> tuple[Path, str]:
    """Return a file's path with its comparison key, kept because each review change asks again."""
    path = folder / name
    return path, comparison_key(path)


class _TakenNames:
    """Track which paths other files hold or will get, compared the way a disk may compare them."""

    def __init__(self, source_keys: Sequence[str]) -> None:
        self._source_counts = Counter(source_keys)
        self._claimed: set[str] = set()

    def claim(self, key: str) -> None:
        """Record that a file ends up at a path."""
        self._claimed.add(key)

    def is_taken(self, key: str, *, source_key: str) -> bool:
        """Report whether a file other than the one at `source_key` has or gets a path."""
        own_copies = 1 if key == source_key else 0
        return key in self._claimed or self._source_counts[key] - own_copies > 0


def _numbered_path(
    plan: FilePlan,
    name: str,
    *,
    folder: Path,
    source_key: str,
    taken: _TakenNames,
    next_number: dict[tuple[str, str, str], int],
    exists: Callable[[Path], bool],
) -> tuple[Path, str]:
    """Find the first numbered form of a taken name that is free.

    Args:
        plan (FilePlan): The plan of the file to number.
        name (str): The name another file holds.
        folder (Path): The folder the file is going to.
        source_key (str): The comparison key of the file's current path.
        taken (_TakenNames): The paths of the other files.
        next_number (dict[tuple[str, str, str], int]): The first number not yet refused for each
            name. Updated with the number found.
        exists (Callable[[Path], bool]): Reports whether a path exists.

    Returns:
        tuple[Path, str]: The path, and its comparison key.
    """

    def build(number: int) -> str:
        return numbered_name(name, number, separator=plan.separator, date_text=plan.date_text)

    memo_key = (_path_and_key(folder, name)[1], plan.separator, plan.date_text)
    number = next_number.get(memo_key, FIRST_CLASH_NUMBER)
    if source_key.startswith(comparison_key(folder)):
        own = _own_number(plan.source, folder=folder, build=build, below=number)
        # The name with this number has the same key as the source
        if own is not None and not taken.is_taken(source_key, source_key=source_key):
            return folder / build(own), source_key

    while True:
        path, key = _path_and_key(folder, build(number))
        number += 1
        if not taken.is_taken(key, source_key=source_key) and not holds_other_file(
            path, source=plan.source, exists=exists
        ):
            next_number[memo_key] = number
            return path, key


def _keeps_result(
    result: ResolvedFile, decision: Decision, *, source_key: str, taken: _TakenNames
) -> bool:
    """Report whether an earlier result is sure to be the result again.

    A file that got a number may get another one now, so only a file that is left, or got the name
    it wanted, can keep its result.
    """
    if result.decision is not decision:
        return False
    return decision.left is not None or (
        result.destination.name == decision.name
        and not taken.is_taken(comparison_key(result.destination), source_key=source_key)
    )


def resolve_files(
    plans: Sequence[FilePlan],
    decisions: Sequence[Decision],
    *,
    exists: Callable[[Path], bool] = path_exists,
    previous: Sequence[ResolvedFile] = (),
) -> tuple[ResolvedFile, ...]:
    """Settle where every file goes, adding numbers to names that would clash.

    Files are handled in list order, so the first file keeps a plain name. A file's source is a
    taken name for every other file, including files that are left or unchanged, but never for
    itself. A file that is left or unchanged is never numbered and costs no disk access.

    Args:
        plans (Sequence[FilePlan]): What was planned for each file.
        decisions (Sequence[Decision]): The decision for each file, in the same order.
        exists (Callable[[Path], bool]): Reports whether a path exists on disk.
        previous (Sequence[ResolvedFile]): An earlier result for the same plans, to make a small
            change to a large run fast. A file with the same decision and a name that is still
            free keeps its result, without another disk check.

    Returns:
        tuple[ResolvedFile, ...]: One resolved file per plan, in the same order.

    Raises:
        ValueError: If `plans` and `decisions` differ in length.
    """
    if len(plans) != len(decisions):
        msg = (
            f"Expected one decision per plan, got {len(decisions)} decisions for {len(plans)} plans"
        )
        raise ValueError(msg)
    if previous and len(previous) != len(plans):
        msg = f"Expected one previous result per plan, got {len(previous)} for {len(plans)} plans"
        raise ValueError(msg)

    source_keys = [comparison_key(plan.source) for plan in plans]
    taken = _TakenNames(source_keys)
    # Claims only grow, so a number that was refused once stays refused for the same name
    next_number: dict[tuple[str, str, str], int] = {}
    resolved: list[ResolvedFile] = []

    for place, (plan, decision, source_key) in enumerate(
        zip(plans, decisions, source_keys, strict=True)
    ):
        if previous and _keeps_result(
            previous[place], decision, source_key=source_key, taken=taken
        ):
            taken.claim(comparison_key(previous[place].destination))
            resolved.append(previous[place])
            continue

        source = plan.source
        numbered_from: str | None = None
        replaces_existing = False
        if decision.left is not None:
            destination, key = source, source_key
        else:
            folder = _effective_folder(decision.folder, source=source)
            destination, key = _path_and_key(folder, decision.name)
            is_unchanged = key == source_key and destination == source
            if not is_unchanged and taken.is_taken(key, source_key=source_key):
                destination, key = _numbered_path(
                    plan,
                    decision.name,
                    folder=folder,
                    source_key=source_key,
                    taken=taken,
                    next_number=next_number,
                    exists=exists,
                )
                numbered_from = None if destination == source else decision.name
            else:
                replaces_existing = holds_other_file(destination, source=source, exists=exists)
        taken.claim(key)
        resolved.append(
            ResolvedFile(
                plan=plan,
                decision=decision,
                destination=destination,
                numbered_from=numbered_from,
                replaces_existing=replaces_existing,
            )
        )

    return tuple(resolved)
