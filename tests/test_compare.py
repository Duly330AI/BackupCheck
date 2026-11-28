import csv
import hashlib
import json
import os
import shutil
import subprocess
import tracemalloc
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from time import perf_counter
from unittest.mock import Mock

import pytest

from backupcheck import compare
from backupcheck.models import EntryResult, EntryType, ResultKind, RunReport, RunStatus


def test_result_and_status_values():
    assert {kind.value for kind in ResultKind} == {
        "Identisch",
        "Fehlt im Backup",
        "Inhalt unterschiedlich",
        "Nur im Backup vorhanden",
        "Prüffehler",
    }
    assert {kind.value for kind in EntryType} == {"FILE", "DIRECTORY", "LINK", "SPECIAL", "CONFLICT"}
    assert {status.value for status in RunStatus} == {
        "COMPLETED", "COMPLETED_WITH_ERRORS", "ABORTED", "FAILED",
    }
    entry = EntryResult("Ordner/datei.txt", EntryType.FILE, ResultKind.CHECK_ERROR, detail="Lesefehler")
    assert RunReport(RunStatus.COMPLETED_WITH_ERRORS, (entry,)).entries == (entry,)
    for status in RunStatus:
        assert RunReport(status).report_complete is (status is RunStatus.COMPLETED)


def test_different_bytes_with_equal_size_and_mtime(tmp_path):
    source = tmp_path / "Quelle" / "Datei.txt"
    backup = tmp_path / "Backup" / "Datei.txt"
    source.parent.mkdir()
    backup.parent.mkdir()
    source.write_bytes(b"AAAA\n")
    backup.write_bytes(b"BBBB\n")
    timestamp = source.stat().st_mtime_ns
    os.utime(backup, ns=(timestamp, timestamp))
    assert source.stat().st_size == backup.stat().st_size
    assert source.stat().st_mtime_ns == backup.stat().st_mtime_ns

    report = compare.compare_directories(source.parent, backup.parent)
    [entry] = report.entries
    assert report.run_status is RunStatus.COMPLETED
    assert entry.result is ResultKind.DIFFERENT_CONTENT
    assert entry.source_size == entry.backup_size == 5
    assert entry.source_sha256 == hashlib.sha256(b"AAAA\n").hexdigest()
    assert entry.backup_sha256 == hashlib.sha256(b"BBBB\n").hexdigest()


@pytest.mark.parametrize("content", [b"", bytes(range(256))], ids=["empty", "binary"])
def test_digest_on_unicode_path(tmp_path, content):
    path = tmp_path / "Quelle" / "Straße mit Leerzeichen.bin"
    counterpart = tmp_path / "Backup" / "straße mit leerzeichen.BIN"
    path.parent.mkdir()
    counterpart.parent.mkdir()
    path.write_bytes(content)
    counterpart.write_bytes(content)
    before = path.stat()

    report = compare.compare_directories(path.parent, counterpart.parent)
    [entry] = report.entries

    assert report.run_status is RunStatus.COMPLETED and entry.result is ResultKind.IDENTICAL
    assert entry.relative_path == path.name
    assert entry.source_size == entry.backup_size == len(content)
    assert entry.source_sha256 == entry.backup_sha256 == hashlib.sha256(content).hexdigest()
    assert path.read_bytes() == content
    assert (path.stat().st_size, path.stat().st_mtime_ns) == (before.st_size, before.st_mtime_ns)


def test_file_is_opened_read_only_and_streamed_in_bounded_blocks(tmp_path, monkeypatch):
    path = tmp_path / "mehrere-bloecke.bin"
    content = bytes(range(256)) * 9000
    path.write_bytes(content)
    read_sizes = []

    @contextmanager
    def tracked_open(file_path, mode, *, buffering):
        assert os.path.samefile(file_path, path)
        assert (mode, buffering) == ("rb", 0)
        with open(file_path, mode, buffering=buffering) as stream:
            def track_read(size):
                read_sizes.append(size)
                return stream.read(size)

            yield Mock(wraps=stream, read=Mock(side_effect=track_read))

    monkeypatch.setattr(compare, "open", tracked_open, raising=False)

    result = compare._hash_local_file(path)

    assert result.sha256 == hashlib.sha256(content).hexdigest()
    assert read_sizes == [1024 * 1024] * 4  # Drei Datenblöcke und EOF.


