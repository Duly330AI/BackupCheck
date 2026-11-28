import ctypes
import hashlib
import os
import stat
import subprocess
from _winapi import CreateJunction
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backupcheck import compare
from backupcheck.models import EntryResult, EntryType, ResultKind, RunStatus


@pytest.fixture
def replace_read(monkeypatch):
    def install(handler):
        @contextmanager
        def hooked_open(path, mode, *, buffering):
            with open(path, mode, buffering=buffering) as stream:
                yield Mock(wraps=stream, read=Mock(side_effect=lambda size: handler(stream, size)))

        monkeypatch.setattr(compare, "open", hooked_open, raising=False)

    return install


def forbid_open(monkeypatch):
    def unexpected_open(*args, **kwargs):
        pytest.fail("Die Datei wurde trotz fehlender Freigabe zum Lesen geöffnet.")

    monkeypatch.setattr(compare, "open", unexpected_open, raising=False)


def test_missing_file(tmp_path, monkeypatch):
    forbid_open(monkeypatch)
    with pytest.raises(compare.FileCheckError, match="nicht gefunden"):
        compare._hash_local_file(tmp_path / "verschwunden.bin")


def test_denied_open(tmp_path, monkeypatch):
    path = tmp_path / "gesperrt.bin"
    path.write_bytes(b"Inhalt")
    denied = Mock(side_effect=PermissionError("simuliert"))
    monkeypatch.setattr(compare, "open", denied, raising=False)

    with pytest.raises(compare.FileCheckError, match="Zugriff.*verweigert.*simuliert") as exc:
        compare._hash_local_file(path)
    assert isinstance(exc.value.__cause__, PermissionError)


def test_read_error_after_first_block(tmp_path, replace_read):
    path = tmp_path / "lesefehler.bin"
    path.write_bytes(b"x" * (1024 * 1024 + 1))

    def read_with_error(stream, size):
        if stream.tell() > 0:
            raise OSError("simulierter Lesefehler")
        return stream.read(size)

    replace_read(read_with_error)
    with pytest.raises(compare.FileCheckError, match="simulierter Lesefehler") as exc:
        compare._hash_local_file(path)
    assert isinstance(exc.value.__cause__, OSError)


def test_premature_eof_without_metadata_change(tmp_path, replace_read):
    path = tmp_path / "unvollstaendig.bin"
    path.write_bytes(b"Inhalt")

    replace_read(lambda stream, size: b"")
    with pytest.raises(compare.FileCheckError, match="erkennbar geändert"):
        compare._hash_local_file(path)


def test_changed_mtime_during_read(tmp_path, replace_read):
    path = tmp_path / "aenderung.bin"
    path.write_bytes(b"Inhalt")
    before = path.stat()

    def read_during_change(stream, size):
        data = stream.read(size)
        if data:
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns - 2_000_000_000))
        return data

    replace_read(read_during_change)
    with pytest.raises(compare.FileCheckError, match="erkennbar geändert"):
        compare._hash_local_file(path)


def test_cancel_before_open(tmp_path, monkeypatch):
    forbid_open(monkeypatch)
    cancel = Event()
    cancel.set()
    with pytest.raises(compare.HashAborted):
        compare._hash_local_file(tmp_path / "unberuehrt.bin", cancel)


@pytest.mark.parametrize("stop_at_eof", [False, True], ids=["between-blocks", "at-eof"])
def test_cancel_during_read(tmp_path, replace_read, stop_at_eof):
    path = tmp_path / "abbruch.bin"
    path.write_bytes(b"x" * (1024 * 1024 + 1))
    cancel = Event()

    def read_and_cancel(stream, size):
        assert not cancel.is_set()
        block = stream.read(size)
        if not stop_at_eof or not block:
            cancel.set()
        return block

    replace_read(read_and_cancel)
    with pytest.raises(compare.HashAborted):
        compare._hash_local_file(path, cancel)


@pytest.mark.parametrize(("attributes", "message"), [
    (stat.FILE_ATTRIBUTE_REPARSE_POINT | 0x00080000, "Reparse Point"),  # PINNED
    (0x00040000, "Recall-Attribut"),  # RECALL_ON_OPEN
    (0x00400000, "Recall-Attribut"),  # RECALL_ON_DATA_ACCESS
    (None, "Dateiattribute konnten nicht sicher ermittelt werden"),
], ids=["pinned-reparse", "recall-on-open", "recall-on-data-access", "unknown"])
def test_unsafe_enumeration_metadata_prevents_open(tmp_path, monkeypatch, attributes, message):
    path = tmp_path / "unsicher.bin"
    path.write_bytes(b"Inhalt")
    forbid_open(monkeypatch)
    real_find_attributes = compare._find_attributes
    real_lstat = os.lstat

    def find_attributes(candidate):
        return attributes if candidate.name == path.name else real_find_attributes(candidate)

    def lstat(candidate, *args, **kwargs):
        assert Path(candidate).name != path.name, "Kein lstat auf bereits blockierten Einträgen"
        return real_lstat(candidate, *args, **kwargs)

    monkeypatch.setattr(compare, "_find_attributes", find_attributes)
    monkeypatch.setattr(compare.os, "lstat", lstat)
    with pytest.raises(compare.FileCheckError, match=message):
        compare._hash_local_file(path)


def test_directory_is_never_opened_as_file(tmp_path, monkeypatch):
    directory = tmp_path / "Ordner"
    directory.mkdir()
    forbid_open(monkeypatch)

    with pytest.raises(compare.FileCheckError, match="keine reguläre Datei"):
        compare._hash_local_file(directory)


