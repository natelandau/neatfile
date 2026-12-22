"""Tests for moving files and reporting every failure."""

import errno
import os
import shutil
import signal
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from neatfile.features import committing
from neatfile.features.applying import NOT_FOUND_REASON, apply_changes, planned_result
from neatfile.features.committing import PARTIAL_MOVE_MESSAGE, MoveError
from neatfile.features.journal import JournalWriteError, RunRecorder, read_journal
from neatfile.models import Decision, FilePlan, LeftReason, ResolvedFile

MoveFunction = Callable[..., Path | None]


def _resolved(
    source: Path,
    *,
    name: str | None = None,
    left: LeftReason | None = None,
    keep_backup: bool = True,
) -> ResolvedFile:
    """Build a resolved file that moves to `name` in `source`'s folder, or is left."""
    plan = FilePlan(
        source=source,
        name=name or source.name,
        separator="_",
        date=None,
        date_text="",
        removed_words=(),
        folders=(),
        tied_count=0,
        needs_folder=False,
        keep_backup=keep_backup,
    )
    folder = source.parent
    return ResolvedFile(
        plan=plan,
        decision=Decision(name=name or source.name, folder=folder, left=left),
        destination=source if name is None or left else folder / name,
        numbered_from=None,
        replaces_existing=False,
    )


def _three_files(tmp_path: Path) -> list[ResolvedFile]:
    files = []
    for number in (1, 2, 3):
        source = tmp_path / f"old{number}.txt"
        source.write_text(str(number))
        files.append(_resolved(source, name=f"new{number}.txt"))
    return files


def _send_interrupt(signal_number: signal.Signals = signal.SIGINT) -> None:
    """Send Ctrl-C and wait until Python has run its handler, so two calls are two handler runs."""
    signal.raise_signal(signal_number)
    time.sleep(0.01)


def _recorder(tmp_path: Path) -> RunRecorder:
    return RunRecorder(path=tmp_path / "journal.jsonl", run_id="run", command="clean")


def _run_before_call(
    monkeypatch: pytest.MonkeyPatch, call_number: int, action: Callable[[], None]
) -> None:
    """Run `action` just before the `call_number`th move, which then goes ahead."""
    calls: list[Path] = []
    real_move: MoveFunction = committing.move_file

    def move(source: Path, destination: Path, *, keep_backup: bool) -> Path | None:
        calls.append(source)
        if len(calls) == call_number:
            action()
        return real_move(source=source, destination=destination, keep_backup=keep_backup)

    monkeypatch.setattr("neatfile.features.applying.move_file", move)


def _raise_on_call(monkeypatch: pytest.MonkeyPatch, call_number: int, error: BaseException) -> None:
    """Make the `call_number`th move raise `error` instead of moving."""
    calls: list[Path] = []
    real_move: MoveFunction = committing.move_file

    def move(source: Path, destination: Path, *, keep_backup: bool) -> Path | None:
        calls.append(source)
        if len(calls) == call_number:
            raise error
        return real_move(source=source, destination=destination, keep_backup=keep_backup)

    monkeypatch.setattr("neatfile.features.applying.move_file", move)


def test_failed_move_does_not_stop_the_run(tmp_path, monkeypatch):
    """Verify one file that cannot move is reported while the others still move."""
    files = _three_files(tmp_path)
    _raise_on_call(monkeypatch, 2, PermissionError(errno.EACCES, "Permission denied"))

    result = apply_changes(files, not_found=(), recorder=None)

    assert [moved.file.plan.source.name for moved in result.changed] == ["old1.txt", "old3.txt"]
    assert (tmp_path / "new3.txt").exists()
    assert (tmp_path / "old2.txt").exists()
    assert [(failure.path.name, failure.reason) for failure in result.failed] == [
        ("old2.txt", "permission denied")
    ]
    assert result.exit_code == 1


def test_file_deleted_before_applying_is_reported(tmp_path):
    """Verify a file that vanished is reported as not found while the others move."""
    files = _three_files(tmp_path)
    (tmp_path / "old2.txt").unlink()

    result = apply_changes(files, not_found=(), recorder=None)

    assert len(result.changed) == 2
    assert [(failure.path.name, failure.reason) for failure in result.failed] == [
        ("old2.txt", NOT_FOUND_REASON)
    ]
    assert result.exit_code == 1