def test_windows_ordinal_matching_preserves_names(tmp_path):
    source = tmp_path / "Quelle" / "Ordner"
    backup = tmp_path / "Backup" / "ordner"
    for parent, names in (
        (source, ["Rechnung.PDF", "Straße.txt", "name-😀.txt", "é.txt"]),
        (backup, ["rechnung.pdf", "Strasse.txt", "NAME-😀.TXT", "e\u0301.txt", "Zusatz.txt"]),
    ):
        parent.mkdir(parents=True)
        for name in names:
            (parent / name).touch()
    source_root, backup_root = compare.validate_roots(source.parent, backup.parent)

    pairs = list(compare._match_trees(compare._scan_tree(source_root), compare._scan_tree(backup_root)))

    expected = {
        "Ordner/Rechnung.PDF": ("Rechnung.PDF", "rechnung.pdf"),
        "Ordner/Straße.txt": ("Straße.txt", None),
        "ordner/Strasse.txt": (None, "Strasse.txt"),
        "Ordner/name-😀.txt": ("name-😀.txt", "NAME-😀.TXT"),
        "Ordner/é.txt": ("é.txt", None),
        "ordner/e\u0301.txt": (None, "e\u0301.txt"),
        "ordner/Zusatz.txt": (None, "Zusatz.txt"),
    }
    assert {pair.relative_path: (pair.source and pair.source.name, pair.backup and pair.backup.name)
            for pair in pairs} == expected
    report = compare.compare_directories(source_root, backup_root)
    assert report.run_status is RunStatus.COMPLETED
    assert {entry.relative_path: entry.result for entry in report.entries} == {
        path: (ResultKind.IDENTICAL if left and right else
               ResultKind.MISSING_IN_BACKUP if left else ResultKind.ONLY_IN_BACKUP)
        for path, (left, right) in expected.items()
    }
    assert len(report.entries) == len(expected)


def test_real_case_sensitive_directory_collision(tmp_path):
    source = tmp_path / "Quelle"
    backup = tmp_path / "Backup"
    source.mkdir()
    backup.mkdir()
    enable = subprocess.run(
        ["fsutil.exe", "file", "setCaseSensitiveInfo", str(source), "enable"],
        capture_output=True, text=True, errors="replace",
    )
    if enable.returncode:
        pytest.skip(f"Windows verweigert die Case-Sensitivity: {enable.stdout.strip() or enable.stderr.strip()}")
    (source / "TEST.txt").touch()
    (source / "test.txt").touch(exist_ok=False)
    (backup / "Test.txt").touch()
    report = compare.compare_directories(source, backup)
    [error] = report.entries

    assert (error.result, error.entry_type) == (ResultKind.CHECK_ERROR, EntryType.CONFLICT)
    assert all(name in error.detail for name in ("TEST.txt", "test.txt", "Test.txt", "Namenskollision"))
    assert report.run_status is RunStatus.COMPLETED_WITH_ERRORS and not report.report_complete
    assert report.structure_error_count == 1 and report.file_counts == dict.fromkeys(ResultKind, 0)


def test_long_windows_path_is_scanned_and_hashed(tmp_path):
    source = tmp_path / "Quelle"
    backup = tmp_path / "Backup"
    source.mkdir()
    backup.mkdir()
    extended, backup = compare.validate_roots(source, backup)
    parent = extended / ("a" * 100) / ("b" * 100)
    parent.mkdir(parents=True)
    file = parent / ("c" * 100 + ".bin")
    content = b"langer Pfad"
    file.write_bytes(content)
    assert len(str(file).removeprefix("\\\\?\\")) > 260

    report = compare.compare_directories(source, backup)
    [entry] = report.entries

    assert report.run_status is RunStatus.COMPLETED
    assert (entry.relative_path, entry.result) == (file.relative_to(extended).as_posix(), ResultKind.MISSING_IN_BACKUP)
    assert (entry.source_size, entry.source_sha256) == (len(content), hashlib.sha256(content).hexdigest())


def test_hashing_scanned_candidates_does_not_list_parent_again(tmp_path, monkeypatch):
    source = tmp_path / "Quelle"
    backup = tmp_path / "Backup"
    source.mkdir()
    backup.mkdir()
    for number in range(256):
        (source / f"{number:04d}.bin").write_bytes(b"x")
    source, backup = compare.validate_roots(source, backup)
    listing = Mock(wraps=os.scandir)
    monkeypatch.setattr(compare, "scandir", listing)
    pairs = list(compare._match_trees(compare._scan_tree(source), compare._scan_tree(backup)))
    assert len(pairs) == 256
    assert listing.call_count == 2
    listing.side_effect = AssertionError("Keine erneute Vollauflistung während des Hashens")

    for pair in pairs:
        assert compare._hash_local_file(pair.source).sha256 == hashlib.sha256(b"x").hexdigest()
    assert listing.call_count == 2