def test_real_windows_file_symlink_is_never_opened(tmp_path, monkeypatch):
    source = tmp_path / "quelle"
    source.mkdir()
    path = source / "link.bin"
    target = tmp_path / "ziel.bin"
    target.write_bytes(b"Datei hinter dem Link")
    try:
        path.symlink_to(target)
    except OSError as error:
        if error.winerror == 1314:
            pytest.skip("Windows erlaubt diesem Prozess keine Erstellung von Symlinks.")
        raise
    forbid_open(monkeypatch)

    with pytest.raises(compare.FileCheckError, match="Reparse Point"):
        compare._hash_local_file(path)
    other = tmp_path / "backup"
    other.mkdir()
    source, other = compare.validate_roots(source, other)
    [error] = compare._match_trees(compare._scan_tree(source), compare._scan_tree(other))
    assert (error.result, error.entry_type) == (ResultKind.CHECK_ERROR, EntryType.FILE)


def test_real_windows_junction_is_rejected_before_open(tmp_path, monkeypatch):
    junction = tmp_path / "junction"
    target = tmp_path / "zielordner"
    target.mkdir()
    CreateJunction(str(target), str(junction))
    forbid_open(monkeypatch)

    try:
        with pytest.raises(compare.FileCheckError, match="Reparse Point"):
            compare._hash_local_file(junction)
    finally:
        junction.rmdir()


def test_real_windows_offline_attribute_prevents_open(tmp_path, monkeypatch):
    path = tmp_path / "offline.bin"
    path.write_bytes(b"Lokale Testdaten")
    set_file_attributes = ctypes.WinDLL("kernel32", use_last_error=True).SetFileAttributesW
    set_file_attributes.argtypes = (wintypes.LPCWSTR, wintypes.DWORD)
    set_file_attributes.restype = wintypes.BOOL
    forbid_open(monkeypatch)

    if not set_file_attributes(str(path), stat.FILE_ATTRIBUTE_OFFLINE):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        with pytest.raises(compare.FileCheckError, match="offline gekennzeichnet"):
            compare._hash_local_file(path)
    finally:
        if not set_file_attributes(str(path), stat.FILE_ATTRIBUTE_NORMAL):
            raise ctypes.WinError(ctypes.get_last_error())


@pytest.mark.parametrize("source_path", [
    r"\\server\share\backup", r"\\?\UNC\server\share\backup", r"//server/share/backup",
    r"\\.\C:\Windows", r"\\?\GLOBALROOT\Device\HarddiskVolume3\Windows", r"C:relativ",
])
def test_unc_and_unsafe_namespaces_are_rejected_before_path_io(source_path, tmp_path, monkeypatch):
    monkeypatch.setattr(compare, "_device_target", Mock(side_effect=AssertionError("Geräteabfrage")))
    monkeypatch.setattr(compare, "_find_attributes", Mock(side_effect=AssertionError("Verzeichnisabfrage")))
    with pytest.raises(compare.RootValidationError, match="absolute lokale"):
        compare.validate_roots(source_path, tmp_path)


@pytest.mark.parametrize("target", [
    r"\Device\LanmanRedirector\;Z:0000000000000001\server\share",
    r"\Device\Mup\server\share",
    r"\??\UNC\server\share",
])
def test_remote_drive_targets_are_rejected_without_filesystem_calls(target, tmp_path, monkeypatch):
    monkeypatch.setattr(compare, "_device_target", Mock(return_value=target))
    monkeypatch.setattr(compare, "_get_drive_type", Mock(side_effect=AssertionError("Remote-Abfrage")))
    monkeypatch.setattr(compare, "_find_attributes", Mock(side_effect=AssertionError("Verzeichnisabfrage")))
    with pytest.raises(compare.RootValidationError, match="Netzlaufwerk|Netzwerkpfad"):
        compare.validate_roots("Z:\\pruefung", tmp_path)


@pytest.mark.parametrize(("drive_type", "message"), [(4, "Netzlaufwerk"), (0, "kein bestätigter")])
def test_remote_or_unknown_drive_type_is_rejected(drive_type, message, tmp_path, monkeypatch):
    monkeypatch.setattr(compare, "_device_target", Mock(return_value=r"\Device\HarddiskVolume1"))
    get_type = Mock(return_value=drive_type)
    monkeypatch.setattr(compare, "_get_drive_type", get_type)
    monkeypatch.setattr(compare, "_find_attributes", Mock(side_effect=AssertionError("Verzeichnisabfrage")))
    with pytest.raises(compare.RootValidationError, match=message):
        compare.validate_roots("Z:\\pruefung", tmp_path)
    get_type.assert_called_once_with("\\\\?\\Z:\\")


def test_drive_root_and_overlapping_roots_on_local_volume(tmp_path):
    drive = Path(tmp_path.anchor)
    root, identities = compare._root_info(drive)
    assert os.path.samefile(root, drive)
    assert len(identities) == 1 and identities[0][1] != 0
    source = tmp_path / "Quelle"
    nested = source / "Kind"
    sibling = tmp_path / "Quelle-angrenzend"
    nested.mkdir(parents=True)
    sibling.mkdir()
    for left, right in ((source, source), (source, nested), (nested, source), (drive, source)):
        with pytest.raises(compare.RootValidationError, match="identisch oder ineinander verschachtelt"):
            compare.validate_roots(left, right)
    left, right = compare.validate_roots(source, sibling)
    assert os.path.samefile(left, source)
    assert os.path.samefile(right, sibling)