def test_not_found_paths_follow_the_move_failures(tmp_path):
    """Verify paths that were never found are reported as failures after the failed moves."""
    files = _three_files(tmp_path)
    (tmp_path / "old1.txt").unlink()
    missing = tmp_path / "missing.txt"

    result = apply_changes(files, not_found=[missing], recorder=None)

    assert [failure.path.name for failure in result.failed] == ["old1.txt", "missing.txt"]
    assert {failure.reason for failure in result.failed} == {NOT_FOUND_REASON}


def test_name_taken_before_applying_is_backed_up(tmp_path):
    """Verify a file that appeared at the destination after resolving is backed up, not lost."""
    source = tmp_path / "old.txt"
    source.write_text("moved")
    (tmp_path / "new.txt").write_text("appeared later")

    result = apply_changes([_resolved(source, name="new.txt")], not_found=(), recorder=None)

    (moved,) = result.changed
    assert (tmp_path / "new.txt").read_text() == "moved"
    assert moved.backup is not None
    assert moved.backup.read_text() == "appeared later"
    assert not result.failed


@pytest.mark.parametrize("keep_backup", [True, False])
def test_file_that_appears_after_planning_is_reported_as_replaced(tmp_path, keep_backup):
    """Verify the result says a file was replaced even when the plan expected a free name."""
    first, second = _three_files(tmp_path)[:2]
    files = [replace(first, plan=replace(first.plan, keep_backup=keep_backup)), second]
    files[0].destination.write_text("appeared")

    result = apply_changes(files, not_found=(), recorder=None)

    assert files[0].destination.read_text() == "1"
    assert [change.replaced for change in result.changed] == [True, False]
    assert (result.changed[0].backup is not None) is keep_backup


def test_each_file_follows_its_own_backup_rule(tmp_path):
    """Verify one run can back up what one file replaces and overwrite what another replaces."""
    files = []
    for name, keep_backup in (("kept", True), ("lost", False)):
        source = tmp_path / f"{name}-old.txt"
        source.write_text("moved")
        (tmp_path / f"{name}.txt").write_text("replaced")
        files.append(_resolved(source, name=f"{name}.txt", keep_backup=keep_backup))

    result = apply_changes(files, not_found=(), recorder=None)

    assert [change.backup is not None for change in result.changed] == [True, False]


def test_partial_move_reason_names_both_copies(tmp_path, monkeypatch):
    """Verify a move that left two copies reports the whole error."""
    source = tmp_path / "old.txt"
    source.write_text("content")
    error = MoveError(
        PARTIAL_MOVE_MESSAGE.format(source=source, destination="x", error="denied"),
        source=source,
        destination=tmp_path / "new.txt",
        backup=None,
    )
    _raise_on_call(monkeypatch, 1, error)

    result = apply_changes([_resolved(source, name="new.txt")], not_found=(), recorder=None)

    assert result.failed[0].reason == str(error)


@pytest.mark.parametrize(
    "signal_number",
    [signal.SIGINT, signal.SIGTERM, signal.SIGHUP],
    ids=["ctrl-c", "terminate", "terminal-closed"],
)
def test_interrupt_stops_after_the_current_file(tmp_path, monkeypatch, signal_number):
    """Verify Ctrl-C, a stop request, or a closed terminal finishes and records the current file."""
    files = _three_files(tmp_path)
    _run_before_call(monkeypatch, 2, lambda: _send_interrupt(signal_number))
    handlers_before = [signal.getsignal(number) for number in (signal.SIGINT, signal_number)]

    with _recorder(tmp_path) as recorder:
        result = apply_changes(files, not_found=(), recorder=recorder)

    assert len(result.changed) == 2
    assert len(read_journal(tmp_path / "journal.jsonl").entries) == 2
    assert result.untouched_count == 1
    assert result.interrupted
    assert result.exit_code == 1
    assert (tmp_path / "old3.txt").exists()
    assert [signal.getsignal(number) for number in (signal.SIGINT, signal_number)] == (
        handlers_before
    )


def test_ignored_stop_signal_stays_ignored(tmp_path, monkeypatch):
    """Verify a run started to survive a closed terminal, as under nohup, is not stopped by one."""
    files = _three_files(tmp_path)
    previous = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        _run_before_call(monkeypatch, 2, lambda: _send_interrupt(signal.SIGHUP))
        with _recorder(tmp_path) as recorder:
            result = apply_changes(files, not_found=(), recorder=recorder)
        assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
    finally:
        signal.signal(signal.SIGHUP, previous)

    assert len(result.changed) == 3
    assert not result.interrupted


