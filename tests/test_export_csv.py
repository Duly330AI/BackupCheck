import codecs
import csv
import ctypes
import os
import subprocess
from _winapi import CreateJunction
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path
from unittest.mock import Mock

import pytest

from backupcheck import compare, export_csv as exporter
from backupcheck.models import EntryResult, EntryType, ResultKind, RunReport, RunStatus


HEADER = (
    "record_type;run_status;report_complete;relative_path;entry_type;result;"
    "source_size;backup_size;source_sha256;backup_sha256;detail"
)
DIGEST = "aF" * 32


@pytest.fixture
def roots(tmp_path):
    source, backup = tmp_path / "Quelle", tmp_path / "Backup"
    source.mkdir()
    backup.mkdir()
    return source, backup


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.reader(stream, delimiter=";", strict=True))


@pytest.mark.parametrize("status", RunStatus)
def test_empty_report_has_exact_header_and_run_metadata(roots, tmp_path, status):
    destination = tmp_path / "Prüfbericht.csv"
    result = exporter.export_csv(RunReport(status), *roots, destination)
    complete = "true" if status is RunStatus.COMPLETED else "false"

    assert result.samefile(destination)
    assert destination.read_bytes() == codecs.BOM_UTF8 + (
        f"{HEADER}\r\nRUN;{status.value};{complete};;;;;;;;\r\n".encode("utf-8")
    )
    assert read_rows(destination) == [HEADER.split(";"), ["RUN", status.value, complete] + [""] * 8]
    assert set(tmp_path.iterdir()) == {*roots, destination}


@pytest.mark.parametrize("status", [RunStatus.ABORTED, RunStatus.FAILED, RunStatus.COMPLETED_WITH_ERRORS])
def test_incomplete_export_preserves_results_types_sizes_and_hashes(roots, tmp_path, status):
    entries = (
        EntryResult("E.bin", EntryType.FILE, ResultKind.CHECK_ERROR, detail="Lesen verweigert"),
        EntryResult("A.bin", EntryType.FILE, ResultKind.IDENTICAL, 0, 0, DIGEST, DIGEST),
        EntryResult("B.bin", EntryType.FILE, ResultKind.MISSING_IN_BACKUP, 0, source_sha256=DIGEST),
        EntryResult("C.bin", EntryType.FILE, ResultKind.DIFFERENT_CONTENT, 1, 2, DIGEST, "b" * 64),
        EntryResult("D.bin", EntryType.FILE, ResultKind.ONLY_IN_BACKUP, backup_size=0, backup_sha256=DIGEST),
        *(EntryResult(kind.value, kind, ResultKind.CHECK_ERROR, detail="Bereich unbekannt")
          for kind in EntryType if kind is not EntryType.FILE),
    )
    report = RunReport(status, entries, detail="Laufhinweis")
    target = tmp_path / "result.csv"
    exporter.export_csv(report, *roots, target)

    _, run, *rows = read_rows(target)
    assert run == ["RUN", status.value, "false"] + [""] * 8
    assert all(len(row) == 11 and row[:3] == ["ENTRY", "", ""] for row in rows)
    by_path = {row[3]: row[4:] for row in rows}
    assert by_path == {
        "./A.bin": ["FILE", "Identisch", "0", "0", DIGEST, DIGEST, ""],
        "./B.bin": ["FILE", "Fehlt im Backup", "0", "", DIGEST, "", ""],
        "./C.bin": ["FILE", "Inhalt unterschiedlich", "1", "2", DIGEST, "b" * 64, ""],
        "./D.bin": ["FILE", "Nur im Backup vorhanden", "", "0", "", DIGEST, ""],
        "./E.bin": ["FILE", "Prüffehler", "", "", "", "", "Fehler: Lesen verweigert"],
        **{f"./{kind.value}": [kind.value, "Prüffehler", "", "", "", "", "Fehler: Bereich unbekannt"]
           for kind in EntryType if kind is not EntryType.FILE},
    }
    assert report == RunReport(status, entries, detail="Laufhinweis")
    assert report.entries is entries and not report.report_complete