def test_fat_volume_root_with_zero_file_id_preserves_overlap_checks(tmp_path, monkeypatch):
    drive = Path(tmp_path.anchor)
    fresh_info = compare._fresh_info

    def simulate_fat_root(path):
        info = fresh_info(path)
        if path == Path(path.anchor):
            return SimpleNamespace(st_mode=info.st_mode, st_dev=info.st_dev, st_ino=0)
        return info

    monkeypatch.setattr(compare, "_fresh_info", simulate_fat_root)
    canonical, identities = compare._root_info(drive)
    assert os.path.samefile(canonical, drive)
    assert identities == ((os.lstat(drive).st_dev, 0),)

    child = tmp_path / "Unterordner"
    child.mkdir()
    for left, right in ((drive, canonical), (drive, child), (child, drive)):
        with pytest.raises(compare.RootValidationError, match="identisch oder ineinander verschachtelt"):
            compare.validate_roots(left, right)


@pytest.mark.parametrize("missing_identity", ["directory", "volume"])
def test_zero_file_id_requires_a_confirmed_volume_root(tmp_path, monkeypatch, missing_identity):
    selected = tmp_path if missing_identity == "directory" else Path(tmp_path.anchor)
    checked = compare._local_path(selected)
    fresh_info = compare._fresh_info

    def without_identity(path):
        info = fresh_info(path)
        if path == checked:
            device = info.st_dev if missing_identity == "directory" else 0
            return SimpleNamespace(st_mode=info.st_mode, st_dev=device, st_ino=0)
        return info

    monkeypatch.setattr(compare, "_fresh_info", without_identity)
    with pytest.raises(compare.RootValidationError, match="Verzeichnisidentität konnte nicht sicher bestätigt werden"):
        compare._root_info(selected)


def test_real_volume_guid_alias_is_detected(tmp_path):
    volume_name = ctypes.WinDLL("kernel32", use_last_error=True).GetVolumeNameForVolumeMountPointW
    volume_name.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
    volume_name.restype = wintypes.BOOL
    buffer = ctypes.create_unicode_buffer(50)
    if not volume_name(tmp_path.anchor, buffer, len(buffer)):
        raise ctypes.WinError(ctypes.get_last_error())
    alias = Path(buffer.value).joinpath(*tmp_path.parts[1:])
    assert os.path.samefile(alias, tmp_path)
    with pytest.raises(compare.RootValidationError, match="identisch oder ineinander verschachtelt"):
        compare.validate_roots(alias, tmp_path)


def test_real_subst_alias_is_resolved_and_checked(tmp_path):
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetLogicalDrives.restype = wintypes.DWORD
    drives = kernel32.GetLogicalDrives()
    if not drives:
        raise ctypes.WinError(ctypes.get_last_error())
    letter = next((chr(ord("A") + index) for index in range(25, 2, -1) if not drives & (1 << index)), None)
    if letter is None:
        pytest.skip("Kein freier Laufwerksbuchstabe für SUBST.")
    drive = letter + ":"
    source = tmp_path / "Quelle"
    backup = tmp_path / "Backup"
    source.mkdir()
    backup.mkdir()
    result = subprocess.run(["subst.exe", drive, str(source)], capture_output=True)
    if result.returncode:
        pytest.skip(f"SUBST fehlgeschlagen ({result.returncode}): {result.stdout or result.stderr!r}")
    try:
        local, _ = compare.validate_roots(drive + "\\", backup)
        assert os.path.samefile(local, source)
        with pytest.raises(compare.RootValidationError, match="identisch oder ineinander verschachtelt"):
            compare.validate_roots(drive + "\\", source)
    finally:
        subprocess.run(["subst.exe", drive, "/D"], check=True, capture_output=True)


def test_junction_ancestor_is_rejected_before_descendant_access(tmp_path, monkeypatch):
    target = tmp_path / "Ziel"
    target.mkdir()
    child = target / "Kind"
    child.mkdir()
    (child / "Datei.bin").write_bytes(b"Inhalt")
    junction = tmp_path / "Link"
    CreateJunction(str(target), str(junction))
    lookup = Mock(wraps=compare._find_attributes)
    monkeypatch.setattr(compare, "_find_attributes", lookup)
    forbid_open(monkeypatch)
    try:
        with pytest.raises(compare.RootValidationError, match="Reparse Point"):
            compare.validate_roots(junction, target)
        with pytest.raises(compare.RootValidationError, match="Reparse Point"):
            compare.validate_roots(junction / "Kind", target)
        with pytest.raises(compare.FileCheckError, match="Reparse Point"):
            compare._hash_local_file(junction / "Kind" / "Datei.bin")
        assert {"Kind", "Datei.bin"}.isdisjoint(call.args[0].name for call in lookup.call_args_list)
    finally:
        junction.rmdir()


def test_fstat_file_id_mismatch_stops_before_content_read(tmp_path, monkeypatch, replace_read):
    path = tmp_path / "ersetzt.bin"
    path.write_bytes(b"Inhalt")
    info = os.lstat(path)
    altered = SimpleNamespace(**{
        name: getattr(info, name)
        for name in ("st_dev", "st_size", "st_mtime_ns", "st_birthtime_ns", "st_mode", "st_file_attributes")
    }, st_ino=info.st_ino + 1)
    monkeypatch.setattr(compare, "fstat", Mock(return_value=altered))
    replace_read(lambda stream, size: pytest.fail("Inhaltslesung trotz abweichender Datei-ID"))
    with pytest.raises(compare.FileCheckError, match="erkennbar geändert"):
        compare._hash_local_file(path)