def _write_kind(path: Path, *, kind: str, content: str) -> None:
    """Make a file, or a folder that is as hard to delete as a person's can be."""
    if kind == "file":
        path.write_text(content)
        return
    locked = path / "locked"
    locked.mkdir(parents=True)
    (locked / "inside.txt").write_text(content)
    locked.chmod(0o500)


def _file_of_kind(path: Path) -> Path:
    """Return the file with the content that `_write_kind` wrote."""
    return path / "locked" / "inside.txt" if path.is_dir() else path


def _read_kind(path: Path) -> str | None:
    file = _file_of_kind(path)
    return file.read_text() if file.exists() else None


def _limit_renames(monkeypatch: pytest.MonkeyPatch, allowed: str) -> None:
    """Allow renames everywhere, only inside one folder as between two filesystems, or nowhere."""
    for name in ("rename", "replace"):
        real_rename = getattr(os, name)

        def rename(source: Path, target: Path, _rename: Callable[..., None] = real_rename) -> None:
            is_same_folder = Path(source).parent == Path(target).parent
            if allowed == "nowhere" or (allowed == "in-one-folder" and not is_same_folder):
                raise OSError(errno.EXDEV, os.strerror(errno.EXDEV))
            _rename(source, target)

        monkeypatch.setattr(os, name, rename)


def _interrupt_after_step(monkeypatch: pytest.MonkeyPatch, step: int) -> list[str]:
    """Raise Ctrl-C right after the `step`th change to the disk, and list the changes made."""
    steps: list[str] = []

    def patch(owner: object, name: str) -> None:
        change_disk = getattr(owner, name)

        def change_then_interrupt(*args: object, **kwargs: object) -> object:
            result = change_disk(*args, **kwargs)
            steps.append(name)
            if len(steps) == step:
                raise KeyboardInterrupt
            return result

        monkeypatch.setattr(owner, name, change_then_interrupt)

    for name in ("rename", "replace", "unlink", "rmdir", "mkdir", "utime"):
        patch(os, name)
    for name in ("copyfile", "copyfileobj", "copymode"):
        patch(shutil, name)
    return steps


@pytest.mark.skipif(os.geteuid() == 0, reason="root can delete from a read-only folder")
@pytest.mark.parametrize("source_folder_mode", [0o700, 0o500], ids=["writable", "read-only"])
@pytest.mark.parametrize("renames_work", ["everywhere", "in-one-folder", "nowhere"])
@pytest.mark.parametrize(
    ("source_kind", "destination_kind", "keep_backup"),
    [
        pytest.param("file", "file", True, id="file-over-file"),
        pytest.param("file", "file", False, id="file-over-file-without-backup"),
        pytest.param("file", "folder", True, id="file-over-folder"),
        pytest.param("folder", "folder", True, id="folder-over-folder"),
    ],
)
def test_ctrl_c_after_any_step_of_a_replacement_loses_nothing(
    tmp_path,
    monkeypatch,
    source_kind,
    destination_kind,
    keep_backup,
    renames_work,
    source_folder_mode,
):
    """Verify both contents survive, and the journal and the report agree with the disk."""
    if source_folder_mode == 0o500 and source_kind == "folder":
        pytest.skip("a folder that is only partly deleted stays at both paths")
    for step in range(1, 100):
        # Given: A file that replaces another one
        run_folder = tmp_path / f"step{step}"
        source, destination = run_folder / "from" / "new.txt", run_folder / "to" / "taken.txt"
        for path in (source, destination):
            path.parent.mkdir(parents=True)
        _write_kind(source, kind=source_kind, content="new")
        if source_kind == "folder":
            (source / "locked").chmod(0o700)
        _write_kind(destination, kind=destination_kind, content="old")
        os.utime(_file_of_kind(destination), (1_000_000_000, 1_000_000_000))
        os.utime(_file_of_kind(source), (1_100_000_000, 1_100_000_000))
        if destination_kind == "folder" and renames_work == "nowhere":
            # Only a rename replaces a folder that cannot be deleted
            (destination / "locked").chmod(0o700)
        file = replace(
            _resolved(source, name="x", keep_backup=keep_backup), destination=destination
        )
        journal = run_folder / "journal.jsonl"
        source.parent.chmod(source_folder_mode)

        # When: Ctrl-C arrives after one step
        with _recorder(run_folder) as recorder, monkeypatch.context() as patch:
            _limit_renames(patch, renames_work)
            steps = _interrupt_after_step(patch, step)
            result = apply_changes([file], not_found=(), recorder=recorder)
            step_count = len(steps)

        # Then: The file moved and is recorded with its backup, or nothing changed
        context = f"interrupted after {steps[:step]}"
        entries = read_journal(journal).entries if journal.exists() else ()
        hidden = [path.name for path in destination.parent.iterdir() if path.name[0] == "."]
        assert not hidden, context
        assert result.interrupted == (step_count >= step), context
        if source.exists():
            assert (_read_kind(source), _read_kind(destination)) == ("new", "old"), context
            assert _file_of_kind(destination).stat().st_mtime == 1_000_000_000, context
            assert (result.changed, entries) == ((), ()), context
            assert len(result.failed) + result.untouched_count == 1, context
            reasons = "".join(failure.reason for failure in result.failed)
            backups = destination.parent.glob("*.bak")
            assert all(str(backup) in reasons for backup in backups), context
        else:
            assert not result.failed, context
            (change,), (entry,) = result.changed, entries
            assert _read_kind(destination) == "new", context
            assert _file_of_kind(destination).stat().st_mtime == 1_100_000_000, context
            assert entry.backup == change.backup, context
            assert (change.backup and _read_kind(change.backup)) == (
                "old" if keep_backup else None
            ), context
        if step_count < step:
            return
    pytest.fail("the move never finished")