def test_changed_hardlink_uses_fresh_size_and_file_id(tmp_path):
    source = tmp_path / "Quelle"
    backup = tmp_path / "Backup"
    source.mkdir()
    backup.mkdir()
    original = source / "original.bin"
    link = tmp_path / "alias.bin"
    original.write_bytes(b"alt")
    os.link(original, link)
    content = b"neuer Inhalt ueber Hardlink"
    link.write_bytes(content)
    with os.scandir(source) as entries:
        cached = next(entries).stat(follow_symlinks=False)
    current = os.lstat(original)
    assert (cached.st_ino, current.st_size) == (0, len(content))
    assert current.st_ino == os.lstat(link).st_ino != 0

    report = compare.compare_directories(source, backup)
    [entry] = report.entries

    assert report.run_status is RunStatus.COMPLETED and entry.result is ResultKind.MISSING_IN_BACKUP
    assert (entry.source_size, entry.source_sha256) == (len(content), hashlib.sha256(content).hexdigest())


def test_full_comparison_matches_all_m1_fixture_rows_and_preserves_files(tmp_path):
    fixture = Path(__file__).parent / "fixtures" / "basic"
    manifest = json.loads((fixture / "EXPECTED_RESULTS.json").read_text(encoding="utf-8"))
    sides = ("Quelle", "Backup")

    def snapshot(base):
        files = {}
        for side in sides:
            for path in (base / side).rglob("*"):
                if path.is_file():
                    info = path.stat()
                    files[path.relative_to(base).as_posix()] = (
                        info.st_size, info.st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest(),
                    )
        return files

    original = snapshot(fixture)
    for side in sides:
        shutil.copytree(fixture / side, tmp_path / side)
    copied = snapshot(tmp_path)
    assert len(original) == 12 and copied == original

    report = compare.compare_directories(tmp_path / "Quelle", tmp_path / "Backup")

    assert report.run_status is RunStatus.COMPLETED and report.report_complete
    assert report.file_counts == manifest["expected_counts"] and report.structure_error_count == 0
    assert len(report.entries) == len(manifest["cases"]) == 7
    by_path = {entry.relative_path: entry for entry in report.entries}
    assert by_path.keys() == {case["relative_path"] for case in manifest["cases"]}
    for case in manifest["cases"]:
        entry = by_path[case["relative_path"]]
        assert entry == EntryResult(
            case["relative_path"], EntryType.FILE, ResultKind(case["expected_status"]),
            case["source_bytes"], case["backup_bytes"], case["source_sha256"], case["backup_sha256"],
        )
    with (fixture / "EXPECTED_RESULTS.csv").open(encoding="utf-8-sig", newline="") as stream:
        csv_cases = list(csv.DictReader(stream, delimiter=";"))
    assert len(csv_cases) == len(by_path)
    assert {case["relativer_pfad"] for case in csv_cases} == by_path.keys()
    for case in csv_cases:
        entry = by_path[case["relativer_pfad"]]
        assert entry.result.value == case["erwartete_kategorie"]
        assert entry.source_size == (int(case["quelle_bytes"]) if case["quelle_bytes"] else None)
        assert entry.backup_size == (int(case["backup_bytes"]) if case["backup_bytes"] else None)
        assert entry.source_sha256 == (case["quelle_sha256"] or None)
        assert entry.backup_sha256 == (case["backup_sha256"] or None)
    assert snapshot(tmp_path) == copied
    assert snapshot(fixture) == original


def test_empty_trees_complete_with_exactly_five_zero_file_counts(tmp_path):
    source, backup = (tmp_path / name for name in ("Quelle", "Backup"))
    source.mkdir()
    backup.mkdir()
    (source / "leer").mkdir()

    report = compare.compare_directories(str(source), str(backup))

    assert report.run_status is RunStatus.COMPLETED and report.report_complete
    assert report.entries == ()
    assert report.file_counts == dict.fromkeys(ResultKind, 0)
    assert report.structure_error_count == 0


@pytest.mark.parametrize("entry", [
    EntryResult("Datei.bin", EntryType.FILE, ResultKind.CHECK_ERROR),
    EntryResult(".", EntryType.DIRECTORY, ResultKind.CHECK_ERROR),
    EntryResult("Unklar", EntryType.SPECIAL, ResultKind.IDENTICAL),
])
def test_completed_run_rejects_file_errors_and_unresolved_structure(entry):
    with pytest.raises(ValueError, match="Prüffehler oder ungeklärten Bereiche"):
        RunReport(RunStatus.COMPLETED, [entry])


def test_run_report_copies_mutable_entries_and_rejects_unresolved_run_detail():
    entries = []
    report = RunReport(RunStatus.COMPLETED, entries)
    entries.append(EntryResult("Fehler", EntryType.FILE, ResultKind.CHECK_ERROR))
    assert report.report_complete and report.entries == ()

    with pytest.raises(ValueError, match="Prüffehler oder ungeklärten Bereiche"):
        RunReport(RunStatus.COMPLETED, detail="Erfassung unvollständig")