@pytest.fixture
def roots(tmp_path):
    source, backup = tmp_path / "Quelle", tmp_path / "Backup"
    source.mkdir()
    backup.mkdir()
    return compare.validate_roots(source, backup)


def test_file_directory_conflict_suppresses_descendants(roots, monkeypatch):
    source, backup = roots
    (source / "Pfad").touch()
    (backup / "pfad").mkdir()
    (backup / "pfad" / "Unbekannt.bin").touch()
    (backup / "sichtbar.bin").touch()
    forbid_open(monkeypatch)

    results = list(compare._match_trees(compare._scan_tree(source), compare._scan_tree(backup)))

    [error] = [item for item in results if isinstance(item, EntryResult)]
    [pair] = [item for item in results if isinstance(item, compare._FilePair)]
    assert (error.relative_path, error.entry_type, error.result) == ("Pfad", EntryType.CONFLICT, ResultKind.CHECK_ERROR)
    assert "Datei-Ordner-Konflikt" in error.detail
    assert (pair.relative_path, pair.source, pair.backup) == ("sichtbar.bin", None, backup / "sichtbar.bin")


def test_mid_iteration_error_excludes_partial_tree_and_counterpart(roots, monkeypatch):
    source, backup = roots
    (source / "Blockiert").mkdir()
    (source / "Blockiert" / "teilweise.bin").touch()
    (backup / "blockiert").mkdir()
    (backup / "blockiert" / "gegenpfad.bin").touch()
    (source / "sichtbar.bin").touch()
    real_scandir = os.scandir

    def only_verified_file(path, mode, **kwargs):
        assert path == source / "sichtbar.bin"
        return open(path, mode, **kwargs)

    @contextmanager
    def interrupted_scandir(path):
        with real_scandir(path) as entries:
            def fail_after_entry():
                yield next(entries)
                raise PermissionError("simulierter Lesefehler im Unterbaum")

            yield fail_after_entry() if path == source / "Blockiert" else entries

    monkeypatch.setattr(compare, "scandir", interrupted_scandir)
    monkeypatch.setattr(compare, "open", only_verified_file, raising=False)
    report = compare.compare_directories(source, backup)

    error, visible = report.entries
    assert (error.relative_path, error.entry_type, error.result) == (
        "Blockiert", EntryType.DIRECTORY, ResultKind.CHECK_ERROR,
    )
    assert "simulierter Lesefehler" in error.detail
    assert (visible.relative_path, visible.result) == ("sichtbar.bin", ResultKind.MISSING_IN_BACKUP)
    assert report.run_status is RunStatus.COMPLETED_WITH_ERRORS and not report.report_complete
    assert report.structure_error_count == 1 and report.file_counts[ResultKind.CHECK_ERROR] == 0


@pytest.mark.parametrize("replacement_type", ["junction", "directory"])
def test_replaced_directory_listing_and_counterpart_are_discarded(roots, tmp_path, monkeypatch, replacement_type):
    source, backup = roots
    replaced = source / "Austausch"
    counterpart = backup / "austausch"
    replacement = tmp_path / "Ersatz"
    replaced.mkdir()
    counterpart.mkdir()
    (replacement / "Unterordner").mkdir(parents=True)
    (replacement / "fremd.bin").touch()
    (counterpart / "gegenpfad.bin").touch()
    (source / "sichtbar.bin").touch()
    observed = []
    scanned = []
    junction_created = False

    @contextmanager
    def swap_before_scandir(path):
        nonlocal junction_created
        scanned.append(path)
        if path == replaced:
            replaced.rename(tmp_path / "Vorher")
            if replacement_type == "junction":
                CreateJunction(str(replacement), str(replaced))
                junction_created = True
            else:
                replacement.rename(replaced)
        with os.scandir(path) as entries:
            def track_entries():
                for entry in entries:
                    if path == replaced:
                        observed.append(entry.name)
                    yield entry

            yield track_entries()

    monkeypatch.setattr(compare, "scandir", swap_before_scandir)
    forbid_open(monkeypatch)
    try:
        results = list(compare._match_trees(compare._scan_tree(source), compare._scan_tree(backup)))
    finally:
        if junction_created:
            replaced.rmdir()

    assert set(observed) == {"fremd.bin", "Unterordner"}
    [error] = [item for item in results if isinstance(item, EntryResult)]
    [pair] = [item for item in results if isinstance(item, compare._FilePair)]
    assert (error.relative_path, error.entry_type, error.result) == (
        "Austausch", EntryType.DIRECTORY, ResultKind.CHECK_ERROR,
    )
    reason = "Reparse Point" if replacement_type == "junction" else "Verzeichnisidentität"
    assert reason in error.detail
    assert (pair.relative_path, pair.source, pair.backup) == ("sichtbar.bin", source / "sichtbar.bin", None)
    assert replaced / "Unterordner" not in scanned


def test_abort_during_scandir_discards_partial_inventory(roots, monkeypatch):
    source, _ = roots
    (source / "teilweise.bin").touch()
    (source / "weiter.bin").touch()
    cancel = Event()

    @contextmanager
    def cancellable_scandir(path):
        with os.scandir(path) as entries:
            def request_abort():
                yield next(entries)
                cancel.set()
                yield next(entries)

            yield request_abort()

    monkeypatch.setattr(compare, "scandir", cancellable_scandir)
    with pytest.raises(compare.CheckAborted):
        compare._scan_tree(source, cancel)


