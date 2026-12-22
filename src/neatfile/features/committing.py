"""Commit changes to files."""

import errno
import os
import secrets
import shutil
import stat
import sys
from collections.abc import Sequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

from neatfile.utils.interrupts import (
    second_interrupt_raises,
    stop_after_current_file,
)
from neatfile.utils.paths import path_exists

PARTIAL_MOVE_MESSAGE = "Copied {source} to {destination}, but cannot delete the original: {error}. The copy is complete."
FAILED_MOVE_AFTER_BACKUP_MESSAGE = "Cannot move {source} to {destination}: {error}"
BACKUP_LOCATION_MESSAGE = "The earlier file at {destination} was backed up to {backup}."
HARD_LINK_MOVE_MESSAGE = "Cannot move {source} to {destination}: they are hard links to the same file, and moving would leave both names in place"
SOURCE_INSIDE_DESTINATION_MESSAGE = "Cannot move {source} to {destination}: the destination is a folder that holds the source, and replacing the folder would delete it"
DESTINATION_NOT_A_FILE_MESSAGE = "Cannot move {source} to {destination}: the destination is a symbolic link, or a folder that would be deleted without a backup"

OTHER_FILES_MESSAGE = ", and {count} more"
COPY_FAILED_MESSAGE = "Cannot copy {path}: {reason}{others}"
NOT_A_FILE_MESSAGE = "Cannot copy {path}: it is a link to a folder, or not a regular file"
ORIGINAL_NOT_DELETED_MESSAGE = (
    "Cannot move {source} to {destination}: the original cannot be deleted: {error}"
)
NOT_PUT_BACK_MESSAGE = "{error}. The earlier file at {path} could not be put back: {restore_error}"
COPY_LEFT_BEHIND_MESSAGE = "{error}. A copy that is not needed stays at {path}: {delete_error}"
_INTERRUPTED_REASON = "stopped by Ctrl-C"
# Ctrl-C can end a copy only between two chunks
COPY_CHUNK_BYTES = 4 * 1024 * 1024


def with_backup_location(message: str, *, destination: Path, backup: Path | None) -> str:
    """Append where the replaced file was backed up, so an error never hides the backup.

    Args:
        message (str): The error message.
        destination (Path): The path the backed-up file was replaced at.
        backup (Path | None): The backup, or None when nothing was backed up.

    Returns:
        str: `message`, followed by the backup location when there is one.
    """
    if backup is None:
        return message
    location = BACKUP_LOCATION_MESSAGE.format(destination=destination, backup=backup)
    return f"{message.rstrip('.')}. {location}"


class MoveError(OSError):
    """Raise when a move fails after it changed the disk, so the error names every file it left behind."""

    def __init__(
        self, message: str, *, source: Path, destination: Path, backup: Path | None
    ) -> None:
        super().__init__(
            with_backup_location(message=message, destination=destination, backup=backup)
        )
        self.source = source
        self.destination = destination
        self.backup = backup


# Errors from a rename that a copy can still complete: the paths are on different filesystems,
# or the filesystem does not support renaming
_COPY_FALLBACK_ERRNOS: frozenset[int] = frozenset(
    {errno.EXDEV, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS}
)


# The flags that stop anyone from changing or deleting a file, where the system has them
_LOCKED_FLAGS = getattr(stat, "UF_IMMUTABLE", 0) | getattr(stat, "UF_APPEND", 0)


def _is_folder(path: Path) -> bool:
    """Report whether `path` is a real folder, so a symbolic link to a folder is never treated as one."""
    return path.is_dir() and not path.is_symlink()


def _delete(path: Path) -> None:
    """Delete a file, a symbolic link, or a folder with everything in it, despite Ctrl-C.

    Call this only when a complete copy of the content exists at a path the user knows or is told.
    """
    try:
        _delete_once(path)
    except KeyboardInterrupt as interruption:
        # Half a folder looks like a whole one
        if os.path.lexists(path):
            _delete_once(path)
        stop_after_current_file(interruption)


def _delete_once(path: Path) -> None:
    if _is_folder(path):
        shutil.rmtree(path)
    else:
        path.unlink()


def _unique_id() -> str:
    """Return the current time and a random number, for a name that no file has yet."""
    return f"{datetime.now(UTC):%Y%m%dT%H%M%S}-{secrets.randbelow(10**7):07d}"


def system_reason(error: OSError) -> str:
    """Describe an operating system error in words for the person running neatfile.

    Args:
        error (OSError): The error.

    Returns:
        str: The lower-case system message, or the whole text when the error has none.
    """
    return error.strerror.lower() if error.strerror else str(error)