def test_path_and_detail_formula_prefixes_and_quoting_round_trip(roots, tmp_path):
    names_and_details = {
        '=Formel\\Kind;"ß"\r\nZeile.txt': ('=SUM(1;2) "ä"\r\nZeile', False),
        "+Summe.txt": ("Hinweis: @Bereits geschützt", False),
        "-Wert.txt": ("Fehler: -Bereits geschützt", True),
        "@Operator.txt": ("+Fremder Text", True),
    }
    entries = tuple(
        EntryResult(path, EntryType.FILE, ResultKind.CHECK_ERROR if error else ResultKind.IDENTICAL, detail=detail)
        for path, (detail, error) in names_and_details.items()
    )
    destination = tmp_path / "quoted.csv"
    exporter.export_csv(RunReport(RunStatus.COMPLETED_WITH_ERRORS, entries), *roots, destination)

    assert b'""' in destination.read_bytes()
    rows = read_rows(destination)[2:]
    assert all(row[3].startswith("./") and row[-1].startswith(("Fehler: ", "Hinweis: ")) for row in rows)
    assert {row[3].removeprefix("./"): row[-1] for row in rows} == {
        '=Formel/Kind;"ß"\r\nZeile.txt': 'Hinweis: =SUM(1;2) "ä"\r\nZeile',
        "+Summe.txt": "Hinweis: @Bereits geschützt",
        "-Wert.txt": "Fehler: -Bereits geschützt",
        "@Operator.txt": "Fehler: +Fremder Text",
    }


def test_windows_ordinal_sort_uses_components_then_original_spelling_and_type(roots, tmp_path):
    order = [
        ("A/Kind.txt", EntryType.FILE), ("A!.txt", EntryType.FILE),
        ("Strasse.txt", EntryType.FILE), ("Straße.txt", EntryType.FILE),
        ("Z.txt", EntryType.DIRECTORY), ("Z.txt", EntryType.FILE), ("Z.txt", EntryType.LINK),
        ("z.txt", EntryType.FILE),
    ]
    entries = [EntryResult(path, kind, ResultKind.CHECK_ERROR) for path, kind in order]
    first, second = tmp_path / "first.csv", tmp_path / "second.csv"
    exporter.export_csv(RunReport(RunStatus.COMPLETED_WITH_ERRORS, tuple(reversed(entries))), *roots, first)
    exporter.export_csv(RunReport(RunStatus.COMPLETED_WITH_ERRORS, tuple(entries[::2] + entries[1::2])), *roots, second)

    assert first.read_bytes() == second.read_bytes()
    assert [(row[3][2:], row[4]) for row in read_rows(first)[2:]] == order


def test_comparison_and_export_keep_source_spelling_and_visible_differences(roots, tmp_path):
    source, backup = roots
    (source / "Rechnung.PDF").write_bytes(b"alpha")
    (backup / "rechnung.pdf").write_bytes(b"omega")
    (backup / "NurBackup.PDF").touch()
    report = compare.compare_directories(source, backup)
    destination = tmp_path / "Quelle Kopie" / "result.csv"
    destination.parent.mkdir()
    destination.write_bytes(b"vorheriger Bericht")
    fingerprints = {path: (path.read_bytes(), path.stat().st_mtime_ns) for root in roots for path in root.iterdir()}

    exporter.export_csv(report, *roots, destination)

    _, run, only_backup, paired = read_rows(destination)
    assert run[1:3] == ["COMPLETED", "true"]
    assert only_backup[3:6] == ["./NurBackup.PDF", "FILE", "Nur im Backup vorhanden"]
    assert paired[3:6] == ["./Rechnung.PDF", "FILE", "Inhalt unterschiedlich"]
    assert paired[-1] == "Hinweis: " + report.entries[1].detail
    assert "rechnung.pdf" in paired[-1]
    assert report.report_complete
    assert set(destination.parent.iterdir()) == {destination}
    assert fingerprints == {path: (path.read_bytes(), path.stat().st_mtime_ns)
                            for root in roots for path in root.iterdir()}


