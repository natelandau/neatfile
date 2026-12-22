"""Test moving files on commit."""

import errno
import io
import os
import re
import shutil
import signal
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from typing import IO

import pytest

from neatfile.features import committing
from neatfile.features.committing import (
    BACKUP_LOCATION_MESSAGE,
    HARD_LINK_MOVE_MESSAGE,
    OTHER_FILES_MESSAGE,
    SOURCE_INSIDE_DESTINATION_MESSAGE,
    MoveError,
    move_file,
)
from neatfile.utils.interrupts import stop_between_files
from neatfile.utils.paths import path_exists


def test_move_file_refuses_hard_links_to_one_file(tmp_path: Path) -> None:
    """Verify moving onto another hard link of the same file fails instead of doing nothing."""
    # Given: Two names that are hard links to one file
    source = tmp_path / "original.txt"
    source.write_text("content")
    destination = tmp_path / "linked.txt"
    os.link(source, destination)

    # When/Then: Moving one onto the other fails and names both paths
    expected = HARD_LINK_MOVE_MESSAGE.format(source=source, destination=destination)
    with pytest.raises(OSError, match=re.escape(expected)):
        move_file(source=source, destination=destination, keep_backup=True)
    assert source.exists()
    assert destination.exists()


def _make_folder(path: Path) -> None:
    path.mkdir()
    (path / "inside.txt").write_text("kept")


def _make_symlink(path: Path) -> None:
    target = path.with_name("target.txt")
    target.write_text("kept")
    path.symlink_to(target)


@pytest.mark.parametrize(
    ("make_destination", "keep_backup"),
    [
        pytest.param(_make_folder, False, id="folder-without-backup"),
        pytest.param(_make_symlink, False, id="symlink-without-backup"),
        pytest.param(_make_symlink, True, id="symlink-with-backup"),
    ],
)
def test_move_file_refuses_a_destination_that_is_not_a_file(
    tmp_path: Path, make_destination: Callable[[Path], None], keep_backup: bool
) -> None:
    """Verify a move that would write through a symbolic link or delete a folder fails and changes nothing."""
    # Given: A file, and a folder or symbolic link at its new name
    source = tmp_path / "new.txt"
    source.write_text("new")
    destination = tmp_path / "taken"
    make_destination(destination)
    before = sorted(tmp_path.rglob("*"))

    # When/Then: The move fails without changing anything
    with pytest.raises(OSError, match=re.escape(str(destination))):
        move_file(source=source, destination=destination, keep_backup=keep_backup)
    assert sorted(tmp_path.rglob("*")) == before
    assert source.read_text() == "new"
    assert (destination / "inside.txt" if destination.is_dir() else destination).read_text() == (
        "kept"
    )


def test_move_file_refuses_to_replace_the_folder_that_holds_the_source(tmp_path: Path) -> None:
    """Verify a move onto a folder that contains the source fails and changes nothing."""
    # Given: A file inside the folder it would replace
    destination = tmp_path / "report"
    destination.mkdir()
    source = destination / "report.txt"
    source.write_text("content")
    before = sorted(tmp_path.rglob("*"))

    # When/Then: The move fails, and the file and its folder stay in place
    expected = SOURCE_INSIDE_DESTINATION_MESSAGE.format(source=source, destination=destination)
    with pytest.raises(FileExistsError, match=re.escape(expected)):
        move_file(source=source, destination=destination, keep_backup=True)
    assert sorted(tmp_path.rglob("*")) == before
    assert source.read_text() == "content"


def _fail_cross_device(path: Path, target: Path) -> Path:
    raise OSError(errno.EXDEV, "Invalid cross-device link", str(path))


def _fail_rename(path: Path, target: Path) -> Path:
    raise PermissionError(errno.EPERM, "Operation not permitted", str(path))


def test_move_file_renames_on_same_filesystem(tmp_path: Path) -> None:
    """Verify a move on one filesystem keeps the same file and creates missing folders."""
    # Given: A file, and a destination in a folder that does not exist yet
    source = tmp_path / "new.txt"
    source.write_text("new")
    original_inode = source.stat().st_ino
    destination = tmp_path / "nested" / "folder" / "moved.txt"

    # When: Moving the file
    backup = move_file(source=source, destination=destination, keep_backup=True)

    # Then: The destination is the same file, not a copy, and the original name is gone
    assert backup is None
    assert destination.stat().st_ino == original_inode
    assert destination.read_text() == "new"
    assert not source.exists()