def _describe_copy_errors(errors: Sequence[tuple[Path, OSError]]) -> str:
    """Say in one sentence which files stopped the copy of a folder.

    Args:
        errors (Sequence[tuple[Path, OSError]]): Each file that failed, and why.

    Returns:
        str: The first file and its reason, and how many more failed.
    """
    path, error = errors[0]
    reason = system_reason(error)
    others = OTHER_FILES_MESSAGE.format(count=len(errors) - 1) if len(errors) > 1 else ""
    return COPY_FAILED_MESSAGE.format(path=path, reason=reason, others=others)


def _reason(error: BaseException) -> str:
    """Return the text of an error, which is empty for Ctrl-C."""
    return str(error) or _INTERRUPTED_REASON


def _file_state(path: Path) -> tuple[int, int, int, int, int] | None:
    """Describe a regular file, so two equal results mean that nobody moved or wrote it.

    A copy keeps the modification date and can reuse the inode of a deleted file, so only the time
    of the last status change, which no program can set, tells such files apart.

    Returns:
        tuple[int, int, int, int, int] | None: The device, inode, size, modification time, and time
            of the last status change. None for a folder, for nothing, and when the answer is
            unknown.
    """
    try:
        status = path.stat()
    except OSError:
        return None
    if not stat.S_ISREG(status.st_mode):
        return None
    return (
        status.st_dev,
        status.st_ino,
        status.st_size,
        status.st_mtime_ns,
        status.st_ctime_ns,
    )


def _set_dates(path: Path, status: os.stat_result) -> None:
    """Give a copy the access and modification dates of its original, where the filesystem allows it.

    Args:
        path (Path): The copy.
        status (os.stat_result): The state of the original from before the copy read it.
    """
    # A move or a backup must not fail for a date
    with suppress(OSError):
        os.utime(path, ns=(status.st_atime_ns, status.st_mtime_ns))


def _copy_file(source: Path, destination: Path) -> None:
    """Copy the content, permissions, and dates of a file in chunks.

    `shutil.copy` can copy a whole file in one system call, and Ctrl-C waits until that ends.

    Raises:
        shutil.SpecialFileError: If the source is a named pipe, where reading would wait forever.
    """
    status = source.stat()
    if stat.S_ISFIFO(status.st_mode):
        msg = f"`{source}` is a named pipe"
        raise shutil.SpecialFileError(msg)
    with source.open("rb") as reader, destination.open("wb") as writer:
        shutil.copyfileobj(reader, writer, COPY_CHUNK_BYTES)
    shutil.copymode(source, destination)
    _set_dates(destination, status)


def _copy_status(source: Path, destination: Path, *, follow_symlinks: bool = True) -> None:
    """Copy permissions, dates, extended attributes, and flags, but leave the copy unlocked.

    A locked copy could not be deleted when the move fails. A locked original fails the move
    anyway, because it cannot be deleted once it is copied.

    Raises:
        OSError: If a part of the status cannot be set.
    """
    shutil.copystat(source, destination, follow_symlinks=follow_symlinks)
    status = destination.stat(follow_symlinks=follow_symlinks)
    flags = getattr(status, "st_flags", 0)
    # Only macOS and the BSDs have file flags; the check also tells the type checker so
    if sys.platform != "linux" and sys.platform != "win32" and flags & _LOCKED_FLAGS:
        os.chflags(destination, flags & ~_LOCKED_FLAGS, follow_symlinks=follow_symlinks)


def _copy_link(source: Path, destination: Path) -> None:
    """Copy a symbolic link as a link, as `mv` does, without reading what it points to."""
    status = source.lstat()
    destination.symlink_to(source.readlink())
    # A link's own dates and permissions are kept only where the system can set them
    with suppress(OSError, NotImplementedError):
        _copy_status(source, destination, follow_symlinks=False)
        os.utime(destination, ns=(status.st_atime_ns, status.st_mtime_ns), follow_symlinks=False)


def _copy_folder(source: Path, destination: Path) -> list[tuple[Path, OSError]]:
    """Copy a folder and everything in it, and go on after a file that fails.

    A link is copied as a link. Following a link to the folder itself or to a folder above it
    would copy the tree again at each level until the disk is full. `shutil.copytree` also fails
    where the dates of a folder cannot be set.

    Returns:
        list[tuple[Path, OSError]]: Each file that failed, and why.
    """
    status = source.stat()
    failures: list[tuple[Path, OSError]] = []
    destination.mkdir()
    for entry in source.iterdir():
        target = destination / entry.name
        try:
            if entry.is_symlink():
                _copy_link(entry, target)
            elif entry.is_dir():
                failures.extend(_copy_folder(entry, target))
            else:
                _copy_file(entry, target)
        except OSError as error:
            failures.append((entry, error))
    # Last, because a read-only folder takes no files, and each new file changes the date
    shutil.copymode(source, destination)
    with suppress(OSError):
        _copy_status(source, destination)
    _set_dates(destination, status)
    return failures