@pytest.mark.parametrize("root_index", [0, 1])
@pytest.mark.parametrize("nested", [False, True])
def test_writes_within_either_tree_are_rejected(roots, monkeypatch, root_index, nested):
    parent = roots[root_index]
    if nested:
        parent = parent / "Tief" / "Darunter"
        parent.mkdir(parents=True)
    destination = parent / "blocked.csv"
    staging = Mock(side_effect=AssertionError("Datei im Prüfbaum angelegt"))
    monkeypatch.setattr(exporter, "NamedTemporaryFile", staging)
    report = RunReport(RunStatus.ABORTED, detail="Teilbericht")

    with pytest.raises(exporter.CsvExportError, match="außerhalb"):
        exporter.export_csv(report, *roots, destination)
    staging.assert_not_called()
    assert list(parent.iterdir()) == []
    assert report == RunReport(RunStatus.ABORTED, detail="Teilbericht")


@pytest.mark.parametrize("name", ["relativ.csv", "NUL.txt", "A.csv:stream", "fehlt/result.csv", "folder", "file.csv\\"])
def test_invalid_export_targets_do_not_create_files(roots, tmp_path, name):
    (tmp_path / "folder").mkdir()
    destination = name if name == "relativ.csv" else str(tmp_path) + "\\" + name

    with pytest.raises(exporter.CsvExportError):
        exporter.export_csv(RunReport(RunStatus.COMPLETED), *roots, destination)
    assert set(tmp_path.iterdir()) == {*roots, tmp_path / "folder"}
    assert list((tmp_path / "folder").iterdir()) == []


@pytest.mark.parametrize("destination", [r"\\server\share\result.csv", r"\\?\UNC\server\share\result.csv"])
def test_unc_is_rejected_before_touching_any_destination(roots, monkeypatch, destination):
    root_info = Mock(side_effect=AssertionError("Pfad-I/O trotz unzulässigem Exportziel"))
    monkeypatch.setattr(exporter, "_root_info", root_info)

    with pytest.raises(exporter.CsvExportError, match="kein UNC-/Netzwerkpfad"):
        exporter.export_csv(RunReport(RunStatus.COMPLETED), *roots, destination)
    root_info.assert_not_called()


@pytest.mark.parametrize("device, drive_type", [(r"\Device\LanmanRedirector\dummy", 4), (r"\Device\HarddiskVolume3", 0)])
def test_remote_or_unconfirmed_drive_is_rejected_before_path_io(roots, monkeypatch, device, drive_type):
    monkeypatch.setattr(compare, "_device_target", Mock(return_value=device))
    monkeypatch.setattr(compare, "_get_drive_type", Mock(return_value=drive_type))
    root_info = Mock(side_effect=AssertionError("Unerwartete Pfadvalidierung"))
    monkeypatch.setattr(exporter, "_root_info", root_info)

    with pytest.raises(exporter.CsvExportError, match="(Netzlaufwerk|bestätigter lokaler Datenträger)"):
        exporter.export_csv(RunReport(RunStatus.COMPLETED), *roots, r"Z:\result.csv")
    root_info.assert_not_called()


def test_junction_into_source_or_to_destination_is_rejected(roots, tmp_path):
    source, _ = roots
    target = source / "Daten"
    target.mkdir()
    junction = tmp_path / "Alias"
    CreateJunction(str(source), str(junction))
    try:
        with pytest.raises(exporter.CsvExportError, match="Reparse Point"):
            exporter.export_csv(RunReport(RunStatus.COMPLETED), *roots, junction / "Daten" / "result.csv")
        with pytest.raises(exporter.CsvExportError, match="Reparse Point"):
            exporter.export_csv(RunReport(RunStatus.COMPLETED), *roots, junction)
        assert list(target.iterdir()) == []
    finally:
        junction.rmdir()


