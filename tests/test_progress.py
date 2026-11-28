from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import FrozenInstanceError
from pathlib import Path
from queue import Queue
from threading import Event
from unittest.mock import Mock

import pytest

from backupcheck import compare
from backupcheck.models import ComparisonProgress, EntryType, ProgressPhase, ResultKind, RunStatus


@pytest.fixture
def roots(tmp_path):
    source, backup = tmp_path / "Quelle", tmp_path / "Backup"
    source.mkdir()
    backup.mkdir()
    return compare.validate_roots(source, backup)


def test_progress_preserves_report_and_enqueues_work_from_worker(roots, monkeypatch):
    source, backup = roots
    (source / "A.bin").write_bytes(b"abc")
    (backup / "A.bin").write_bytes(b"xyz")
    (source / "B.bin").touch()
    (backup / "C.bin").touch()
    legacy_report = compare.compare_directories(source, backup, cancel=Event())
    scan_tree = compare._scan_tree
    hash_file = compare._hash_local_file
    progress_queue = Queue()

    def track_scan(root, cancel):
        tree = scan_tree(root, cancel)
        progress_queue.put(("scan", root.name))
        return tree

    def track_hash(path, cancel, **kwargs):
        result = hash_file(path, cancel, **kwargs)
        progress_queue.put(("hash", path.parent.name, path.name))
        return result

    monkeypatch.setattr(compare, "_scan_tree", track_scan)
    monkeypatch.setattr(compare, "_hash_local_file", track_hash)
    with ThreadPoolExecutor(max_workers=1) as worker:
        report = worker.submit(compare.compare_directories, source, backup, progress=progress_queue.put).result()

    scanning = ComparisonProgress(ProgressPhase.SCANNING, 0, None)
    assert [progress_queue.get_nowait() for _ in range(11)] == [
        scanning, ("scan", "Quelle"), ("scan", "Backup"),
        ComparisonProgress(ProgressPhase.COMPARING, 0, 3),
        ("hash", "Quelle", "A.bin"), ("hash", "Backup", "A.bin"),
        ComparisonProgress(ProgressPhase.COMPARING, 1, 3),
        ("hash", "Quelle", "B.bin"), ComparisonProgress(ProgressPhase.COMPARING, 2, 3),
        ("hash", "Backup", "C.bin"), ComparisonProgress(ProgressPhase.COMPARING, 3, 3),
    ]
    assert progress_queue.empty()
    with pytest.raises(FrozenInstanceError):
        scanning.completed_steps = 1
    assert report == legacy_report
    assert report.run_status is RunStatus.COMPLETED and report.report_complete
    assert [entry.result for entry in report.entries] == [
        ResultKind.DIFFERENT_CONTENT, ResultKind.MISSING_IN_BACKUP, ResultKind.ONLY_IN_BACKUP,
    ]


def test_progress_for_empty_trees_and_invalid_roots(roots):
    source, backup = roots
    updates = []
    with pytest.raises(compare.RootValidationError):
        compare.compare_directories(source, source, progress=updates.append)
    assert updates == []

    report = compare.compare_directories(source, backup, progress=updates.append)
    assert updates == [
        ComparisonProgress(ProgressPhase.SCANNING, 0, None),
        ComparisonProgress(ProgressPhase.COMPARING, 0, 0),
    ]
    assert report.run_status is RunStatus.COMPLETED and report.report_complete
    assert report.entries == ()


@pytest.mark.parametrize("stop_in_source", [True, False], ids=["source", "backup"])
def test_progress_stays_indeterminate_when_scan_is_aborted(roots, monkeypatch, stop_in_source):
    source, backup = roots
    (source / "Quelle.bin").touch()
    (backup / "Backup.bin").touch()
    interrupted_root = source if stop_in_source else backup
    scan_entry = compare._scan_entry
    cancel = Event()
    updates = []

    def interrupt_scan(entry):
        scanned = scan_entry(entry)
        if scanned.path.parent == interrupted_root:
            cancel.set()
        return scanned

    file_open = Mock(side_effect=AssertionError("Inhaltszugriff trotz Teilscan"))
    monkeypatch.setattr(compare, "_scan_entry", interrupt_scan)
    monkeypatch.setattr(compare, "open", file_open, raising=False)
    report = compare.compare_directories(source, backup, cancel=cancel, progress=updates.append)

    file_open.assert_not_called()
    assert updates == [ComparisonProgress(ProgressPhase.SCANNING, 0, None)]
    assert report.run_status is RunStatus.ABORTED and not report.report_complete
    assert report.entries == ()


def test_progress_does_not_count_an_interrupted_hash(roots, monkeypatch):
    source, backup = roots
    for root in roots:
        (root / "A.bin").write_bytes(b"fertig")
        (root / "B.bin").write_bytes(b"x" * (compare._BLOCK_SIZE + 1))
    cancel = Event()
    block_sizes = []
    updates = []

    @contextmanager
    def interrupt_read(path, mode, *, buffering):
        with open(path, mode, buffering=buffering) as stream:
            def read_and_cancel(size):
                block = stream.read(size)
                block_sizes.append(len(block))
                cancel.set()
                return block

            yield Mock(wraps=stream, read=read_and_cancel) if path == backup / "B.bin" else stream

    monkeypatch.setattr(compare, "open", interrupt_read, raising=False)
    report = compare.compare_directories(source, backup, cancel=cancel, progress=updates.append)

    assert block_sizes == [compare._BLOCK_SIZE]
    assert updates == [
        ComparisonProgress(ProgressPhase.SCANNING, 0, None),
        ComparisonProgress(ProgressPhase.COMPARING, 0, 2),
        ComparisonProgress(ProgressPhase.COMPARING, 1, 2),
    ]
    assert report.run_status is RunStatus.ABORTED and not report.report_complete
    assert [(entry.relative_path, entry.result) for entry in report.entries] == [("A.bin", ResultKind.IDENTICAL)]