@pytest.mark.parametrize("keep_backup", [True, False])
@pytest.mark.parametrize(
    "rename_errno",
    [
        pytest.param(errno.EXDEV, id="different-filesystem"),
        pytest.param(errno.ENOTSUP, id="rename-unsupported"),
        pytest.param(errno.ENOSYS, id="rename-not-implemented"),
    ],
)
def test_move_file_copies_when_a_rename_cannot_move_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keep_backup: bool, rename_errno: int
) -> None:
    """Verify a move that a rename cannot make copies the file, then deletes the original."""
    # Given: A destination that is taken, and a rename the filesystem cannot make
    source = tmp_path / "new.txt"
    source.write_text("new")
    destination = tmp_path / "taken.txt"
    destination.write_text("old")

    def _fail_rename_with_errno(path: Path, target: Path) -> Path:
        raise OSError(rename_errno, os.strerror(rename_errno), str(path))

    monkeypatch.setattr("pathlib.Path.replace", _fail_rename_with_errno)

    # When: Moving the file
    backup = move_file(source=source, destination=destination, keep_backup=keep_backup)

    # Then: The destination holds the moved file, and the replaced file is backed up on request
    assert destination.read_text() == "new"
    assert not source.exists()
    assert (backup.read_text() if backup else None) == ("old" if keep_backup else None)


@pytest.mark.parametrize("cross_device", [False, True], ids=["rename", "copy"])
def test_move_file_moves_a_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cross_device: bool
) -> None:
    """Verify a folder moves with its contents, so undo can return a folder backup."""
    # Given: A folder with a file inside, on the same or what reports as a different filesystem
    source = tmp_path / "backup.bak"
    source.mkdir()
    (source / "inside.txt").write_text("kept")
    destination = tmp_path / "restored"
    if cross_device:
        monkeypatch.setattr("pathlib.Path.replace", _fail_cross_device)

    # When: Moving the folder
    backup = move_file(source=source, destination=destination, keep_backup=False)

    # Then: The folder and its contents are at the destination, and the original is gone
    assert backup is None
    assert (destination / "inside.txt").read_text() == "kept"
    assert not source.exists()


def test_move_file_copies_the_target_of_a_symbolic_link(tmp_path: Path) -> None:
    """Verify moving a symbolic link leaves a regular file with the linked content."""
    # Given: A symbolic link to a file
    target = tmp_path / "target.txt"
    target.write_text("linked")
    source = tmp_path / "link.txt"
    source.symlink_to(target)
    destination = tmp_path / "moved.txt"

    # When: Moving the link
    move_file(source=source, destination=destination, keep_backup=True)

    # Then: The destination is a regular file, and the link's target is untouched
    assert not destination.is_symlink()
    assert destination.read_text() == "linked"
    assert not source.exists()
    assert target.read_text() == "linked"