def test_subst_into_backup_is_rejected(roots):
    _, backup = roots
    drives = ctypes.WinDLL("kernel32", use_last_error=True).GetLogicalDrives
    drives.restype = wintypes.DWORD
    mask = drives()
    if not mask:
        raise ctypes.WinError(ctypes.get_last_error())
    letter = next((chr(ord("A") + index) for index in range(25, 2, -1) if not mask & (1 << index)), None)
    if letter is None:
        pytest.skip("Kein freier Laufwerksbuchstabe für SUBST.")
    drive = letter + ":"
    subprocess.run(["subst.exe", drive, str(backup)], check=True, capture_output=True)
    try:
        with pytest.raises(exporter.CsvExportError, match="außerhalb"):
            exporter.export_csv(RunReport(RunStatus.COMPLETED), *roots, drive + "\\result.csv")
        assert list(backup.iterdir()) == []
    finally:
        subprocess.run(["subst.exe", drive, "/D"], check=True, capture_output=True)


def test_real_volume_alias_and_full_drive_root_are_rejected(roots, tmp_path, monkeypatch):
    source, _ = roots
    volume_name = ctypes.WinDLL("kernel32", use_last_error=True).GetVolumeNameForVolumeMountPointW
    volume_name.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
    volume_name.restype = wintypes.BOOL
    buffer = ctypes.create_unicode_buffer(64)
    if not volume_name(tmp_path.anchor, buffer, len(buffer)):
        raise ctypes.WinError(ctypes.get_last_error())
    alias = Path(buffer.value).joinpath(*source.parts[1:])
    assert alias.samefile(source)
    report = RunReport(RunStatus.COMPLETED)
    with pytest.raises(exporter.CsvExportError, match="außerhalb"):
        exporter.export_csv(report, *roots, alias / "result.csv")

    root_info = exporter._root_info
    second_root = Path("Q:/")

    def simulate_second_volume(path):
        if path == second_root:
            return second_root, ((-1, 0),)
        return root_info(path)

    monkeypatch.setattr(exporter, "_root_info", simulate_second_volume)
    with pytest.raises(exporter.CsvExportError, match="außerhalb"):
        exporter.export_csv(report, Path(tmp_path.anchor), second_root, tmp_path / "result.csv")
    assert set(tmp_path.iterdir()) == set(roots)


def test_hardlink_to_source_is_rejected_without_changing_file_or_link(roots, tmp_path):
    source, _ = roots
    original = source / "Daten.csv"
    original.write_bytes(b"original")
    destination = tmp_path / "result.csv"
    os.link(original, destination)

    with pytest.raises(exporter.CsvExportError, match="Hardlinks"):
        exporter.export_csv(RunReport(RunStatus.COMPLETED), *roots, destination)
    assert destination.samefile(original)
    assert original.read_bytes() == b"original" and original.stat().st_nlink == 2


def test_changed_destination_parent_is_rejected_before_staging(roots, tmp_path, monkeypatch):
    source, _ = roots
    parent = tmp_path / "Ausgabe"
    parent.mkdir()
    real_hold = exporter._hold_target_parent

    def replace_parent(target, handles):
        parent.rename(tmp_path / "AusgabeAlt")
        CreateJunction(str(source), str(parent))
        return real_hold(target, handles)

    staging = Mock(side_effect=AssertionError("Datei über ersetzten Elternpfad angelegt"))
    monkeypatch.setattr(exporter, "_hold_target_parent", replace_parent)
    monkeypatch.setattr(exporter, "NamedTemporaryFile", staging)
    try:
        with pytest.raises(exporter.CsvExportError, match="Reparse Point|geändert"):
            exporter.export_csv(RunReport(RunStatus.COMPLETED), *roots, parent / "result.csv")
        staging.assert_not_called()
        assert list(source.iterdir()) == []
    finally:
        parent.rmdir()