def _copy(source: Path, destination: Path) -> None:
    """Copy a file, or a folder to a path where nothing is.

    Raises:
        OSError: If the copy fails.
    """
    if not _is_folder(source):
        _copy_file(source, destination)
        return
    if failures := _copy_folder(source, destination):
        raise OSError(_describe_copy_errors(failures))


def _copy_to_free_path(source: Path, destination: Path) -> None:
    """Copy a file or folder to a path where nothing is, and leave nothing there when that fails.

    Raises:
        OSError: If the copy fails, or what it left cannot be deleted.
    """
    try:
        with second_interrupt_raises():
            _copy(source=source, destination=destination)
    except BaseException as error:
        try:
            _delete_copy(destination)
        except OSError as delete_error:
            msg = COPY_LEFT_BEHIND_MESSAGE.format(
                error=_reason(error), path=destination, delete_error=delete_error
            )
            raise OSError(msg) from error
        raise


def _delete_copy(copy: Path) -> None:
    """Delete a copy whose original is complete, if it exists.

    Raises:
        OSError: If it cannot be deleted.
    """
    if not path_exists(copy):
        return
    if _is_folder(copy):
        # A copied folder is as read-only as its original, which would stop the deletion
        for folder, _, _ in copy.walk():
            folder.chmod(stat.S_IRWXU)
    _delete(copy)


def _rename(source: Path, destination: Path) -> None:
    """Rename a file or folder, and never report a finished rename as interrupted.

    Raises:
        OSError: If the rename fails. Nothing has changed.
    """
    try:
        source.replace(destination)
    except KeyboardInterrupt as interruption:
        if path_exists(source) or not path_exists(destination):
            raise
        stop_after_current_file(interruption)


def _rename_over(source: Path, destination: Path, *, backup: Path) -> bool:
    """Put a file or folder at a path with renames alone, and move a folder there to its backup.

    Args:
        source (Path): The file or folder to move.
        destination (Path): The path it moves to. A file here is replaced in one step.
        backup (Path): A free path in the same folder as `destination`.

    Returns:
        bool: True when `source` was renamed. False when only a copy can move it, and nothing has
            changed.

    Raises:
        OSError: If a rename fails for a reason a copy cannot get around, or the folder cannot be
            put back.
    """
    try:
        # A rename replaces a file, but not a folder
        if _is_folder(destination):
            _rename(source=destination, destination=backup)
        _rename(source=source, destination=destination)
    except BaseException as error:
        if path_exists(backup) and not path_exists(destination):
            _put_back(backup, destination=destination, error=error)
        if isinstance(error, OSError) and error.errno in _COPY_FALLBACK_ERRNOS:
            return False
        raise
    return True


def _put_back(backup: Path, *, destination: Path, error: BaseException) -> None:
    """Rename a folder back after nothing could take its place.

    Raises:
        OSError: If that fails. The caller names the backup, which holds the folder.
    """
    try:
        _rename(source=backup, destination=destination)
    except OSError as restore_error:
        msg = NOT_PUT_BACK_MESSAGE.format(
            error=_reason(error), path=destination, restore_error=restore_error
        )
        raise OSError(msg) from error


def _copy_back(backup: Path, *, destination: Path) -> None:
    """Replace an unneeded copy with the backup where nothing can be renamed, and leave no partial file.

    Raises:
        OSError: If that fails. The backup is still complete.
    """
    _delete_copy(destination)
    try:
        _copy(source=backup, destination=destination)
    except KeyboardInterrupt as interruption:
        # Nothing is at the destination yet, so start again instead of stopping here
        _delete_copy(destination)
        _copy(source=backup, destination=destination)
        stop_after_current_file(interruption)
    except OSError:
        _delete_copy(destination)
        raise


def _take_back(destination: Path, *, backup: Path) -> None:
    """Undo a copy whose original is still complete, and put back what it replaced.

    Args:
        destination (Path): The copy, always a file.
        backup (Path): The complete backup of what was there, or a free path when nothing was.

    Raises:
        OSError: If that fails. The copy or nothing is at `destination`, and the backup is complete.
    """
    if not path_exists(backup):
        _delete_copy(destination)
        return
    if _is_folder(backup):
        # A rename cannot replace a file with a folder
        _delete_copy(destination)
    try:
        _rename(source=backup, destination=destination)
    except OSError as error:
        if error.errno not in _COPY_FALLBACK_ERRNOS:
            raise
        _copy_back(backup, destination=destination)
        _delete_copy(backup)