def test_move_file_without_backup_raises_the_rename_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify a failed move with nothing backed up raises its own error and keeps the source."""
    # Given: A rename that fails
    source = tmp_path / "new.txt"
    source.write_text("new")
    monkeypatch.setattr("pathlib.Path.replace", _fail_rename)

    # When/Then: The rename error is raised and the source is untouched
    with pytest.raises(PermissionError):
        move_file(source=source, destination=tmp_path / "moved.txt", keep_backup=True)
    assert source.read_text() == "new"


@pytest.mark.parametrize("error", [OSError(errno.EIO, "drive failure"), KeyboardInterrupt()])
def test_move_file_error_names_a_backup_that_stays(tmp_path, monkeypatch, error) -> None:
    """Verify a move that stops says where the backup is when it cannot be deleted."""
    source, destination = tmp_path / "new.txt", tmp_path / "taken.txt"
    source.write_text("new")
    destination.write_text("old")
    real_unlink = Path.unlink

    def fail_for_backup(path: Path, *, missing_ok: bool = False) -> None:
        if path.name.endswith(".bak"):
            raise PermissionError(errno.EACCES, "Permission denied")
        real_unlink(path, missing_ok=missing_ok)

    def stop(path: Path, target: Path) -> Path:
        raise error

    monkeypatch.setattr("pathlib.Path.unlink", fail_for_backup)
    monkeypatch.setattr("pathlib.Path.replace", stop)

    with stop_between_files(), pytest.raises(MoveError) as error_info:
        move_file(source=source, destination=destination, keep_backup=True)

    backup = error_info.value.backup
    assert backup is not None
    assert backup.read_text() == "old"
    assert BACKUP_LOCATION_MESSAGE.format(destination=destination, backup=backup) in str(
        error_info.value
    )
    assert (source.read_text(), destination.read_text()) == ("new", "old")


def test_folder_that_cannot_be_deleted_stays_at_both_paths(tmp_path, monkeypatch) -> None:
    """Verify a copied folder is kept when its original may be partly deleted, and both are named."""
    source, destination = tmp_path / "source", tmp_path / "taken"
    _make_folder(source)
    _make_folder(destination)
    _fail_renames(monkeypatch, of_source=errno.EXDEV, of_others=None)

    def delete_half(path: Path) -> None:
        (path / "inside.txt").unlink()
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr("neatfile.features.committing.shutil.rmtree", delete_half)

    with pytest.raises(MoveError) as error_info:
        move_file(source=source, destination=destination, keep_backup=True)

    backup = error_info.value.backup
    assert backup is not None
    assert all(str(path) in str(error_info.value) for path in (source, destination, backup))
    assert (destination / "inside.txt").read_text() == "kept"
    assert (backup / "inside.txt").read_text() == "kept"


def test_second_ctrl_c_stops_a_copy_between_two_reads(tmp_path, monkeypatch) -> None:
    """Verify a person does not wait for the rest of a large file."""
    folder = tmp_path / "files"
    folder.mkdir()
    source, destination = folder / "source", folder / "moved"
    source.write_text("content")
    _fail_renames(monkeypatch, of_source=errno.EXDEV, of_others=None)
    monkeypatch.setattr(committing, "COPY_CHUNK_BYTES", 1)
    reads: list[int] = []

    class Reader(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            reads.append(len(reads))
            if len(reads) == 2:
                signal.raise_signal(signal.SIGINT)
                signal.raise_signal(signal.SIGINT)
            return super().read(size)

    real_open = Path.open

    def open_file(path: Path, mode: str) -> IO[bytes]:
        return Reader(source.read_bytes()) if mode == "rb" else real_open(path, mode)

    source_bytes = source.read_bytes()
    monkeypatch.setattr(Path, "read_bytes", lambda _path: source_bytes)
    monkeypatch.setattr(Path, "open", open_file)

    with stop_between_files(), pytest.raises(KeyboardInterrupt):
        move_file(source=source, destination=destination, keep_backup=True)

    assert len(reads) == 2
    assert sorted(path.name for path in folder.iterdir()) == ["source"]


def test_folder_keeps_contents_permissions_and_dates_between_disks(tmp_path, monkeypatch) -> None:
    """Verify a person who sorts by date finds a moved folder as it was."""
    # Given: A folder with old dates
    source, destination = tmp_path / "source", tmp_path / "moved"
    (source / "inner").mkdir(parents=True)
    (source / "empty.txt").touch()
    (source / "script.sh").write_text("run")
    (source / "script.sh").chmod(0o754)
    (source / "read-only.txt").write_text("fixed")
    (source / "read-only.txt").chmod(0o400)
    (source / "inner" / "large.bin").write_bytes(b"content" * 1000)
    paths = [path.relative_to(source) for path in source.rglob("*")]
    expected = {
        path: (
            (source / path).stat().st_mode,
            None if (source / path).is_dir() else (source / path).read_bytes(),
        )
        for path in paths
    }
    for path in (*(source / path for path in paths), source):
        os.utime(path, (900_000_000, 1_000_000_000))
    _fail_renames(monkeypatch, of_source=errno.EXDEV, of_others=None)
    monkeypatch.setattr(committing, "COPY_CHUNK_BYTES", 100)

    # When: Moving the folder to what reports as another filesystem
    move_file(source=source, destination=destination, keep_backup=True)

    # Then: Everything in it is as before
    for path in (destination, *(destination / path for path in paths)):
        status = path.stat()
        assert (status.st_atime, status.st_mtime) == (900_000_000, 1_000_000_000), path
    assert {path.relative_to(destination) for path in destination.rglob("*")} == set(paths)
    for path, (mode, content) in expected.items():
        moved = destination / path
        assert moved.stat().st_mode == mode
        assert content is None or moved.read_bytes() == content


def _list_without_following_links(folder: Path) -> dict[str, str | None]:
    """Name every entry of a folder, with the text of each link, and never enter a link."""
    entries: dict[str, str | None] = {}
    for root, folders, files in os.walk(folder, followlinks=False):
        for name in (*folders, *files):
            path = Path(root) / name
            entries[str(path.relative_to(folder))] = (
                str(path.readlink()) if path.is_symlink() else None
            )
    return entries


def _limit_copies(monkeypatch: pytest.MonkeyPatch, limit: int) -> None:
    """Fail at once when a copy makes more folders or files than the test holds."""
    calls = {"mkdir": 0, "copyfileobj": 0}

    def limited(owner: object, name: str) -> None:
        real = getattr(owner, name)

        def call(*args: object, **options: object) -> object:
            calls[name] += 1
            if calls[name] > limit:
                pytest.fail(f"the copy called {name} more than {limit} times")
            return real(*args, **options)

        monkeypatch.setattr(owner, name, call)

    limited(os, "mkdir")
    limited(shutil, "copyfileobj")


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read every file")
@pytest.mark.parametrize("copy_fails", [False, True], ids=["moved", "failed"])
def test_links_in_a_folder_move_as_links(tmp_path, monkeypatch, copy_fails) -> None:
    """Verify a folder with links moves to another disk as it is, and never copies a link's target."""
    # Given: Links to the folder, its parent, files, folders, and nothing
    source, destination, outside = (tmp_path / name for name in ("source", "moved", "outside"))
    (source / "inner").mkdir(parents=True)
    (source / "inner" / "file.txt").write_text("inner")
    outside.mkdir()
    (outside / "file.txt").write_text("outside")
    links = {
        "itself": ".",
        "parent": "..",
        "inner/grandparent": "../..",
        "sibling": "inner",
        "relative file": "inner/file.txt",
        "absolute folder": str(outside),
        "absolute file": str(outside / "file.txt"),
        "dead": "nothing here",
    }
    for name, target in links.items():
        (source / name).symlink_to(target)
    if copy_fails:
        (source / "unreadable.txt").write_text("secret")
        (source / "unreadable.txt").chmod(0)
    if os.utime in os.supports_follow_symlinks:
        os.utime(source / "dead", (900_000_000, 1_000_000_000), follow_symlinks=False)
    before = _list_without_following_links(source)
    outside_before = _list_without_following_links(outside)
    _fail_renames(monkeypatch, of_source=errno.EXDEV, of_others=None)
    _limit_copies(monkeypatch, limit=10)

    # When: Moving the folder to what reports as another filesystem
    if copy_fails:
        with pytest.raises(OSError, match="unreadable"):
            move_file(source=source, destination=destination, keep_backup=True)
    else:
        move_file(source=source, destination=destination, keep_backup=True)

    # Then: Each link arrives as the same link, or the source is as it was
    assert _list_without_following_links(outside) == outside_before
    assert (outside / "file.txt").read_text() == "outside"
    if copy_fails:
        assert _list_without_following_links(source) == before
        assert not destination.exists()
        return
    assert not source.exists()
    assert _list_without_following_links(destination) == before
    if os.utime in os.supports_follow_symlinks:
        assert (destination / "dead").lstat().st_mtime == 1_000_000_000