def test_run_works_outside_the_main_thread(tmp_path):
    """Verify files move when the run is not on the main thread, where signals cannot be set."""
    files = _three_files(tmp_path)
    results = []

    thread = threading.Thread(
        target=lambda: results.append(apply_changes(files, not_found=(), recorder=None))
    )
    thread.start()
    thread.join()

    assert len(results[0].changed) == 3


def test_journal_failure_stops_the_run(tmp_path, monkeypatch):
    """Verify a change that cannot be recorded stops the run and says which file it was."""
    files = _three_files(tmp_path)

    def fail_to_record(
        self: RunRecorder, *, source: Path, destination: Path, backup: Path | None
    ) -> None:
        raise JournalWriteError(path=tmp_path / "journal.jsonl", error=OSError("disk full"))

    monkeypatch.setattr(RunRecorder, "record", fail_to_record)

    result = apply_changes(files, not_found=(), recorder=_recorder(tmp_path))

    assert len(result.changed) == 1
    assert result.untouched_count == 2
    assert not result.recorded
    assert result.journal_error is not None
    assert str(tmp_path / "old1.txt") in result.journal_error
    assert str(tmp_path / "new1.txt") in result.journal_error
    assert result.exit_code == 1


def test_recorded_is_true_once_a_change_reached_the_journal(tmp_path):
    """Verify the result says the journal holds this run."""
    files = _three_files(tmp_path)

    with _recorder(tmp_path) as recorder:
        result = apply_changes(files, not_found=(), recorder=recorder)

    assert result.recorded
    assert result.exit_code == 0


@pytest.mark.parametrize(
    ("left", "code"),
    [
        (LeftReason.SKIPPED, 0),
        (LeftReason.NO_FOLDER, 1),
        (LeftReason.FOLDERS_TIED, 1),
        (LeftReason.NO_PROJECT, 0),
    ],
)
def test_exit_code_for_left_files(tmp_path, left, code):
    """Verify a file the user skipped is fine, and a file with no folder or tied folders is not."""
    source = tmp_path / "a.txt"
    source.touch()

    result = apply_changes([_resolved(source, left=left)], not_found=(), recorder=None)

    assert result.left[0].plan.source == source
    assert not result.changed
    assert result.exit_code == code


def test_unchanged_files_appear_nowhere(tmp_path):
    """Verify a file that needs no change is not in the result."""
    source = tmp_path / "a.txt"
    source.touch()

    result = apply_changes([_resolved(source)], not_found=(), recorder=None)

    assert (result.changed, result.left, result.failed) == ((), (), ())


def test_planned_result_has_the_same_shape_without_touching_files(tmp_path):
    """Verify a dry run lists changes with no backups and moves nothing."""
    files = _three_files(tmp_path)
    skipped = _resolved(tmp_path / "old1.txt", left=LeftReason.SKIPPED)

    result = planned_result([*files, skipped], not_found=[tmp_path / "gone.txt"])

    assert len(result.changed) == 3
    assert {moved.backup for moved in result.changed} == {None}
    assert result.left == (skipped,)
    assert [failure.reason for failure in result.failed] == [NOT_FOUND_REASON]
    assert [failure.is_missing for failure in result.failed] == [True]
    assert (tmp_path / "old1.txt").exists()
    assert not (tmp_path / "new1.txt").exists()