def test_wp04_workload_and_cooperative_abort(tmp_path, monkeypatch):
    source, backup = (tmp_path / name for name in ("Quelle", "Backup"))
    page = bytes(range(256)) * 16
    big_block = page * 256
    before = {}
    expected = {}
    for index in range(1_200):
        source_name = f"Gruppe-{index // 100:02}/Daten/{index:04}.bin"
        backup_name = source_name.lower()
        digests = [None, None]
        sizes = [None, None]
        for side, root, name in ((0, source, source_name), (1, backup, backup_name)):
            if (side == 0 and index >= 1_100) or (side == 1 and 1_000 <= index < 1_100):
                continue
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            marker = b"B" if side == 1 and index < 50 else b"A"
            block = big_block if index == 550 else index.to_bytes(4, "little") + marker + page[5:]
            digest = hashlib.sha256()
            with path.open("xb") as stream:
                for _ in range(32 if index == 550 else 1):
                    stream.write(block)
                    digest.update(block)
            info = path.stat()
            before[path] = (info.st_size, info.st_mtime_ns)
            digests[side] = digest.hexdigest()
            sizes[side] = info.st_size
        kind = (
            ResultKind.DIFFERENT_CONTENT if index < 50 else ResultKind.IDENTICAL if index < 1_000
            else ResultKind.MISSING_IN_BACKUP if index < 1_100 else ResultKind.ONLY_IN_BACKUP
        )
        relative_path = source_name if sizes[0] is not None else backup_name
        expected[relative_path] = (kind, *sizes, *digests)

    def run_metered(abort):
        cancel = Event()
        meter = dict.fromkeys(("opens", "eof", "reads", "bytes", "max_requested", "max_returned"), 0)
        signal_time = None

        class MeteredReader:
            def __init__(self, stream, requests_abort):
                self.stream = stream
                self.requests_abort = requests_abort

            def fileno(self):
                return self.stream.fileno()

            def read(self, size):
                nonlocal signal_time
                assert 0 < size <= 1024 * 1024
                data = self.stream.read(size)
                meter["reads"] += 1
                meter["eof"] += not data
                meter["bytes"] += len(data)
                meter["max_requested"] = max(meter["max_requested"], size)
                meter["max_returned"] = max(meter["max_returned"], len(data))
                if self.requests_abort:
                    assert data and signal_time is None
                    cancel.set()
                    signal_time = perf_counter()
                return data

        @contextmanager
        def measured_open(path, mode, *, buffering):
            assert (mode, buffering) == ("rb", 0)
            meter["opens"] += 1
            requests_abort = abort and path.name == "0550.bin" and path.parents[2].name == "Backup"
            with open(path, mode, buffering=buffering) as stream:
                yield MeteredReader(stream, requests_abort)

        with monkeypatch.context() as patch:
            patch.setattr(compare, "open", measured_open, raising=False)
            tracemalloc.start()
            try:
                started = perf_counter()
                report = compare.compare_directories(source, backup, cancel=cancel)
                finished = perf_counter()
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
        print(json.dumps({
            "scenario": "abort" if abort else "complete",
            "elapsed_s": round(finished - started, 3),
            "signal_to_return_ms": None if signal_time is None else round((finished - signal_time) * 1_000, 3),
            "python_heap_peak_bytes": peak, "result_rows": len(report.entries),
            "status": report.run_status, "report_complete": report.report_complete,
            "file_counts": report.file_counts, "structure_errors": report.structure_error_count, **meter,
        }, ensure_ascii=True))
        return report, meter

    for abort in (False, True):
        report, meter = run_metered(abort)
        expected_rows = dict(list(expected.items())[:550]) if abort else expected
        actual = {
            row.relative_path: (row.result, row.source_size, row.backup_size, row.source_sha256, row.backup_sha256)
            for row in report.entries
        }
        assert len(report.entries) == len(expected_rows) and actual == expected_rows
        assert all(row.entry_type is EntryType.FILE for row in report.entries)
        assert report.run_status is (RunStatus.ABORTED if abort else RunStatus.COMPLETED)
        assert report.report_complete is (not abort) and report.structure_error_count == 0
        assert report.file_counts == dict(zip(ResultKind, (500, 0, 50, 0, 0) if abort else (950, 100, 50, 100, 0)))
        assert meter["opens"] == (1_102 if abort else len(before)) and len(before) == 2_200
        assert meter["eof"] == (1_101 if abort else 2_200)
        assert meter["max_requested"] == meter["max_returned"] == 1024 * 1024
        assert meter["bytes"] == (39_108_608 if abort else sum(size for size, _ in before.values()))
    for path, original in before.items():
        info = path.stat()
        assert (info.st_size, info.st_mtime_ns) == original