def _unlock_all(folder: Path) -> None:
    """Clear the locked flag of a folder and of everything in it, without entering a link."""
    if sys.platform == "linux" or sys.platform == "win32":
        return
    paths = [folder]
    for root, folders, files in os.walk(folder, followlinks=False):
        paths.extend(Path(root) / name for name in (*folders, *files))
    for path in paths:
        os.chflags(path, 0, follow_symlinks=False)


@pytest.mark.skipif(not hasattr(os, "chflags"), reason="the system has no file flags")
@pytest.mark.skipif(os.geteuid() == 0, reason="root can read every file")
def test_failed_folder_copy_leaves_no_locked_copy(tmp_path, monkeypatch) -> None:
    """Verify the copy of a folder that holds locked items is deleted when the move fails."""
    # Given: A folder with a locked folder, a locked link, and a file that cannot be read
    disk = tmp_path / "disk"
    source, destination = disk / "source", disk / "moved"
    (source / "locked folder").mkdir(parents=True)
    (source / "locked link").symlink_to("locked folder")
    (source / "unreadable.txt").write_text("secret")
    (source / "unreadable.txt").chmod(0)
    if sys.platform != "linux" and sys.platform != "win32":
        os.chflags(source / "locked folder", stat.UF_IMMUTABLE)
        os.chflags(source / "locked link", stat.UF_IMMUTABLE, follow_symlinks=False)
    _fail_renames(monkeypatch, of_source=errno.EXDEV, of_others=None)

    try:
        # When: Moving the folder to what reports as another filesystem
        with pytest.raises(OSError, match="unreadable"):
            move_file(source=source, destination=destination, keep_backup=True)

        # Then: Nothing of the copy is left
        assert sorted(path.name for path in disk.iterdir()) == ["source"]
    finally:
        _unlock_all(disk)