def _copy_over(source: Path, destination: Path, *, backup: Path) -> None:
    """Replace what is at a path where nothing can be renamed, after saving it to its backup.

    Args:
        source (Path): The file or folder to copy.
        destination (Path): The path the copy goes to.
        backup (Path): The complete backup of what is there, or a free path for it.

    Raises:
        OSError: If the copy fails. What was at `destination` is there again, or in the backup.
    """
    if not path_exists(destination):
        _copy_to_free_path(source=source, destination=destination)
        return
    is_backed_up = path_exists(backup)
    if not is_backed_up:
        _copy_to_free_path(source=destination, destination=backup)
    try:
        _delete(destination)
        _copy_to_free_path(source=source, destination=destination)
    except BaseException as error:
        try:
            _copy_back(backup, destination=destination)
        except OSError as restore_error:
            msg = NOT_PUT_BACK_MESSAGE.format(
                error=_reason(error), path=destination, restore_error=restore_error
            )
            raise OSError(msg) from error
        if not is_backed_up:
            # The caller reports a backup that stays
            with suppress(OSError):
                _delete_copy(backup)
        raise


def _copy_to(source: Path, destination: Path, *, backup: Path) -> None:
    """Copy a file or folder to `destination`, replacing what is there, for moves a rename cannot make.

    The standard library copies here because `nclutils.fs` loads prompt_toolkit, which would slow
    every run that replaces a file.

    Args:
        source (Path): The file or folder to copy. A symbolic link to a file is copied as that file.
        destination (Path): Where the copy goes. What is there stays when the copy fails.
        backup (Path): The complete backup of what is at `destination`, or a free path for it.

    Raises:
        OSError: If the source is neither a file nor a folder, or the copy fails.
        ValueError: If a folder would be copied into itself.
    """
    if _is_folder(source):
        if destination.resolve().is_relative_to(source.resolve()):
            msg = f"Cannot copy {source} to {destination}: the destination is inside the folder"
            raise ValueError(msg)
    elif not stat.S_ISREG(source.stat().st_mode):
        raise OSError(NOT_A_FILE_MESSAGE.format(path=source))

    # The slow part ends here, before anything at the destination changes
    incoming = destination.with_name(f".neatfile-{_unique_id()}")
    _copy_to_free_path(source=source, destination=incoming)
    try:
        # Without it, the copy could not be taken back when the source cannot be deleted
        if _file_state(destination) is not None and not path_exists(backup):
            _copy_to_free_path(source=destination, destination=backup)
        renamed = _rename_over(source=incoming, destination=destination, backup=backup)
        if not renamed:
            _copy_over(source=source, destination=destination, backup=backup)
    finally:
        # The source is still complete
        _delete_copy(incoming)


def _delete_original(
    source: Path,
    *,
    source_state: tuple[int, int, int, int, int] | None,
    destination: Path,
    backup: Path,
) -> None:
    """Delete a source that was copied, or take the copy back when a file cannot be deleted.

    Args:
        source (Path): The file or folder that was copied.
        source_state (tuple[int, int, int, int, int] | None): The state of the file before the copy.
        destination (Path): The complete copy.
        backup (Path): The complete backup of what the copy replaced, or a free path.

    Raises:
        MoveError: If a folder, which may be partly deleted, or the copy has to stay.
        OSError: If the source cannot be deleted. Both paths are as they were before the move.
    """
    try:
        _delete(source)
    except OSError as error:
        is_complete = source_state is not None and _file_state(source) == source_state
        message = PARTIAL_MOVE_MESSAGE
        if is_complete:
            try:
                _take_back(destination, backup=backup)
            except OSError as restore_error:
                if not path_exists(destination):
                    message = NOT_PUT_BACK_MESSAGE.format(
                        error=error, path=destination, restore_error=restore_error
                    )
            else:
                msg = ORIGINAL_NOT_DELETED_MESSAGE.format(
                    source=source, destination=destination, error=error
                )
                raise OSError(msg) from error
        raise MoveError(
            message.format(source=source, destination=destination, error=error),
            source=source,
            destination=destination,
            backup=backup if path_exists(backup) else None,
        ) from error


def _can_rename(source: Path) -> bool:
    """Report whether to try a rename, which is atomic, keeps metadata, and costs nothing for a large file.

    A symbolic link is copied as the file it points to, so moving the link itself would change what
    lands at the destination.
    """
    return not source.is_symlink() and (source.is_file() or source.is_dir())