def test_destination_appearing_during_write_is_kept_and_staging_is_removed(roots, tmp_path, monkeypatch):
    destination = tmp_path / "result.csv"
    real_staging = exporter.NamedTemporaryFile

    @contextmanager
    def create_concurrent_file(*args, **kwargs):
        with real_staging(*args, **kwargs) as stream:
            yield stream
        destination.write_bytes(b"parallel angelegt")

    monkeypatch.setattr(exporter, "NamedTemporaryFile", create_concurrent_file)
    with pytest.raises(exporter.CsvExportError, match="hat sich geändert"):
        exporter.export_csv(RunReport(RunStatus.COMPLETED), *roots, destination)
    assert destination.read_bytes() == b"parallel angelegt"
    assert set(tmp_path.iterdir()) == {*roots, destination}


def test_windows_protects_export_parent_from_rename_during_write(roots, tmp_path, monkeypatch):
    parent = tmp_path / "Ausgabe"
    parent.mkdir()
    destination = parent / "result.csv"
    real_staging = exporter.NamedTemporaryFile

    def try_to_move_parent(*args, **kwargs):
        with pytest.raises(PermissionError):
            parent.rename(tmp_path / "AusgabeVerschoben")
        return real_staging(*args, **kwargs)

    monkeypatch.setattr(exporter, "NamedTemporaryFile", try_to_move_parent)
    exporter.export_csv(RunReport(RunStatus.COMPLETED), *roots, destination)
    assert set(parent.iterdir()) == {destination}


def test_file_replaced_by_hardlink_during_write_is_rejected(roots, tmp_path, monkeypatch):
    original = roots[0] / "Daten.csv"
    original.write_bytes(b"original")
    destination = tmp_path / "result.csv"
    destination.write_bytes(b"bisheriger Bericht")
    real_staging = exporter.NamedTemporaryFile

    @contextmanager
    def replace_target(*args, **kwargs):
        with real_staging(*args, **kwargs) as stream:
            yield stream
        destination.unlink()
        os.link(original, destination)

    monkeypatch.setattr(exporter, "NamedTemporaryFile", replace_target)
    with pytest.raises(exporter.CsvExportError, match="Hardlinks"):
        exporter.export_csv(RunReport(RunStatus.COMPLETED), *roots, destination)
    assert destination.samefile(original)
    assert original.read_bytes() == b"original" and original.stat().st_nlink == 2
    assert set(tmp_path.iterdir()) == {*roots, destination}


def test_write_failure_keeps_existing_report_and_removes_staging_file(roots, tmp_path, monkeypatch):
    destination = tmp_path / "result.csv"
    destination.write_bytes(b"bisheriger Bericht")
    real_writer = exporter.csv.writer

    def fail_after_first_row(stream, **options):
        writer = real_writer(stream, **options)
        writer.writerow(["Teilinhalt"])
        raise OSError("simulierter Schreibfehler")

    monkeypatch.setattr(exporter.csv, "writer", fail_after_first_row)
    with pytest.raises(exporter.CsvExportError, match="simulierter Schreibfehler"):
        exporter.export_csv(RunReport(RunStatus.COMPLETED), *roots, destination)
    assert destination.read_bytes() == b"bisheriger Bericht"
    assert set(tmp_path.iterdir()) == {*roots, destination}


@pytest.mark.parametrize("field", ["source_size", "backup_sha256"])
def test_invalid_report_metadata_cannot_emit_formula_cells(roots, tmp_path, field):
    entry = EntryResult("Daten.bin", EntryType.FILE, ResultKind.IDENTICAL, **{field: "=Formel"})
    report = RunReport(RunStatus.COMPLETED, (entry,))
    destination = tmp_path / "result.csv"
    with pytest.raises(exporter.CsvExportError, match="ungültig"):
        exporter.export_csv(report, *roots, destination)
    assert not destination.exists()