def _make_folder_link(path: Path) -> None:
    target = path.with_name("target folder")
    _make_folder(target)
    path.symlink_to(target, target_is_directory=True)


def _make_unreadable_folder(path: Path) -> None:
    _make_folder(path)
    (path / "inside.txt").chmod(0)


def _make_unreadable_file(path: Path) -> None:
    path.write_text("new")
    path.chmod(0)


def _fail_renames(
    monkeypatch: pytest.MonkeyPatch, *, of_source: int | None, of_others: int | None
) -> None:
    """Make renames fail with one error for the path named `source`, and another for the rest."""
    real_replace = Path.replace

    def replace(path: Path, target: Path) -> Path:
        error_number = of_source if path.name == "source" else of_others
        if error_number is not None:
            raise OSError(error_number, os.strerror(error_number))
        return real_replace(path, target)

    monkeypatch.setattr("pathlib.Path.replace", replace)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read every file")
@pytest.mark.parametrize("destination_kind", ["file", "folder"])
@pytest.mark.parametrize(
    ("make_source", "source_errno", "others_errno"),
    [
        pytest.param(_make_folder_link, None, None, id="link-to-folder"),
        pytest.param(os.mkfifo, None, None, id="named-pipe"),
        pytest.param(_make_unreadable_file, errno.EXDEV, None, id="unreadable-file"),
        pytest.param(_make_unreadable_folder, errno.EXDEV, None, id="unreadable-in-folder"),
        pytest.param(_make_unreadable_file, errno.ENOTSUP, errno.ENOTSUP, id="no-renames"),
        pytest.param(_make_folder, errno.EIO, None, id="rename-fails"),
        pytest.param(_make_folder, errno.EXDEV, errno.EIO, id="rename-of-the-copy-fails"),
    ],
)
def test_failed_move_leaves_the_destination_in_place(
    tmp_path, monkeypatch, make_source, source_errno, others_errno, destination_kind
) -> None:
    """Verify a person still finds the earlier file at its path when a new one cannot replace it."""
    source = tmp_path / "source"
    make_source(source)
    destination = tmp_path / "taken"
    if destination_kind == "folder":
        _make_folder(destination)
    else:
        destination.write_text("kept")
    names_before = {path.name for path in tmp_path.iterdir()}
    _fail_renames(monkeypatch, of_source=source_errno, of_others=others_errno)

    with pytest.raises(OSError, match=r"\w") as error_info:
        move_file(source=source, destination=destination, keep_backup=True)

    kept = destination / "inside.txt" if destination_kind == "folder" else destination
    assert kept.read_text() == "kept"
    assert path_exists(source)
    backup = error_info.value.backup if isinstance(error_info.value, MoveError) else None
    added_names = {backup.name} if backup else set()
    assert {path.name for path in tmp_path.iterdir()} == {*names_before, *added_names}


def test_folder_that_cannot_return_is_named(tmp_path, monkeypatch) -> None:
    """Verify the error says where a replaced folder is when neither it nor the file reaches the path."""
    source, destination = tmp_path / "source", tmp_path / "taken"
    source.write_text("new")
    _make_folder(destination)
    real_replace = Path.replace

    def replace(path: Path, target: Path) -> Path:
        if target == destination:
            raise OSError(errno.EIO, "drive failure")
        return real_replace(path, target)

    monkeypatch.setattr("pathlib.Path.replace", replace)

    with pytest.raises(MoveError) as error_info:
        move_file(source=source, destination=destination, keep_backup=True)

    backup = error_info.value.backup
    assert backup is not None
    assert str(backup) in str(error_info.value)
    assert (backup / "inside.txt").read_text() == "kept"
    assert source.read_text() == "new"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read every file")