@pytest.mark.parametrize("counterpart_has_extra_path", [False, True], ids=["same-paths", "extra-counterpart"])
def test_ancestor_replaced_between_directory_scans_blocks_the_whole_subtree(
    roots, tmp_path, monkeypatch, counterpart_has_extra_path,
):
    source, backup = roots
    ancestor = source / "Ordner"
    old_child = ancestor / "Kind"
    replacement = tmp_path / "Ersatz"
    backup_child = backup / "ordner" / "Kind"
    for child in (old_child, replacement / "Kind", backup_child):
        child.mkdir(parents=True)
    (old_child / "Datei.bin").write_bytes(b"urspruenglich")
    (replacement / "Kind" / "Datei.bin").write_bytes(b"fremder Inhalt")
    (backup_child / "Datei.bin").write_bytes(b"fremder Inhalt")
    if counterpart_has_extra_path:
        (backup / "ordner" / "Weitere").mkdir()
        (backup / "ordner" / "Weitere" / "Gegenpfad.bin").touch()
    original_id = os.lstat(ancestor).st_ino
    replacement_id = os.lstat(replacement).st_ino
    assert original_id != replacement_id
    local_path = compare._local_path
    listing = Mock(wraps=os.scandir)
    exchanged = False

    def exchange_before_child_check(path):
        nonlocal exchanged
        if path == old_child and not exchanged:
            ancestor.rename(tmp_path.resolve(strict=True) / "Vorher")
            replacement.rename(ancestor)
            exchanged = True
        return local_path(path)

    monkeypatch.setattr(compare, "scandir", listing)
    monkeypatch.setattr(compare, "_local_path", exchange_before_child_check)
    report = compare.compare_directories(source, backup)

    assert exchanged
    assert report.run_status is RunStatus.COMPLETED_WITH_ERRORS and not report.report_complete
    [error] = report.entries
    assert (error.relative_path, error.entry_type, error.result) == (
        "Ordner", EntryType.DIRECTORY, ResultKind.CHECK_ERROR,
    )
    assert "Verzeichnisidentität" in error.detail
    assert report.structure_error_count == 1 and report.file_counts == dict.fromkeys(ResultKind, 0)
    assert old_child not in [call.args[0] for call in listing.call_args_list]


def test_ordinal_collision_is_a_single_blocked_path(roots, monkeypatch):
    source, backup = roots
    (backup / "DATEN").mkdir()
    (backup / "DATEN" / "kind.bin").touch()
    directory_entries = [
        SimpleNamespace(name=name, path=str(source / name), stat=Mock(return_value=SimpleNamespace(
            st_file_attributes=stat.FILE_ATTRIBUTE_DIRECTORY, st_mode=stat.S_IFDIR,
        )))
        for name in ("Daten", "daten")
    ]

    @contextmanager
    def injected_scandir(path):
        if path == source:
            yield iter(directory_entries)
        else:
            assert path.parent != source
            with os.scandir(path) as entries:
                yield entries

    monkeypatch.setattr(compare, "scandir", injected_scandir)
    [error] = compare._match_trees(compare._scan_tree(source), compare._scan_tree(backup))

    assert (error.relative_path, error.entry_type, error.result) == (
        "Daten", EntryType.CONFLICT, ResultKind.CHECK_ERROR,
    )
    assert all(name in error.detail for name in ("Daten", "daten", "DATEN"))
    for entry in directory_entries:
        entry.stat.assert_called_once_with(follow_symlinks=False)


def test_scan_handles_recall_on_open_before_entering_directory(roots, monkeypatch):
    source, backup = roots
    (backup / "Ordner").mkdir()
    (backup / "Ordner" / "Gegenpfad.bin").touch()
    recalled = [
        SimpleNamespace(name=name, path=str(source / name), stat=Mock(return_value=SimpleNamespace(
            st_file_attributes=attributes | 0x00040000, st_mode=mode,
        )))
        for name, attributes, mode in (
            ("Ordner", stat.FILE_ATTRIBUTE_DIRECTORY, stat.S_IFDIR),
            ("Datei.bin", stat.FILE_ATTRIBUTE_ARCHIVE, stat.S_IFREG),
        )
    ]

    @contextmanager
    def injected_scandir(path):
        if path == source:
            yield iter(recalled)
        else:
            assert path.parent != source
            with os.scandir(path) as entries:
                yield entries

    monkeypatch.setattr(compare, "scandir", injected_scandir)
    results = list(compare._match_trees(compare._scan_tree(source), compare._scan_tree(backup)))

    assert {entry.relative_path: entry.entry_type for entry in results} == {
        "Ordner": EntryType.DIRECTORY, "Datei.bin": EntryType.FILE,
    }
    assert all(entry.result is ResultKind.CHECK_ERROR and "Recall-Attribut" in entry.detail for entry in results)