def test_progress_counts_error_steps_without_claiming_success(roots, monkeypatch):
    source, backup = roots
    folder = "Gesperrt"
    for root in roots:
        (root / folder).mkdir()
    (backup / folder / "Gegenpfad.bin").touch()
    (source / "Lesefehler.bin").touch()
    scan = compare.scandir
    updates = []

    def deny_scan(path):
        if path == source / folder:
            raise PermissionError("simulierter Strukturfehler")
        return scan(path)

    file_open = Mock(side_effect=PermissionError("simulierter Lesefehler"))
    monkeypatch.setattr(compare, "scandir", deny_scan)
    monkeypatch.setattr(compare, "open", file_open, raising=False)
    report = compare.compare_directories(source, backup, progress=updates.append)

    assert [Path(call.args[0]).name for call in file_open.call_args_list] == ["Lesefehler.bin"]
    assert updates == [ComparisonProgress(ProgressPhase.SCANNING)] + [
        ComparisonProgress(ProgressPhase.COMPARING, completed, 2) for completed in range(3)
    ]
    assert report.run_status is RunStatus.COMPLETED_WITH_ERRORS and not report.report_complete
    assert [(entry.entry_type, entry.result) for entry in report.entries] == [
        (EntryType.DIRECTORY, ResultKind.CHECK_ERROR), (EntryType.FILE, ResultKind.CHECK_ERROR),
    ]
    assert report.structure_error_count == report.file_counts[ResultKind.CHECK_ERROR] == 1


def test_late_structure_error_invalidates_a_previously_counted_step(roots, tmp_path, monkeypatch):
    source, backup = roots
    for root in roots:
        (root / "Ordner").mkdir()
        (root / "Ordner" / "A.bin").touch()
    (source / "Ordner" / "B.bin").touch()
    (backup / "Ordner" / "Z.bin").touch()
    hash_file = compare._hash_local_file
    attempted = []
    updates = []

    def replace_directory_during_hash(path, cancel, **kwargs):
        attempted.append(path.name)
        if path.name == "B.bin":
            path.parent.rename(tmp_path / "Vorher")
            path.parent.mkdir()
        return hash_file(path, cancel, **kwargs)

    monkeypatch.setattr(compare, "_hash_local_file", replace_directory_during_hash)
    report = compare.compare_directories(source, backup, progress=updates.append)

    assert attempted == ["A.bin", "A.bin", "B.bin"]
    assert updates == [ComparisonProgress(ProgressPhase.SCANNING)] + [
        ComparisonProgress(ProgressPhase.COMPARING, completed, 3) for completed in range(4)
    ]
    assert report.run_status is RunStatus.COMPLETED_WITH_ERRORS and not report.report_complete
    assert report.file_counts == dict.fromkeys(ResultKind, 0)
    assert report.structure_error_count == 1
    [entry] = report.entries
    assert (entry.relative_path, entry.entry_type, entry.result) == ("Ordner", EntryType.DIRECTORY, ResultKind.CHECK_ERROR)


@pytest.mark.parametrize("failure_at", ["callback", "hash"])
def test_progress_failure_keeps_completed_rows_in_incomplete_report(roots, monkeypatch, failure_at):
    source, backup = roots
    (source / "A.bin").touch()
    (source / "B.bin").touch()
    updates = []

    def collect(update):
        updates.append(update)
        if failure_at == "callback" and update.completed_steps == 1:
            raise RuntimeError("Fortschrittsempfänger ausgefallen")

    hash_file = compare._hash_local_file

    def hash_or_fail(path, cancel, **kwargs):
        if path.name == "B.bin":
            raise RuntimeError("Hashing ausgefallen")
        return hash_file(path, cancel, **kwargs)

    if failure_at == "hash":
        monkeypatch.setattr(compare, "_hash_local_file", hash_or_fail)
    report = compare.compare_directories(source, backup, progress=collect)

    assert updates == [
        ComparisonProgress(ProgressPhase.SCANNING),
        ComparisonProgress(ProgressPhase.COMPARING, 0, 2),
        ComparisonProgress(ProgressPhase.COMPARING, 1, 2),
    ]
    assert report.run_status is RunStatus.FAILED and not report.report_complete
    assert "RuntimeError" in report.detail and "ausgefallen" in report.detail
    assert [entry.relative_path for entry in report.entries] == ["A.bin"]


def test_abort_at_last_step_still_returns_an_incomplete_report(roots):
    source, backup = roots
    (source / "Datei.bin").touch()
    cancel = Event()

    def cancel_on_last_step(update):
        if update.completed_steps == 1:
            cancel.set()

    report = compare.compare_directories(source, backup, cancel=cancel, progress=cancel_on_last_step)

    assert cancel.is_set()
    assert report.run_status is RunStatus.ABORTED and not report.report_complete
    assert [entry.result for entry in report.entries] == [ResultKind.MISSING_IN_BACKUP]