@pytest.mark.parametrize("unreadable_count", [1, 3])
def test_folder_that_cannot_be_copied_is_one_plain_sentence(
    tmp_path, monkeypatch, unreadable_count
) -> None:
    """Verify a person learns which file stopped the copy of a folder, and how many more did."""
    source = tmp_path / "folder"
    source.mkdir()
    for number in range(unreadable_count):
        _make_unreadable_file(source / f"{number}.txt")
    monkeypatch.setattr("pathlib.Path.replace", _fail_cross_device)

    with pytest.raises(OSError, match="permission denied") as error_info:
        move_file(source=source, destination=tmp_path / "moved", keep_backup=True)

    message = str(error_info.value)
    named = [
        number for number in range(unreadable_count) if f"{source / str(number)}.txt" in message
    ]
    assert len(named) == 1
    others = OTHER_FILES_MESSAGE.format(count=unreadable_count - 1)
    assert (others in message) == (unreadable_count > 1)
    assert "[" not in message.replace(str(tmp_path), "")


@pytest.mark.parametrize("copy_number", [1, 2], ids=["beside-it", "over-it"])
@pytest.mark.parametrize("error", [OSError(errno.ENOSPC, "disk full"), KeyboardInterrupt()])
def test_copy_that_stops_halfway_puts_the_earlier_file_back(
    tmp_path, monkeypatch, error, copy_number
) -> None:
    """Verify a full disk or Ctrl-C never leaves half a file in place of a whole one."""
    folder = tmp_path / "files"
    folder.mkdir()
    source = folder / "source.txt"
    source.write_text("new")
    destination = folder / "taken.txt"
    destination.write_text("kept")
    copy = shutil.copyfileobj
    copies_of_source: list[str] = []

    def _stop_halfway(reader: IO[bytes], writer: IO[bytes], length: int) -> None:
        if reader.name == str(source):
            copies_of_source.append(writer.name)
            if len(copies_of_source) == copy_number:
                writer.write(b"ne")
                raise error
        copy(reader, writer, length)

    monkeypatch.setattr("neatfile.features.committing.shutil.copyfileobj", _stop_halfway)
    monkeypatch.setattr("pathlib.Path.replace", _fail_cross_device)

    # A copy that was put back is not the same file, so its backup stays and is named
    expected_error = MoveError if copy_number == 2 else type(error)
    with stop_between_files(), pytest.raises(expected_error) as error_info:
        move_file(source=source, destination=destination, keep_backup=False)

    contents = {path.name: path.read_text() for path in folder.iterdir()}
    if isinstance(error_info.value, MoveError) and error_info.value.backup is not None:
        assert contents.pop(error_info.value.backup.name) == "kept"
    assert contents == {"source.txt": "new", "taken.txt": "kept"}


@pytest.mark.parametrize("make_source", [Path.touch, _make_folder], ids=["file", "folder"])
def test_move_succeeds_where_dates_cannot_be_set(tmp_path, monkeypatch, make_source) -> None:
    """Verify a filesystem that refuses dates never stops a move or a backup."""
    source, destination = tmp_path / "source", tmp_path / "taken"
    make_source(source)
    # Only a folder takes the place of a folder
    _make_folder(destination) if source.is_dir() else destination.write_text("kept")
    names = {path.name for path in source.rglob("*")}
    _fail_renames(monkeypatch, of_source=errno.EXDEV, of_others=None)

    def refuse(*_args: object, **_options: object) -> None:
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(os, "utime", refuse)

    backup = move_file(source=source, destination=destination, keep_backup=True)

    assert backup is not None
    assert (backup / "inside.txt" if backup.is_dir() else backup).read_text() == "kept"
    assert {path.name for path in destination.rglob("*")} == names
    assert not source.exists()


def test_backup_stays_when_the_destination_changed_but_looks_the_same(
    tmp_path, monkeypatch
) -> None:
    """Verify equal sizes and dates are not taken as proof that a file is untouched."""
    source, destination = tmp_path / "source", tmp_path / "taken"
    source.write_text("new")
    destination.write_text("old")
    os.utime(destination, (1_000_000_000, 1_000_000_000))
    _fail_renames(monkeypatch, of_source=errno.EXDEV, of_others=None)
    copy = shutil.copyfileobj

    def write_and_fail(reader: IO[bytes], writer: IO[bytes], length: int) -> None:
        if reader.name == str(source):
            destination.write_text("odd")
            os.utime(destination, (1_000_000_000, 1_000_000_000))
            raise OSError(errno.ENOSPC, "disk full")
        copy(reader, writer, length)

    monkeypatch.setattr("neatfile.features.committing.shutil.copyfileobj", write_and_fail)

    with pytest.raises(MoveError) as error_info:
        move_file(source=source, destination=destination, keep_backup=True)

    assert error_info.value.backup is not None
    assert error_info.value.backup.read_text() == "old"