def test_scan_blocks_junction_and_offline_file_but_includes_hidden_system_file(roots, tmp_path, monkeypatch):
    source, backup = roots
    target = tmp_path / "Ziel"
    target.mkdir()
    (target / "darf-nicht-erfasst-werden.bin").touch()
    (backup / "JUNCTION").mkdir()
    (backup / "JUNCTION" / "unbekannter-gegenpfad.bin").touch()
    junction = source / "Junction"
    offline = source / "offline.bin"
    normal = source / "system.bin"
    offline.touch()
    content = b"normale lokale Systemdatei"
    normal.write_bytes(content)
    counterpart_data = b"lesbare Gegenseite"
    (backup / "OFFLINE.bin").write_bytes(counterpart_data)
    set_attributes = ctypes.WinDLL("kernel32", use_last_error=True).SetFileAttributesW
    set_attributes.argtypes = (wintypes.LPCWSTR, wintypes.DWORD)
    set_attributes.restype = wintypes.BOOL
    listing = Mock(wraps=os.scandir)
    monkeypatch.setattr(compare, "scandir", listing)
    CreateJunction(str(target), str(junction))
    try:
        assert set_attributes(str(offline), stat.FILE_ATTRIBUTE_OFFLINE)
        assert set_attributes(str(normal), stat.FILE_ATTRIBUTE_SYSTEM | stat.FILE_ATTRIBUTE_HIDDEN)
        report = compare.compare_directories(source, backup)
        assert junction not in [call.args[0] for call in listing.call_args_list]
        errors = {entry.relative_path: entry for entry in report.entries if entry.result is ResultKind.CHECK_ERROR}
        assert set(errors) == {"Junction", "offline.bin"}
        assert errors["Junction"].entry_type is EntryType.LINK
        assert errors["offline.bin"].entry_type is EntryType.FILE
        assert errors["offline.bin"].source_sha256 is None
        assert errors["offline.bin"].backup_sha256 == hashlib.sha256(counterpart_data).hexdigest()
        [success] = [entry for entry in report.entries if entry.result is not ResultKind.CHECK_ERROR]
        assert (success.relative_path, success.result) == ("system.bin", ResultKind.MISSING_IN_BACKUP)
        assert success.source_sha256 == hashlib.sha256(content).hexdigest()
    finally:
        junction.rmdir()
        assert set_attributes(str(offline), stat.FILE_ATTRIBUTE_NORMAL)
        assert set_attributes(str(normal), stat.FILE_ATTRIBUTE_NORMAL)


def test_invalid_root_is_rejected_before_start(roots, monkeypatch):
    source, _ = roots
    monkeypatch.setattr(compare, "scandir", Mock(side_effect=AssertionError("Scan vor Pfadprüfung")))
    with pytest.raises(compare.RootValidationError, match="identisch oder ineinander verschachtelt"):
        compare.compare_directories(source, source)


@pytest.mark.parametrize("stop_in_source", [True, False], ids=["source", "backup"])
def test_full_comparison_aborts_mid_scan_without_partial_rows(roots, monkeypatch, stop_in_source):
    source, backup = roots
    (source / "nur-quelle.bin").touch()
    (backup / "nur-backup.bin").touch()
    target = source if stop_in_source else backup
    cancel = Event()
    forbid_open(monkeypatch)
    visits = []

    @contextmanager
    def cancel_on_listing(path):
        visits.append(path)
        with os.scandir(path) as entries:
            def interrupt():
                yield next(entries)
                cancel.set()

            yield interrupt() if path == target else entries

    monkeypatch.setattr(compare, "scandir", cancel_on_listing)
    report = compare.compare_directories(source, backup, cancel=cancel)

    assert visits == ([source] if stop_in_source else [source, backup])
    assert report.run_status is RunStatus.ABORTED and not report.report_complete
    assert report.entries == ()


def test_full_comparison_aborts_during_second_hash_and_keeps_confirmed_pair(roots, replace_read):
    source, backup = roots
    for root in (source, backup):
        (root / "A.bin").write_bytes(b"fertig")
        (root / "B.bin").write_bytes(b"x" * (1024 * 1024 + 1))
    (source / "C.bin").touch()
    cancel = Event()
    interrupted_reads = []

    def cancel_after_block(stream, size):
        path = Path(stream.name)
        data = stream.read(size)
        if path == backup / "B.bin":
            interrupted_reads.append(len(data))
            cancel.set()
        return data

    replace_read(cancel_after_block)
    report = compare.compare_directories(source, backup, cancel=cancel)

    assert interrupted_reads == [1024 * 1024]
    assert report.run_status is RunStatus.ABORTED and not report.report_complete
    assert [(entry.relative_path, entry.result) for entry in report.entries] == [("A.bin", ResultKind.IDENTICAL)]


@pytest.mark.parametrize("change_size", [False, True], ids=["mtime", "size"])
def test_full_comparison_turns_change_during_hash_into_file_error(roots, replace_read, change_size):
    source, backup = roots
    changed = source / "Datei.bin"
    changed.write_bytes(b"Inhalt")
    (backup / changed.name).write_bytes(b"Inhalt")
    original = changed.stat()
    changed_during_read = False

    def change_during_read(stream, size):
        nonlocal changed_during_read
        block = stream.read(size)
        if block and Path(stream.name) == changed and not changed_during_read:
            if change_size:
                with changed.open("ab") as writer:
                    writer.write(b" nach dem ersten Block")
            else:
                os.utime(changed, ns=(original.st_atime_ns, original.st_mtime_ns - 2_000_000_000))
            changed_during_read = True
        return block

    replace_read(change_during_read)
    report = compare.compare_directories(source, backup)

    assert changed_during_read
    [entry] = report.entries
    assert report.run_status is RunStatus.COMPLETED_WITH_ERRORS and not report.report_complete
    assert (entry.result, entry.entry_type) == (ResultKind.CHECK_ERROR, EntryType.FILE)
    assert "Quelle" in entry.detail and "erkennbar geändert" in entry.detail
    assert entry.source_sha256 is None and entry.backup_sha256 is not None