def _refuse_unsafe_destination(source: Path, destination: Path, *, keep_backup: bool) -> None:
    """Stop a move that would write through a link or delete a folder it must not, before any change.

    Args:
        source (Path): The file or folder to move.
        destination (Path): The path the source moves to.
        keep_backup (bool): Whether a folder at `destination` is backed up before it is replaced.

    Raises:
        FileExistsError: If `destination` is a symbolic link, a folder that `keep_backup` is False
            for, or a folder that holds `source`.
    """
    if destination.is_symlink() or (destination.is_dir() and not keep_backup):
        msg = DESTINATION_NOT_A_FILE_MESSAGE.format(source=source, destination=destination)
        raise FileExistsError(msg)

    if _is_folder(destination) and source.is_relative_to(destination):
        msg = SOURCE_INSIDE_DESTINATION_MESSAGE.format(source=source, destination=destination)
        raise FileExistsError(msg)


def _rename_same_file(source: Path, *, destination: Path) -> None:
    """Change only the letter case of a name.

    Raises:
        shutil.SameFileError: If the paths are hard links to one file.
    """
    source.rename(destination)
    # Renaming between two hard links of one file is a no-op. Compare the listed names,
    # because `exists()` cannot tell `Report.PDF` from `Report.pdf` on a case-insensitive disk.
    if source.name in {path.name for path in source.parent.iterdir()}:
        msg = HARD_LINK_MOVE_MESSAGE.format(source=source, destination=destination)
        raise shutil.SameFileError(msg)


def move_file(source: Path, destination: Path, *, keep_backup: bool) -> Path | None:
    """Move one file to a new path, optionally backing up a file it would replace.

    Works for any two paths so undo can move a file back the same way it was moved, and for a
    folder so undo can return a folder backup. Rename the source when both paths are on the same
    filesystem, else copy it and delete the original.

    What is at both paths survives any error and Ctrl-C. A second Ctrl-C ends a copy, which leaves
    both paths as they were, and waits in every other step.

    Args:
        source: The file or folder to move.
        destination: The path the source moves to.
        keep_backup: Back up a different file that already exists at `destination` before replacing it.

    Returns:
        Path | None: The backup of the replaced file, or None when nothing was backed up. Without
            `keep_backup`, a copy of the replaced file that could not be deleted.

    Raises:
        MoveError: If the move failed and a backup had to stay, or a folder was copied but the
            original could not be deleted.
        OSError: If the source cannot be renamed, copied, backed up, or deleted. Nothing changed.
        ValueError: If a folder would be copied into a folder inside it.
        FileExistsError: If `destination` is a symbolic link, which copying would write through, a
            folder that `keep_backup` is False for, which copying would delete, or a folder that
            holds `source`.
        shutil.SameFileError: If `source` and `destination` are hard links to the same file.
    """
    _refuse_unsafe_destination(source=source, destination=destination, keep_backup=keep_backup)

    # On a case-insensitive filesystem a case-only rename resolves to the same file, which
    # a copy refuses. Renaming in place is safe there because nothing else is overwritten.
    if path_exists(destination) and source.samefile(destination):
        _rename_same_file(source, destination=destination)
        return None

    destination.parent.mkdir(parents=True, exist_ok=True)
    backup = destination.with_name(f"{destination.name}.{_unique_id()}.bak")
    source_state = _file_state(source)
    destination_state = _file_state(destination)

    try:
        # A folder is renamed to its backup later, just before the source takes its place
        if keep_backup and destination_state is not None:
            _copy_to_free_path(source=destination, destination=backup)
        renamed = _can_rename(source) and _rename_over(
            source=source, destination=destination, backup=backup
        )
        if not renamed:
            _copy_to(source=source, destination=destination, backup=backup)
    except (OSError, ValueError, KeyboardInterrupt) as error:
        if destination_state is not None and _file_state(destination) == destination_state:
            # The backup is a second copy of a file that nothing touched
            with suppress(OSError):
                _delete_copy(backup)
        if not path_exists(backup):
            raise
        if isinstance(error, KeyboardInterrupt):
            stop_after_current_file(error)
        raise MoveError(
            FAILED_MOVE_AFTER_BACKUP_MESSAGE.format(
                source=source, destination=destination, error=_reason(error)
            ),
            source=source,
            destination=destination,
            backup=backup,
        ) from error

    if not renamed:
        _delete_original(source, source_state=source_state, destination=destination, backup=backup)
    if not keep_backup:
        # One exists only after a copy. The caller reports it when it has to stay.
        with suppress(OSError):
            _delete_copy(backup)
    return backup if path_exists(backup) else None