def test_symbolic_link_loop_in_a_folder_fails_only_that_file(tmp_path):
    """Verify a destination folder that cannot be resolved is reported while the others move."""
    files = _three_files(tmp_path)
    (tmp_path / "loop_a").symlink_to(tmp_path / "loop_b")
    (tmp_path / "loop_b").symlink_to(tmp_path / "loop_a")
    looped = files[1]
    files[1] = replace(looped, destination=tmp_path / "loop_a" / "new2.txt")

    result = apply_changes(files, not_found=(), recorder=None)

    assert [moved.file.plan.source.name for moved in result.changed] == ["old1.txt", "old3.txt"]
    assert [failure.path.name for failure in result.failed] == ["old2.txt"]
    assert result.exit_code == 1


def test_unresolvable_folder_reason_is_the_system_message(tmp_path, monkeypatch):
    """Verify an operating system error from resolving a folder reads like one from a move."""
    files = _three_files(tmp_path)[:1]
    message = "Permission denied"

    def refuse(path: Path, *, strict: bool = False) -> Path:
        raise PermissionError(errno.EACCES, message, str(path))

    monkeypatch.setattr(Path, "resolve", refuse)

    result = apply_changes(files, not_found=(), recorder=None)

    assert [failure.reason for failure in result.failed] == [message.lower()]


def test_second_interrupt_after_the_move_waits_for_the_record(tmp_path, monkeypatch):
    """Verify two Ctrl-C between a move and its record still record the file and end with a result."""
    files = _three_files(tmp_path)
    real_record = RunRecorder.record

    def interrupt_twice_then_record(
        self: RunRecorder, *, source: Path, destination: Path, backup: Path | None
    ) -> None:
        _send_interrupt()
        _send_interrupt()
        real_record(self, source=source, destination=destination, backup=backup)

    monkeypatch.setattr(RunRecorder, "record", interrupt_twice_then_record)

    with _recorder(tmp_path) as recorder:
        result = apply_changes(files, not_found=(), recorder=recorder)

    assert len(read_journal(tmp_path / "journal.jsonl").entries) == 1
    assert result.interrupted
    assert result.untouched_count == 2


def test_second_interrupt_during_a_copy_stops_at_once(tmp_path, monkeypatch):
    """Verify two Ctrl-C during a copy leave that file in place and still report the earlier ones."""
    files = _three_files(tmp_path)
    real_copy = shutil.copymode

    def copy_mode(source: Path, destination: Path) -> None:
        if Path(source).name == "old2.txt":
            _send_interrupt()
            _send_interrupt()
        real_copy(source, destination)

    monkeypatch.setattr(shutil, "copymode", copy_mode)
    _limit_renames(monkeypatch, "nowhere")

    with _recorder(tmp_path) as recorder:
        result = apply_changes(files, not_found=(), recorder=recorder)

    assert [change.file.plan.source.name for change in result.changed] == ["old1.txt"]
    assert (result.failed, result.untouched_count, result.interrupted) == ((), 2, True)
    assert len(read_journal(tmp_path / "journal.jsonl").entries) == 1
    assert (tmp_path / "old2.txt").read_text() == "2"
    assert not (tmp_path / "new2.txt").exists()


def test_journal_failure_names_the_backup_of_a_replaced_file(tmp_path, monkeypatch):
    """Verify a change that replaced a file and was not recorded still says where the backup is."""
    source = tmp_path / "old.txt"
    source.write_text("new")
    (tmp_path / "new.txt").write_text("old")

    def fail_to_record(
        self: RunRecorder, *, source: Path, destination: Path, backup: Path | None
    ) -> None:
        raise JournalWriteError(path=tmp_path / "journal.jsonl", error=OSError("disk full"))

    monkeypatch.setattr(RunRecorder, "record", fail_to_record)

    result = apply_changes(
        [_resolved(source, name="new.txt")],
        not_found=(),
        recorder=_recorder(tmp_path),
    )

    backup = result.changed[0].backup
    assert backup is not None
    assert result.journal_error is not None
    assert str(backup) in result.journal_error