def test_disappearing_file_is_not_reported_missing_in_backup(roots, monkeypatch):
    source, backup = roots
    vanished = source / "Einseitig.bin"
    vanished.write_bytes(b"wird vor dem Oeffnen entfernt")

    def remove_before_open(path, mode, **kwargs):
        assert path == vanished
        vanished.unlink()
        return open(path, mode, **kwargs)

    monkeypatch.setattr(compare, "open", remove_before_open, raising=False)
    report = compare.compare_directories(source, backup)

    [error] = report.entries
    assert (error.relative_path, error.entry_type, error.result) == (
        vanished.name, EntryType.FILE, ResultKind.CHECK_ERROR,
    )
    assert "nicht gefunden" in error.detail and error.source_sha256 is None
    assert report.run_status is RunStatus.COMPLETED_WITH_ERRORS and not report.report_complete
    assert report.file_counts[ResultKind.MISSING_IN_BACKUP] == report.structure_error_count == 0


def test_full_comparison_root_failure_is_one_structure_error(roots, monkeypatch):
    source, backup = roots
    (source / "nicht-erfasst.bin").touch()
    (backup / "gegenpfad.bin").touch()
    forbid_open(monkeypatch)

    def denied_root(path):
        if path == source:
            raise PermissionError("simulierter Fehler an der Wurzel")
        return os.scandir(path)

    monkeypatch.setattr(compare, "scandir", denied_root)
    report = compare.compare_directories(source, backup)

    [error] = report.entries
    assert (error.relative_path, error.entry_type, error.result) == (".", EntryType.DIRECTORY, ResultKind.CHECK_ERROR)
    assert "Fehler an der Wurzel" in error.detail
    assert report.run_status is RunStatus.COMPLETED_WITH_ERRORS and not report.report_complete
    assert report.file_counts == dict.fromkeys(ResultKind, 0)
    assert report.structure_error_count == 1


def test_full_comparison_counts_file_and_structure_errors_separately(roots, monkeypatch):
    source, backup = roots
    for root in (source, backup):
        (root / "Sicher.bin").write_bytes(b"identisch")
        (root / "Blockiert").mkdir()
    (source / "Lesefehler.bin").write_bytes(b"nur Quelle")
    offline = source / "Offline.bin"
    offline.touch()
    (backup / "Blockiert" / "gegenpfad.bin").touch()
    (source / "Konflikt").touch()
    (backup / "konflikt").mkdir()
    (backup / "konflikt" / "Kind.bin").touch()
    set_attributes = ctypes.WinDLL("kernel32", use_last_error=True).SetFileAttributesW
    set_attributes.argtypes = (wintypes.LPCWSTR, wintypes.DWORD)
    set_attributes.restype = wintypes.BOOL

    def selective_open(path, mode, **kwargs):
        if path.name == "Lesefehler.bin":
            raise PermissionError("simulierter Lesefehler")
        assert path.name not in {"Offline.bin", "Konflikt", "Kind.bin", "gegenpfad.bin"}
        return open(path, mode, **kwargs)

    def selective_scan(path):
        if path == source / "Blockiert":
            raise PermissionError("simulierter Unterbaumfehler")
        return os.scandir(path)

    monkeypatch.setattr(compare, "open", selective_open, raising=False)
    monkeypatch.setattr(compare, "scandir", selective_scan)
    assert set_attributes(str(offline), stat.FILE_ATTRIBUTE_OFFLINE)
    try:
        report = compare.compare_directories(source, backup)
    finally:
        assert set_attributes(str(offline), stat.FILE_ATTRIBUTE_NORMAL)

    by_path = {entry.relative_path: entry for entry in report.entries}
    assert len(report.entries) == len(by_path) == 5
    assert {path: entry.entry_type for path, entry in by_path.items()} == {
        "Blockiert": EntryType.DIRECTORY, "Konflikt": EntryType.CONFLICT,
        "Lesefehler.bin": EntryType.FILE, "Offline.bin": EntryType.FILE, "Sicher.bin": EntryType.FILE,
    }
    assert "simulierter Lesefehler" in by_path["Lesefehler.bin"].detail
    assert "offline" in by_path["Offline.bin"].detail
    assert report.file_counts == {
        ResultKind.IDENTICAL: 1, ResultKind.CHECK_ERROR: 2, ResultKind.DIFFERENT_CONTENT: 0,
        ResultKind.MISSING_IN_BACKUP: 0, ResultKind.ONLY_IN_BACKUP: 0,
    }
    assert report.structure_error_count == 2
    assert report.run_status is RunStatus.COMPLETED_WITH_ERRORS and not report.report_complete


def test_unresolved_special_blocks_subtree_and_known_file_like_special_counts_as_file(roots, monkeypatch):
    source, backup = roots
    (backup / "Unklar").mkdir()
    (backup / "Unklar" / "Kind.bin").touch()
    entries = [
        SimpleNamespace(name="Unklar", path=str(source / "Unklar"),
                        stat=Mock(side_effect=OSError("Typ konnte nicht gelesen werden"))),
        SimpleNamespace(name="Dateiartig", path=str(source / "Dateiartig"), stat=Mock(return_value=SimpleNamespace(
            st_file_attributes=stat.FILE_ATTRIBUTE_NORMAL, st_mode=stat.S_IFIFO,
        ))),
    ]

    @contextmanager
    def synthetic_entries(path):
        if path == source:
            yield iter(entries)
        else:
            with os.scandir(path) as found:
                yield found

    monkeypatch.setattr(compare, "scandir", synthetic_entries)
    forbid_open(monkeypatch)
    report = compare.compare_directories(source, backup)

    assert {(entry.relative_path, entry.entry_type, entry.result) for entry in report.entries} == {
        ("Unklar", EntryType.SPECIAL, ResultKind.CHECK_ERROR),
        ("Dateiartig", EntryType.FILE, ResultKind.CHECK_ERROR),
    }
    assert report.file_counts[ResultKind.CHECK_ERROR] == report.structure_error_count == 1
    assert report.run_status is RunStatus.COMPLETED_WITH_ERRORS and not report.report_complete


@pytest.mark.parametrize("replace_source", [True, False], ids=["existing-file-side", "missing-counterpart-side"])
def test_unsafe_ancestor_during_hash_blocks_entire_scope(roots, tmp_path, monkeypatch, replace_source):
    source, backup = roots
    source_dir, backup_dir = source / "Ordner", backup / "ordner"
    (source_dir / "Tiefer").mkdir(parents=True)
    backup_dir.mkdir()
    for folder in (source_dir, backup_dir):
        (folder / "A.bin").write_bytes(b"zuerst geprueft")
    (source_dir / "Tiefer" / "B.bin").touch()
    (backup_dir / "Z.bin").touch()
    (source / "Sichtbar.bin").touch()
    target = tmp_path / "Fremdverzeichnis"
    target.mkdir()
    replaced = source_dir if replace_source else backup_dir
    hash_file = compare._hash_local_file
    opened = []
    swapped = False

    def swap_after_first_pair(path, cancel=None, **kwargs):
        nonlocal swapped
        if path.name == "B.bin":
            replaced.rename(tmp_path / "Vorher")
            CreateJunction(str(target), str(replaced))
            swapped = True
        return hash_file(path, cancel, **kwargs)

    def tracked_open(path, mode, **kwargs):
        opened.append(path)
        return open(path, mode, **kwargs)

    monkeypatch.setattr(compare, "_hash_local_file", swap_after_first_pair)
    monkeypatch.setattr(compare, "open", tracked_open, raising=False)
    try:
        report = compare.compare_directories(source, backup)
    finally:
        if swapped:
            replaced.rmdir()

    error, visible = report.entries
    assert (error.relative_path, error.entry_type, error.result) == (
        "Ordner", EntryType.DIRECTORY, ResultKind.CHECK_ERROR,
    )
    assert "Reparse Point" in error.detail
    assert (visible.relative_path, visible.result) == ("Sichtbar.bin", ResultKind.MISSING_IN_BACKUP)
    assert opened[:2] == [source_dir / "A.bin", backup_dir / "A.bin"]
    assert (source_dir / "Tiefer" / "B.bin" not in opened) is replace_source
    assert backup_dir / "Z.bin" not in opened
    assert report.structure_error_count == 1
    assert report.file_counts[ResultKind.CHECK_ERROR] == report.file_counts[ResultKind.IDENTICAL] == 0
    assert report.run_status is RunStatus.COMPLETED_WITH_ERRORS and not report.report_complete


def test_failed_file_open_rechecks_unsafe_parent_at_root(roots, tmp_path, monkeypatch):
    source, backup = roots
    (source / "Einseitig.bin").touch()
    (backup / "Z-Gegenpfad.bin").touch()
    destination = tmp_path / "Fremdverzeichnis"
    destination.mkdir()
    swapped = False

    def replace_on_open(path, mode, **kwargs):
        nonlocal swapped
        assert path == source / "Einseitig.bin"
        source.rename(tmp_path / "Vorher")
        CreateJunction(str(destination), str(source))
        swapped = True
        raise FileNotFoundError("Datei nach Vorprüfung nicht mehr vorhanden")

    monkeypatch.setattr(compare, "open", replace_on_open, raising=False)
    try:
        report = compare.compare_directories(source, backup)
    finally:
        if swapped:
            source.rmdir()

    [error] = report.entries
    assert (error.relative_path, error.entry_type, error.result) == (".", EntryType.DIRECTORY, ResultKind.CHECK_ERROR)
    assert "Reparse Point" in error.detail
    assert report.structure_error_count == 1 and report.file_counts == dict.fromkeys(ResultKind, 0)
    assert report.run_status is RunStatus.COMPLETED_WITH_ERRORS and not report.report_complete


@pytest.mark.parametrize("phase", ["scan", "hash"])
def test_unexpected_failure_returns_failed_with_only_final_rows(roots, monkeypatch, phase):
    source, backup = roots
    for root in (source, backup):
        (root / "A.bin").write_bytes(b"fertig")
        (root / "B.bin").write_bytes(b"unvollstaendig")
    hash_file = compare._hash_local_file

    def fatal_scan(path):
        if path == backup:
            raise RuntimeError("unerwarteter Scanausfall")
        return os.scandir(path)

    def fatal_hash(path, cancel=None, **kwargs):
        if path == backup / "B.bin":
            raise RuntimeError("unerwarteter Hash-Ausfall")
        return hash_file(path, cancel, **kwargs)

    if phase == "scan":
        forbid_open(monkeypatch)
        monkeypatch.setattr(compare, "scandir", fatal_scan)
    else:
        monkeypatch.setattr(compare, "_hash_local_file", fatal_hash)

    report = compare.compare_directories(source, backup)

    assert report.run_status is RunStatus.FAILED and not report.report_complete
    assert "RuntimeError" in report.detail and "unerwarteter" in report.detail
    assert [entry.relative_path for entry in report.entries] == ([] if phase == "scan" else ["A.bin"])
